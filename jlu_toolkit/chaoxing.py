"""学习通扫码、Android 官方网页登录和只读查询。独立 CookieJar，不使用教务凭据或 WebVPN。"""
from __future__ import annotations

import json
import secrets
import threading
import time
from http.cookiejar import Cookie, CookieJar
from http.cookies import SimpleCookie
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPCookieProcessor, Request, build_opener

from . import secure_store
from .chaoxing_pages import (PageError, SignedOut, chapters, fields, parse_courses,
                             parse_exam_table, parse_list, pending_count, read_page)

PASSPORT = "https://passport2.chaoxing.com"
LOGIN = PASSPORT + "/login?fid=-1&refer=https%3A%2F%2Fi.chaoxing.com"
MOOC = "https://mooc1-api.chaoxing.com"
COURSES = MOOC + "/mycourse/backclazzdata?view=json&mcode="
MIDDLE = "https://mooc1.chaoxing.com/visit/stucoursemiddle"
CATALOG = "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse"
LISTS = {"work": MOOC + "/work/stu-work", "exam": MOOC + "/exam-ans/exam/phone/examcode"}
EXAM_TABLE = "https://mooc1.chaoxing.com/exam-ans/exam/test/examcode/examlist?edition=1&nohead=0&fid="
HOSTS = {"passport2.chaoxing.com", "mooc1-api.chaoxing.com", "mooc1.chaoxing.com",
         "mooc2-ans.chaoxing.com", "i.chaoxing.com", "passport.chaoxing.com"}


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if dest.scheme != "https" or dest.netloc not in HOSTS or req.data is not None:
            raise PageError("学习通要求额外验证，请在官方客户端核对。")
        if dest.hostname.startswith("passport") and not req.host.startswith("passport"):
            raise SignedOut()
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Client:
    def __init__(self):
        self.jar = CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(self.jar), _Redirect())

    def read(self, url, *, form=None, referer="https://i.chaoxing.com/", image=False):
        headers = {"Referer": referer, "User-Agent": "Mozilla/5.0 AppleWebKit/537.36 Chrome/130.0 Safari/537.36"}
        if form:
            headers["X-Requested-With"] = "XMLHttpRequest"
        req = Request(url, data=urlencode(form).encode() if form else None, headers=headers)
        try:
            with self.opener.open(req, timeout=12) as res:
                limit = 512_000 if image else 5_000_000
                raw = res.read(limit + 1)
                if len(raw) > limit:
                    raise PageError("学习通响应过大，请在官方客户端核对。")
                if image:
                    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
                        raise PageError("未能读取登录二维码，请重试。")
                    return raw
                return raw.decode(res.headers.get_content_charset() or "utf-8")
        except HTTPError as err:
            err.close()
            if err.code == 401:
                raise SignedOut() from None
            if err.code == 429:
                raise PageError("学习通请求频繁，请稍后刷新。") from None
            raise PageError("学习通暂时无法访问，请稍后再试。") from None

    def data(self, url, **kwargs):
        raw = self.read(url, **kwargs)
        if raw.lstrip().startswith("<"):
            read_page(raw)  # 登录页面重定向
            raise PageError("学习通返回了验证页面，请在官方客户端核对。")
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise PageError("无法识别学习通响应。")
        if str(obj.get("result")) == "-1" or str(obj.get("code")) == "401":
            raise SignedOut()
        return obj

    def uid(self):
        return next((c.value for c in self.jar if c.name == "_uid" and not c.is_expired()
                     and c.value and c.value.isdecimal() and c.value != "0"), None)

    def exams(self):
        # 两个列表的覆盖范围不同。不以标题去重，避免把不同课程的同名考试合并。
        items, seen, failed = [], set(), []
        for label, url, parse in (("移动版", LISTS["exam"], lambda text: parse_list(text, "exam")),
                                  ("网页版", EXAM_TABLE, parse_exam_table)):
            try:
                records = parse(self.read(url))
            except SignedOut:
                raise
            except (PageError, OSError, ValueError):
                failed.append(label)
                continue
            for row in records:
                number = row.pop("_id", "")
                key = number or (row["title"], row["info"], row["status"])
                if key not in seen:
                    seen.add(key)
                    items.append(row)
        if len(failed) == 2:
            raise PageError("两个考试列表均未能读取，请在学习通核对。")
        return {"items": items, "warning": failed[0] + "考试列表未能读取" if failed else ""}

    def tasks(self, key, name):
        cid, clazz, cpi = key
        args = dict(courseid=cid, clazzid=clazz, cpi=cpi)
        mid = MIDDLE + "?" + urlencode(dict(args, ismooc2=1, v=2))
        tokens = fields(read_page(self.read(mid)))
        params = dict(args, ut="s", fromMiddle=1, mooc2=1,
                      enc=tokens.get("enc", ""), openc=tokens.get("openc", ""))
        url = CATALOG + "?" + urlencode(params)
        nodes, total = chapters(read_page(self.read(url, referer=mid)))
        missing = [k for k, (_, count) in nodes.items() if count is None]
        if total == 0 and not any(n for _, n in nodes.values()):
            return {"items": [], "partial": False}
        for i in range(0, len(missing), 60):
            batch = missing[i:i + 60]
            query = dict(args, nodes=",".join(batch), view="json", userid=self.uid(),
                         time=int(time.time() * 1000))
            try:
                data = self.data(MOOC + "/job/myjobsnodesmap?" + urlencode(query), referer=url)
            except SignedOut:
                raise
            except (PageError, OSError, ValueError):
                if total is None and all(n is None for _, n in nodes.values()):
                    raise
                break
            counts = data.get("data") or data
            for k in batch:
                nodes[k] = nodes[k][0], pending_count(counts.get(k) or {})
        known = sum(n or 0 for _, n in nodes.values())
        partial = any(n is None for _, n in nodes.values())
        if total is not None and total != known:
            # 页面总数可信，但部分章节缺失时，不能把总数和章节数一起累加。
            if total > known:
                nodes["other"] = ("未定位到章节的任务点", total - known)
            partial = True
        return {"items": [dict(course=name, title=title, count=n) for title, n in nodes.values() if n],
                "partial": partial}


