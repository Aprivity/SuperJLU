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
        if url == cx.INBOX_HOME:
            return "<title>通知中心</title>"
        if url == cx.INBOX:
            return json.dumps({"notices": {"list": [{"id": "1", "content": "请按时提交", "isread": 0}]}})
        if url == cx.EXAM_TABLE:
            return '<table class="dataTable"></table>'
        if url == cx.LISTS["exam"]:
            return EXAM
        if "backclazzdata" in url:
            return json.dumps(COURSES)
        if url.startswith(cx.SUMMARY):
            return '{"jobArray":[]}'
        if url.startswith(cx.CLASS):
            return '{"data":[]}'
        if url.startswith(cx.MIDDLE):
            return '<input id="enc" value="access">'
        if url.startswith(cx.CATALOG):
            assert "enc=access" in url
            return CATALOG
        if "myjobsnodesmap" in url:
            assert url == cx.NODE_MAP and kw["form"]["nodes"] == "20" and kw["form"]["userid"] == "567890"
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
    wait_sync(service)
    return result


def wait_sync(service):
    worker = service.worker
    if worker:
        worker.join(3)
        assert not worker.is_alive()


def snapshot(service, section, refresh=False):
    if refresh:
        service.request("refresh", {"section": section})
        wait_sync(service)
    return service.request("snapshot", {"section": section})


def test_qr_query_and_logout(service):
    assert not service.request("state", {})["ready"]
    login(service)
    assert len(snapshot(service, "work")["data"]["items"]) == 2
    assert len(snapshot(service, "exam")["data"]["items"]) == 3
    assert snapshot(service, "inbox")["data"]["items"][0]["body"] == "请按时提交"
    assert not service.request("refresh", {"section": "https://example.invalid"})["ok"]
    result = snapshot(service, "tasks")["data"]
    assert not result["warning"]
    assert [(r["title"], r["count"]) for r in result["items"]] == [("1.1 微分", 2), ("极限", 3)]
    assert service.request("logout", {})["ok"]
    assert not service.request("state", {})["ready"]
    assert snapshot(service, "work")["data"] is None
    assert not service.secret.exists()


def test_partial_and_expiry(service, monkeypatch):
    login(service)
    old = snapshot(service, "tasks")["data"]
    original = service.client.data
    monkeypatch.setattr(service.client, "data", lambda url, **kw: {} if "myjobsnodesmap" in url else original(url, **kw))
    res = snapshot(service, "tasks", True)
    assert res["data"]["warning"] and res["data"]["items"][0]["count"] == 2
    assert len(res["data"]["issues"]) == 1 and len(old["items"]) == 2
    monkeypatch.setattr(service.client, "read", lambda *a, **kw: '<title>用户登录</title>')
    res = snapshot(service, "exam", True)
    assert not res["ready"] and res["cached"] and len(res["data"]["items"]) == 3
    assert not service.request("state", {})["ready"]


def test_cache_restores_without_network_and_manual_refresh_is_scoped(service, monkeypatch, tmp_path):
    pytest.importorskip("cryptography")
    monkeypatch.setattr(secure_store, "_get_key", lambda create: b"k" * 32)
    login(service, True)
    assert service.secret.enc_path.exists()
    assert "请按时提交".encode() not in service.secret.enc_path.read_bytes()
    calls = []
    def read(client, url, **kwargs):
        calls.append(url)
        return '<ul class="nav"></ul>'
    monkeypatch.setattr(cx.Client, "read", read)
    restored = cx.Chaoxing(tmp_path)
    assert restored.request("state", {})["ready"]
    for _ in range(3):
        for key in cx.SECTIONS:
            assert snapshot(restored, key)["data"]["items"]
    assert not calls
    assert snapshot(restored, "work", True)["data"]["items"] == []
    assert calls == [cx.LISTS["work"]]
    assert snapshot(cx.Chaoxing(tmp_path), "work")["data"]["items"] == []
    assert calls == [cx.LISTS["work"]]
    restored.request("logout", {})
    assert not cx.Chaoxing(tmp_path).request("state", {})["cached"]


