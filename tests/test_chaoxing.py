"""离线固定样例，不使用个人账号，也不连接真实学习通。"""
import io
import json
from http.cookiejar import Cookie
from urllib.request import Request

import pytest

from jlu_toolkit import chaoxing as cx, secure_store, ui
from jlu_toolkit.chaoxing_pages import PageError, SignedOut, parse_list

WORK = """<ul class="nav">
<li data="https://example.invalid/?token=private"><div role="option">
<p>练习 &lt;1&gt;</p><span class="status">未提交</span><span>数学</span><span class="fr">剩余 2 天</span>
</div></li><li><div role="option"><p>第二次作业</p><span>已提交</span></div></li></ul>"""
EXAM = """<ul class="ks_list"><li><dl><dt>模拟考</dt><dd>明日 10:00</dd></dl>
<span class="ks_state">未开始</span></li><li><img src="ks_02.png"><dt>期中</dt></li>
<li><dt>期末</dt><span class="ks_state">待批阅</span></li></ul>"""
CATALOG = """<div class="chapter_item" id="cur12" title="微分">
<span class="catalog_sbar">1.1</span><span class="catalog_points_yi">2</span></div>
<div id="cur14" class="chapter_item" title="积分"><i class="catalog_state icon_yiwanc"></i></div>
<div id="cur20" class="chapter_item" title="极限"></div>"""
LOGIN = '<input value="nonce" id="uuid"><input id="enc" value="private">'
COURSES = {"channelList": [{"content": {"id": 123, "course": {"data": [{"id": 9, "name": "微积分"}]}},
                            "cpi": 101}]}


def test_read_only_lists():
    work = parse_list(WORK, "work")
    assert work[0] == dict(title="练习 <1>", course="数学", info="剩余 2 天", status="未提交", pending=True)
    assert not work[1]["pending"]
    assert "private" not in str(work)
    exams = parse_list(EXAM, "exam")
    assert exams[0]["info"] == "明日 10:00"
    assert [i["pending"] for i in exams] == [True, False, False]
    assert parse_list("<ul class='ks_list'></ul>", "exam") == []


@pytest.mark.parametrize("html", ["", "需要验证", "<ul class='nav'><li>格式变化</li></ul>"])
def test_unknown_is_not_empty(html):
    with pytest.raises(PageError):
        parse_list(html, "work")


def cookie():
    return Cookie(0, "_uid", "567890", None, False, ".chaoxing.com", True, True,
                  "/", True, True, None, True, None, None, {"HttpOnly": None})


@pytest.fixture
def service(tmp_path, monkeypatch):
    def read(client, url, **kw):
        if url == cx.LOGIN:
            return LOGIN
        if url.startswith(cx.PASSPORT + "/createqr?"):
            return b"png"
        if url.endswith("/getauthstatus/v2"):
            assert kw["form"]["enc"] == "private"
            client.jar.set_cookie(cookie())
            return '{"status":true}'
        if url == cx.LISTS["work"]:
            return WORK
        if url == cx.EXAM_TABLE:
            return '<table class="dataTable"></table>'
        if url == cx.LISTS["exam"]:
            return EXAM
        if "backclazzdata" in url:
            return json.dumps(COURSES)
        if url.startswith(cx.MIDDLE):
            return '<input id="enc" value="access">'
        if url.startswith(cx.CATALOG):
            assert "enc=access" in url
            return CATALOG
        if "myjobsnodesmap" in url:
            assert "nodes=20" in url and "userid=567890" in url
            return '{"data":{"20":{"totalcount":5,"finishtcount":2}}}'
        raise AssertionError(url)
    monkeypatch.setattr(cx.Client, "read", read)
    return cx.Chaoxing(tmp_path)


def login(service, remember=False):
    start = service.request("start", {"remember": remember})
    assert set(start) == {"ok", "flow"}
    assert service.image(start["flow"]) == b"png" and not service.image("other")
    result = service.request("poll", start)
    assert result.get("state") == "ready"
    assert service.image(start["flow"]) is None
    return result


def test_qr_query_and_logout(service):
    assert not service.request("state", {})["ready"]
    login(service)
    assert len(service.request("work", {})["items"]) == 2
    assert len(service.request("exam", {})["items"]) == 3
    courses = service.request("courses", {})
    assert not courses["skipped"]
    assert not service.request("tasks", {"id": "https://example.invalid"})["ok"]
    result = service.request("tasks", courses["items"][0])
    assert not result["partial"]
    assert [(r["title"], r["count"]) for r in result["items"]] == [("1.1 微分", 2), ("极限", 3)]
    assert service.request("logout", {})["ok"]
    assert not service.request("state", {})["ready"]
    assert not service.request("work", {})["ok"]
    assert not service.secret.exists()