class Chaoxing:
    """一个本地 UI 服务对应一个独立会话；前端只接收临时课程索引。"""

    def __init__(self, directory):
        self.lock = threading.Lock()
        self.secret = secure_store.SecretFile(directory, "session-chaoxing")
        self.client = Client()
        self.saved = False
        self.authorized = False
        self.qr = None
        self.courses = {}
        self.attempted = False

    def _restore(self):
        if self.attempted:
            return
        self.attempted = True
        if self.secret.enc_path.is_file():
            client = Client()
            for attrs in self.secret.load() or []:
                cookie = Cookie(**attrs)
                if not cookie.is_expired():
                    client.jar.set_cookie(cookie)
            if client.uid():
                self.client, self.saved, self.authorized = client, True, True
            else:
                self.secret.delete()

    def _save(self):
        self.saved = False
        cookies = []
        for c in self.client.jar:
            attrs = vars(c).copy()
            attrs["rest"] = attrs.pop("_rest")
            cookies.append(attrs)
        try:
            self.secret.save(cookies, require_encryption=True)
            self.saved = True
        except (OSError, secure_store.SecureStoreError):
            pass  # 加密不可用，只保留内存会话

    def _clear(self):
        self.client = Client()
        self.saved = False
        self.authorized = False
        self.courses.clear()
        self.qr = None
        self.attempted = True
        self.secret.delete()

    def finish_android_login(self, api, web, catalog, remember):
        """仅由应用内的原生登录窗口调用。按查询主机隔离会话，验证通过才替换旧会话。"""
        client = Client()
        try:
            for url, header in ((MOOC, api), (MIDDLE, web), (CATALOG, catalog)):
                host = urlsplit(url).hostname
                if not header:
                    continue
                if len(header) > 32768 or "\r" in header or "\n" in header:
                    return "verify"
                for pair in header.split(";"):
                    for name, part in SimpleCookie(pair.strip()).items():
                        # 只接收学习通查询会话字段，不接收表单、账号或设备追踪字段。
                        if name not in {"_uid", "UID", "uf", "vc", "vc3", "vt", "fid", "_d",
                                        "lv", "xxtenc", "DSSTASH_LOG", "route", "JSESSIONID"}:
                            continue
                        client.jar.set_cookie(Cookie(
                            0, name, part.coded_value, None, False, host, False, False,
                            "/", True, True, None, True, None, None, {"HttpOnly": None}))
            if not client.uid() or not any(c.domain == urlsplit(MOOC).hostname and
                                            c.name == "_uid" and c.value == client.uid() for c in client.jar):
                return "verify"
            if len({c.value for c in client.jar if c.name == "_uid"}) != 1:
                return "verify"
            data = client.data(COURSES)
            if not isinstance(data.get("channelList"), list) or data.get("result") is False:
                return "verify"
            with self.lock:
                self._clear()
                self.client, self.authorized = client, True
                if remember:
                    self._save()
            return "ready"
        except (PageError, ValueError):
            return "verify"
        except Exception:
            return "retry"

    def _start(self, remember):
        self._clear()
        form = fields(read_page(self.client.read(LOGIN), login=True))
        if not form.get("uuid") or not form.get("enc"):
            raise PageError("登录页未提供二维码，请稍后重试。")
        url = PASSPORT + "/createqr?" + urlencode({"uuid": form["uuid"], "fid": -1})
        png = self.client.read(url, referer=LOGIN, image=True)
        keys = ("uuid", "enc", "doubleFactorLogin", "forbidotherlogin")
        flow = secrets.token_hex(12)
        self.qr = (flow, time.monotonic() + 120, png, {k: form.get(k) or "0" for k in keys}, remember)
        return {"flow": flow}

    def image(self, flow):
        with self.lock:
            if self.qr and self.qr[0] == flow and time.monotonic() < self.qr[1]:
                return self.qr[2]
            return None

    def _poll(self, flow):
        if not self.qr or self.qr[0] != flow:
            raise PageError("二维码已失效，请重新获取。")
        _, deadline, _, form, remember = self.qr
        if time.monotonic() >= deadline:
            self.qr = None
            raise PageError("二维码已过期，请重新获取。")
        data = self.client.data(PASSPORT + "/getauthstatus/v2", form=form, referer=LOGIN)
        if str(data.get("status")).lower() in ("true", "1"):
            self.qr = None
            if str(data.get("containTwoFactorLogin")).lower() in ("true", "1") or not self.client.uid():
                self._clear()
                raise PageError("未能确认登录，请先在学习通官方页面完成安全验证。")
            self.authorized = True
            if remember:
                self._save()
            return {"state": "ready", "saved": self.saved}
        state = str(data.get("type"))
        if state in ("2", "6", "7"):
            self._clear()
            raise PageError("二维码已过期、被取消或被拒绝，请重新获取。")
        return {"state": "confirm" if state == "4" else "waiting"}

    def _dispatch(self, action, body):
        if action == "logout":
            self._clear()
            return {}
        if action == "start":
            return self._start(body.get("remember") is True)
        if action == "cancel":
            if self.qr and self.qr[0] == body.get("flow"):
                self._clear()
            return {}
        if action == "poll":
            return self._poll(body.get("flow"))
        self._restore()
        ready = self.authorized and bool(self.client.uid())
        if action == "state":
            return {"ready": ready, "saved": self.saved}
        if not ready:
            raise SignedOut()
        if action == "exam":
            return self.client.exams()
        if action == "work":
            return {"items": parse_list(self.client.read(LISTS[action]), action)}
        if action == "courses":
            courses, skipped = parse_courses(self.client.data(COURSES))
            self.courses = {secrets.token_hex(8): (key, name) for key, name in courses.items()}
            return {"items": [{"id": k, "name": v[1]} for k, v in self.courses.items()], "skipped": skipped}
        if action == "tasks" and body.get("id") in self.courses:
            return self.client.tasks(*self.courses[body["id"]])
        raise PageError("请求已失效，请刷新后重试。")

    def request(self, action, body):
        with self.lock:
            try:
                return {"ok": True, **self._dispatch(action, body)}
            except SignedOut as exc:
                try:
                    self._clear()
                except OSError:
                    return {"ok": False, "error": "无法删除本机登录记录，请检查文件权限。"}
                return {"ok": False, "expired": True, "error": str(exc)}
            except PageError as exc:
                return {"ok": False, "error": str(exc)}
            except secure_store.SecureStoreError:
                return {"ok": False, "error": "无法解密上次登录记录，请重新登录。"}
            except Exception:
                # 不把请求 URL、二维码参数、Cookie 或原始响应发往浏览器。
                return {"ok": False, "error": "学习通读取失败，请检查网络或稍后重试。"}