def test_inbox_cursor_and_sanitization(monkeypatch):
    client = cx.Client()
    calls = []
    def page(url, **kwargs):
        assert url == cx.INBOX
        form = kwargs["form"]
        calls.append(form["lastValue"])
        record = {"id": "9", "title": "期末", "isread": 0, "createrName": "朱老师",
                  "content": "<p>第一行</p>实习<br>时间<img src='https://example.invalid'><script>bad()</script>",
                  "completeTime": 1704067200000}
        if len(calls) == 1:
            return {"notices": {"list": [record], "lastGetId": "98765"}}
        return {"data": {"notices": [record, {"noticeId": 10, "isRead": "1", "title": "通知"}]}}
    monkeypatch.setattr(client, "data", page)
    result = client.inbox()["items"]
    assert len(result) == 2 and calls == ["", "98765"]
    assert result[0]["body"] == "第一行\n实习\n时间[图片]"
    assert result[0]["status"] == "未读" and result[0]["info"] == "2024-01-01 08:00"
    assert result[1]["status"] == "已读"
    assert cx.parse_inbox({"notices": {"list": []}}) == ([], "")
    for bad in ({}, {"result": False, "data": []}, {"notices": {"list": [1]}}):
        with pytest.raises(PageError):
            cx.parse_inbox(bad)


def test_stale_result_is_discarded_after_logout(service, monkeypatch):
    from threading import Event
    login(service)
    started, resume = Event(), Event()
    def slow(*args):
        started.set()
        resume.wait(3)
        return {"items": [{"title": "old"}]}
    monkeypatch.setattr(service.client, "fetch_section", slow)
    service.request("refresh", {"section": "inbox"})
    assert started.wait(1)
    worker = service.worker
    assert snapshot(service, "inbox")["progress"]
    service.request("logout", {})
    resume.set()
    worker.join(2)
    assert not service.snapshots and not service.secret.exists()


def test_same_account_relogin_refreshes_and_different_account_is_isolated(service, monkeypatch):
    login(service)
    old = snapshot(service, "work")["data"]
    def failing(*args):
        raise TimeoutError("private")
    monkeypatch.setattr(cx.Client, "fetch_section", failing)
    login(service)
    res = snapshot(service, "work")
    assert res["failure"] and res["data"] == old
    assert service.finish_android_login("_uid=12", "", "", False, "_uid=12; vc3=notice") == "ready"
    wait_sync(service)
    assert not service.snapshots
    req = Request(cx.INBOX)
    service.client.jar.add_cookie_header(req)
    assert "vc3=notice" in req.get_header("Cookie")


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
    monkeypatch.setattr(service.qr[-1], "data", lambda *a, **kw: {"type": "4"})
    assert service.request("poll", new)["state"] == "confirm"
    service.request("cancel", new)
    assert not service.request("poll", new)["ok"]
    assert not service.request("state", {})["ready"]


def test_bad_login_response_and_no_secrets(service, monkeypatch):
    flow = service.request("start", {})
    monkeypatch.setattr(service.qr[-1], "data", lambda *a, **kw: {"status": True, "containTwoFactorLogin": True})
    assert not service.request("poll", flow)["ok"]
    assert not service.request("state", {})["ready"]
    login(service)
    def fail(*args, **kw):
        raise OSError("https://example.invalid/?cookie=private")
    monkeypatch.setattr(service.client, "read", fail)
    res = snapshot(service, "work", True)
    assert res["failure"] and res["data"] and "private" not in str(res)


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
    wait_sync(service)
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
    wait_sync(handler.chaoxing_login.__self__)
    assert not service.request("finish_android_login", {"api": "_uid=12"})["ok"]
    source = (root / "java/cn/superjlu/app/ChaoxingLogin.java").read_text(encoding="utf-8")
    assert "addJavascriptInterface" not in source and "evaluateJavascript" not in source
    assert "CookieManager.getInstance" not in source and "setProfile(web, PROFILE)" in source
    assert "FLAG_SECURE" in source and "onReceivedSslError" not in source