def test_partial_and_expiry(service, monkeypatch):
    login(service)
    course = service.request("courses", {})["items"][0]
    monkeypatch.setattr(service.client, "data", lambda *a, **kw: {})
    assert service.request("tasks", course)["partial"]
    monkeypatch.setattr(service.client, "read", lambda *a, **kw: '<title>用户登录</title>')
    assert service.request("exam", {})["expired"]
    assert not service.request("state", {})["ready"]


def test_no_plaintext_fallback(service, monkeypatch):
    monkeypatch.setattr(secure_store, "_get_key", lambda create: None)
    assert not login(service, True)["saved"]
    assert not service.secret.exists()


def test_encrypted_restore_then_delete(service, tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    monkeypatch.setattr(secure_store, "_get_key", lambda create: b"k" * 32)
    assert login(service, True)["saved"]
    assert not service.secret.plain_path.exists()
    assert b"567890" not in service.secret.enc_path.read_bytes()
    reopened = cx.Chaoxing(tmp_path)
    assert reopened.request("state", {})["ready"]
    assert reopened.client.uid() == "567890"
    reopened.request("logout", {})
    assert not reopened.secret.exists()


def test_stale_qr_and_cancellation(service, monkeypatch):
    old = service.request("start", {})
    new = service.request("start", {})
    service.request("cancel", old)
    assert not service.request("poll", old)["ok"]
    monkeypatch.setattr(service.client, "data", lambda *a, **kw: {"type": "4"})
    assert service.request("poll", new)["state"] == "confirm"
    service.request("cancel", new)
    assert not service.request("poll", new)["ok"]
    assert not service.request("state", {})["ready"]


def test_bad_login_response_and_no_secrets(service, monkeypatch):
    flow = service.request("start", {})
    monkeypatch.setattr(service.client, "data", lambda *a, **kw: {"status": True, "containTwoFactorLogin": True})
    assert not service.request("poll", flow)["ok"]
    assert not service.request("state", {})["ready"]
    login(service)
    def fail(*args, **kw):
        raise OSError("https://example.invalid/?cookie=private")
    monkeypatch.setattr(service.client, "read", fail)
    assert "private" not in str(service.request("work", {}))


def test_redirect_limits():
    for url in ["http://mooc1.chaoxing.com/", "https://chaoxing.com.example.invalid/"]:
        with pytest.raises(PageError):
            cx._Redirect().redirect_request(Request(cx.LISTS["work"]), None, 302, "", {}, url)
    with pytest.raises(SignedOut):
        cx._Redirect().redirect_request(Request(cx.LISTS["work"]), None, 302, "", {}, cx.LOGIN)


@pytest.mark.real_ui_auth
def test_local_http_gate_and_qr(service, tmp_path):
    handler = ui.make_handler(ui.Store(tmp_path), token="test-token")

    class Connection:
        def __init__(self, request):
            self.request, self.output = io.BytesIO(request), io.BytesIO()

        def makefile(self, *args):
            return self.request

        def sendall(self, data):
            self.output.write(data)

    def invoke(path, token=True, method="POST"):
        headers = (ui.TOKEN_HEADER + ": test-token\r\n") if token else ""
        request = (f"{method} /api/chaoxing/{path} HTTP/1.0\r\nHost: localhost\r\n"
                   f"{headers}Content-Type: application/json\r\nContent-Length: 2\r\n\r\n{{}}")
        connection = Connection(request.encode())
        handler(connection, ("127.0.0.1", 1234), None)
        return connection.output.getvalue().split(b"\r\n\r\n", 1)

    assert b"401" in invoke("start", False)[0]
    flow = json.loads(invoke("start")[1])["flow"]
    assert b"401" in invoke("qr/" + flow, False, "GET")[0]
    head, image = invoke("qr/" + flow, True, "GET")
    assert b"no-store" in head and image == b"png"
    assert b"404" in invoke("qr/other", True, "GET")[0]


def test_panel():
    import shutil
    import subprocess
    from pathlib import Path
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js not available")
    subprocess.run([node, "tests/js_chaoxing_test.js"], check=True, cwd=Path(__file__).resolve().parents[1])


def test_exam_supplement_and_redaction(monkeypatch):
    client = cx.Client()
    mobile = EXAM.replace("<li>", '<li data="/exam?taskrefId=123">', 1)
    table = """<table class="dataTable">
      <tr class="dataTr"><td>1</td><td>模拟考</td><td>明日</td><td>1h</td><td>进行中</td><td>未提交</td>
        <td><a onclick="go('x?refer=%3FexamId%3D123')">查看</a></td></tr>
      <tr class="dataTr"><td>2</td><td>模拟考</td><td>周五</td><td>1h</td><td>已结束</td><td>未提交</td>
        <td><a onclick="go('x?examId=124')">查看</a></td></tr></table>"""
    monkeypatch.setattr(client, "read", lambda url: table if url == cx.EXAM_TABLE else mobile)
    data = client.exams()
    assert not data["warning"] and len(data["items"]) == 4
    assert not data["items"][-1]["pending"] and data["items"][-1]["info"] == "周五 · 1h"
    assert "_id" not in str(data) and "examId" not in str(data)
    monkeypatch.setattr(client, "read", lambda url: mobile)
    assert client.exams()["warning"]


def test_phone_session_validated_and_scoped(service, monkeypatch, tmp_path):
    monkeypatch.setattr(secure_store, "_get_key", lambda create: b"k" * 32)
    host_a = "_uid=123; vc3=api; password=never; sms=never; superjlu_t=never"
    result = service.finish_android_login(host_a, "_uid=123; vc3=site", "_uid=123; vc3=list", True)
    assert result == "ready"
    assert service.request("state", {})["ready"]
    assert all("never" not in c.value and c.secure for c in service.client.jar)
    for url, expected in [(cx.MOOC, "api"), (cx.MIDDLE, "site"), (cx.CATALOG, "list")]:
        req = Request(url)
        service.client.jar.add_cookie_header(req)
        assert "vc3=" + expected in req.get_header("Cookie")
    for url in (cx.PASSPORT, "https://example.invalid/", "http://mooc1.chaoxing.com/"):
        req = Request(url)
        service.client.jar.add_cookie_header(req)
        assert not req.has_header("Cookie")
    if service.saved:
        assert cx.Chaoxing(tmp_path).request("state", {})["ready"]
    assert service.request("logout", {})["ok"]
    assert not service.secret.exists()


@pytest.mark.parametrize("api,site", [
    ("", ""), ("_uid=0", ""), ("_uid=123", "_uid=456"),
    ("_uid=12\r\nX-Injected: bad", ""), ("_uid=foo", ""), ("", "_uid=12"),
])
def test_phone_rejects_incomplete_or_mixed_sessions(service, api, site):
    assert service.finish_android_login(api, site, "", False) == "verify"
    assert not service.request("state", {})["ready"]


def test_phone_challenge_does_not_replace_working_session(service, monkeypatch):
    login(service)
    monkeypatch.setattr(cx.Client, "data", lambda *a: {"result": False, "channelList": []})
    assert service.finish_android_login("_uid=123", "", "", False) == "verify"
    assert service.client.uid() == "567890"
    def offline(*args):
        raise TimeoutError("sensitive")
    monkeypatch.setattr(cx.Client, "data", offline)
    assert service.finish_android_login("_uid=123", "", "", False) == "retry"
    assert service.client.uid() == "567890"


def test_phone_native_only(service, tmp_path):
    import importlib.util
    from pathlib import Path
    from types import SimpleNamespace
    root = Path(__file__).resolve().parents[1] / "android/app/src/main"
    path = root / "python/jlu_android.py"
    spec = importlib.util.spec_from_file_location("jlu_android", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    handler = ui.make_handler(ui.Store(tmp_path), token="test")
    assert module.finish_chaoxing_login("_uid=12", "", "", False) == "retry"
    module._httpd = SimpleNamespace(RequestHandlerClass=handler)
    assert module.finish_chaoxing_login("_uid=12", "", "", False) == "ready"
    assert not service.request("finish_android_login", {"api": "_uid=12"})["ok"]
    source = (root / "java/cn/superjlu/app/ChaoxingLogin.java").read_text(encoding="utf-8")
    assert "addJavascriptInterface" not in source and "evaluateJavascript" not in source
    assert "CookieManager.getInstance" not in source and "setProfile(web, PROFILE)" in source
    assert "FLAG_SECURE" in source and "onReceivedSslError" not in source