def test_notice_auth_failure_does_not_interrupt_tasks(service, monkeypatch):
    original = cx.Client.inbox
    def denied(client):
        raise SignedOut()
    monkeypatch.setattr(cx.Client, "inbox", denied)
    login(service)
    assert snapshot(service, "inbox")["failure"]
    assert snapshot(service, "tasks")["data"]["items"]
    monkeypatch.setattr(cx.Client, "inbox", original)
    assert snapshot(service, "inbox", True)["data"]["items"]


def test_cancelled_relogin_keeps_previous_results(service):
    login(service)
    before = snapshot(service, "inbox")["data"]
    pending = service.request("start", {})
    service.request("cancel", pending)
    assert snapshot(service, "inbox")["data"] == before


def course_list(n):
    return {"channelList": [{"key": str(i), "content": {
        "cpi": i + 100, "course": {"data": [{"id": 900 + i, "name": f"课{i}"}]}}}
        for i in range(1, n + 1)]}


def test_bulk_progress_with_missing_metadata_and_partial_refresh(service, monkeypatch, tmp_path):
    from urllib.parse import parse_qs, urlsplit
    pytest.importorskip("cryptography")
    monkeypatch.setattr(secure_store, "_get_key", lambda create: b"k" * 32)
    login(service, True)
    courses = course_list(38)
    courses["channelList"].append({"cataid": "100000002"})
    available = {i: 0 for i in range(1, 39)}
    available.update({1: 4, 2: 3})
    calls = []

    def data(url, **kw):
        calls.append(url)
        if url == cx.COURSES:
            return courses
        if url.startswith(cx.SUMMARY):
            ids = parse_qs(urlsplit(url).query)["clazzPersonStr"][0].split(",")
            assert len(ids) == 38 and ids[0] == "1_101"
            return {"jobArray": [{"clazzId": i, "jobCount": 10, "jobFinishCount": 10 - n}
                                 for i, n in available.items()]}
        assert url.startswith(cx.CLASS)
        raise TimeoutError("sensitive")

    client = service.client
    monkeypatch.setattr(client, "data", data)
    monkeypatch.setattr(client, "read", lambda *a, **kw: '<title>不可用</title>')
    result = snapshot(service, "tasks", True)["data"]
    assert [i["count"] for i in result["items"]] == [4, 3]
    assert "38/39" in result["note"] and len(calls) == 4
    # 再刷新时已有一门完成，另一门读取失败，第三门出现新任务。
    available.clear()
    available.update({1: 0, 3: 7})
    new = snapshot(service, "tasks", True)["data"]
    assert "2/39" in new["note"] and "37 门" in new["warning"]
    assert "课2" not in new["warning"] and "sensitive" not in str(new)
    assert [(r["course"], r["count"], "cachedAt" in r) for r in new["items"]] == [
        ("课3", 7, False), ("课2", 3, True)]
    assert new["items"][1]["cachedAt"] == result["updated"]
    assert snapshot(cx.Chaoxing(tmp_path), "tasks")["data"] == new
    available.update({2: 0})
    assert len(snapshot(service, "tasks", True)["data"]["items"]) == 1


def test_mobile_leaves_post_and_class_match(monkeypatch):
    client = cx.Client()
    client.jar.set_cookie(cookie())
    def data(url, **kw):
        if url.startswith(cx.SUMMARY):
            return {"jobArray": [{"clazzId": 2, "jobCount": 2, "jobFinishCount": 2}]}
        if url.startswith(cx.CLASS):
            assert "personid=101" in url and "?id=1&" in url
            course = {"id": 901, "knowledge": {"data": [
                {"id": 51, "jobUnfinishedCount": 8},
                {"id": 52, "parentnodeid": 51, "name": "节甲", "jobcount": 6},
                {"id": 53, "parentnodeid": 51, "name": "节乙", "jobcount": 2},
            ]}}
            return {"data": [{"id": 1, "course": {"data": [course]}}]}
        assert url == cx.NODE_MAP
        assert kw["form"]["nodes"] == "52,53" and kw["form"]["courseid"] == "901"
        assert kw["form"]["userid"] == "567890" and kw["form"]["cpi"] == "101"
        return {"52": {"totalcount": 6, "finishcount": 1}, "53": {"jobUnfinishedCount": 2}}
    monkeypatch.setattr(client, "data", data)
    result = client.fetch_section("tasks", lambda _: True, course_list(2))
    assert not result["warning"]
    assert [(r["title"], r["count"]) for r in result["items"]] == [("节甲", 5), ("节乙", 2)]


@pytest.mark.parametrize(("row", "expected"), [
    ({"totalcount": 0, "unfinishcount": "2"}, 2),
    ({"jobCount": "18", "jobFinishCount": 18}, 0),
    ({"jobCount": 7}, None), ({"finishcount": 2, "totalcount": 1}, None),
    ({"jobUnfinishedCount": -1}, None), (None, None), ({}, None),
])
def test_pending_count(row, expected):
    assert cx.pending_count(row) == expected


def test_limit_stops_requests_but_keeps_known_totals(monkeypatch):
    client = cx.Client()
    calls = []
    def data(url, **kw):
        calls.append(url)
        if url.startswith(cx.SUMMARY):
            return {"jobArray": [{"clazzId": 1, "jobCount": 5, "jobFinishCount": 1}]}
        raise cx.RateLimited()
    monkeypatch.setattr(client, "data", data)
    result = client.fetch_section("tasks", lambda _: True, course_list(6))
    assert len(calls) == 2 and len(result["issues"]) == 5
    assert result["items"][0]["count"] == 4 and "频繁" in result["issues"][0]["reason"]


def test_course_total_prevents_double_count(monkeypatch):
    client = cx.Client()
    monkeypatch.setattr(client, "data", lambda *a, **kw: {"data": [
        {"course": {"data": [{"knowledge": {"data": [
            {"id": 1, "jobUnfinishedCount": 2}, {"id": 2, "jobUnfinishedCount": 4} ]}}]}}]})
    for total in (3, 6, 8):
        rows, error = client.tasks(("1", "2", "3"), total)
        assert not error and sum(n for _, n in rows) == total


def test_notice_form_and_cold_session(monkeypatch):
    from email.message import Message
    from urllib.parse import parse_qs
    client = cx.Client()
    client.jar.set_cookie(cookie())
    requests = []

    def send(req, timeout):
        requests.append(req.full_url)
        if req.full_url == cx.INBOX_HOME:
            assert req.get_method() == "GET"
            session_cookie = cookie()
            session_cookie.name, session_cookie.domain = "JSESSIONID", "notice.chaoxing.com"
            client.jar.set_cookie(session_cookie)
            response = io.BytesIO(b"<title>Inbox</title>")
        else:
            assert req.full_url == cx.INBOX and req.get_method() == "POST"
            assert req.get_header("Referer") == cx.INBOX_HOME
            assert req.get_header("Origin") == cx.NOTICE
            form = parse_qs(req.data.decode(), keep_blank_values=True)
            assert len(form) == 15
            assert all(form[k] == ["0"] for k in ("type", "notice_type", "sort"))
            assert all(form[k] == [""] for k in form if k not in ("type", "notice_type", "sort"))
            response = io.BytesIO(b'{"status":true,"notices":{"list":[]}}')
        response.headers = Message()
        return response

    monkeypatch.setattr(client.opener, "open", send)
    assert client.inbox() == {"items": []}
    assert client.inbox() == {"items": []}
    assert requests == [cx.INBOX_HOME, cx.INBOX, cx.INBOX]


def test_inbox_rejected_form_uses_mobile_and_restarts_at_latest(monkeypatch):
    client = cx.Client()
    calls = []
    def data(url, **kw):
        calls.append(url)
        if url == cx.INBOX:
            return {"status": False, "msg": "参数异常", "notices": {"list": []}}
        assert kw == {"referer": cx.MOBILE_HOME}
        if url == cx.MOBILE_INBOX:
            pin = {"idCode": "private-1", "title": "置顶", "redDot": 1, "insertTime": 1704067200000}
            return {"status": True, "topNotices": [pin], "notices": {
                "list": [pin, {"uuid": "private-2", "attachment": "private-url"}],
                "lastPage": False, "lastGetId": "p+/=2"}}
        assert url == cx.MOBILE_INBOX + "&lastValue=p%2B%2F%3D2"
        return {"status": True, "notices": {"lastGetId": 1234, "lastPage": "true",
                                             "list": [{"title": "旧通知", "isread": 1}]}}
    monkeypatch.setattr(client, "data", data)
    for _ in range(2):
        result = client.inbox()
        assert [r["title"] for r in result["items"]] == ["置顶", "附件通知", "旧通知"]
        assert result["items"][0]["info"] == "2024-01-01 08:00"
        assert result["items"][0]["pending"] and not result["items"][-1]["pending"]
        assert "private" not in str(result)
    assert len(calls) == 6 and calls[:3] == calls[3:]


@pytest.mark.parametrize(("message", "expected"), [
    ("请先登录", "登录"), ("需要安全验证", "验证"), ("请求频繁", "频繁"), ("没有权限", "权限"),
])
def test_inbox_explicit_failure_does_not_retry_or_leak(service, monkeypatch, message, expected):
    login(service)
    original = snapshot(service, "inbox")["data"]
    calls = []
    def data(url, **kw):
        calls.append(url)
        return {"status": False, "msg": message + " private", "notices": {"list": []}}
    monkeypatch.setattr(service.client, "data", data)
    result = snapshot(service, "inbox", True)
    assert calls == [cx.INBOX] and result["ready"] and result["data"] == original
    assert expected in result["failure"] and "private" not in str(result)
    assert snapshot(service, "tasks")["data"]["items"]


def test_inbox_partial_pages_preserve_latest_and_history(service, monkeypatch, tmp_path):
    pytest.importorskip("cryptography")
    monkeypatch.setattr(secure_store, "_get_key", lambda create: b"k" * 32)
    login(service, True)
    old = snapshot(service, "inbox")["data"]
    current = {"title": "新通知", "idCode": "new", "isread": 0}
    def data(url, **kwargs):
        if not kwargs["form"]["lastValue"]:
            return {"status": True, "notices": {"list": [current], "lastGetId": 123}}
        return {"status": False, "msg": "private"}
    monkeypatch.setattr(service.client, "data", data)
    for _ in range(2):
        result = snapshot(service, "inbox", True)["data"]
        assert "仅更新前 1 页" in result["warning"] and "private" not in str(result)
        latest, historical = result["items"]
        assert latest["title"] == "新通知" and "cachedAt" not in latest
        assert historical["cachedAt"] == old["updated"] and historical["body"] == "请按时提交"
    assert snapshot(cx.Chaoxing(tmp_path), "inbox")["data"] == result
    monkeypatch.setattr(service.client, "data", lambda *a, **kw: {"status": False, "msg": "private"})
    res = snapshot(service, "inbox", True)
    assert res["failure"] and "登录" not in res["failure"] and res["data"] == result
    monkeypatch.setattr(service.client, "data", lambda *a, **kw: {"notices": {"list": [current]}})
    res = snapshot(service, "inbox", True)
    assert not res["failure"] and "warning" not in res["data"] and len(res["data"]["items"]) == 1


def test_unreadable_notice_does_not_drop_entire_page(monkeypatch):
    client = cx.Client()
    def data(url, **kw):
        assert url == cx.INBOX
        return {"status": True, "notices": {"list": [None, {}, {"title": "正常通知"}]}}
    monkeypatch.setattr(client, "data", data)
    result = client.inbox()
    assert result["items"][0]["title"] == "正常通知"
    assert "2 条" in result["warning"]
