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
from .chaoxing_pages import (InboxUnavailable, PageError, SignedOut, chapter_data, chapters, course_totals,
                             fields, parse_courses,
                             parse_exam_table, parse_inbox, parse_list, pending_count, read_page)

PASSPORT = "https://passport2.chaoxing.com"
LOGIN = PASSPORT + "/login?fid=-1&refer=https%3A%2F%2Fi.chaoxing.com"
MOOC = "https://mooc1-api.chaoxing.com"
COURSES = MOOC + "/mycourse/backclazzdata?view=json&mcode="
MIDDLE = "https://mooc1.chaoxing.com/visit/stucoursemiddle"
CATALOG = "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse"
SUMMARY = "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu-job-info"
INTERACTION = "https://mooc2-ans.chaoxing.com/mooc2-ans/visit/interaction"
CLASS = MOOC + "/gas/clazz"
CHAPTER_FIELDS = ("id,course.fields(id,jobcount,knowledge.fields("
                  "id,name,label,parentnodeid,jobcount,jobUnfinishedCount))")
NODE_MAP = MOOC + "/job/myjobsnodesmap"
READ_ERRORS = (OSError, ValueError, PageError, TypeError, AttributeError)
LISTS = {"work": MOOC + "/work/stu-work", "exam": MOOC + "/exam-ans/exam/phone/examcode"}
EXAM_TABLE = "https://mooc1.chaoxing.com/exam-ans/exam/test/examcode/examlist?edition=1&nohead=0&fid="
NOTICE = "https://notice.chaoxing.com"
INBOX_HOME = NOTICE + "/pc/notice/myNotice"
INBOX = NOTICE + "/pc/notice/getNoticeList"
MOBILE_HOME = NOTICE + "/res/pc/mobileHtml/html/inbox.html"
MOBILE_INBOX = NOTICE + "/mobile/notice/getNoticeList?type=2"
SECTIONS = ("work", "inbox", "exam", "tasks")
HOSTS = {"notice.chaoxing.com", "passport2.chaoxing.com", "mooc1-api.chaoxing.com", "mooc1.chaoxing.com",
         "mooc2-ans.chaoxing.com", "i.chaoxing.com", "passport.chaoxing.com"}


class RateLimited(PageError):
    def __init__(self):
        super().__init__("学习通请求频繁，请稍后刷新。")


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
        if url == INBOX:
            headers.update({"Origin": NOTICE, "Accept": "application/json, text/javascript, */*; q=0.01"})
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
                raise RateLimited() from None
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

    def _notice_page(self, cursor, mobile, skipped):
        if mobile:
            url = MOBILE_INBOX + ("&" + urlencode({"lastValue": cursor}) if cursor else "")
            payload = self.data(url, referer=MOBILE_HOME)
        else:
            # 首页游标和筛选值必须显式留空，0 不是首页游标。
            form = dict.fromkeys(("folderUUID", "kw", "startTime", "endTime", "gKw", "gName",
                                  "year", "tag", "fidsCode", "filterSenderPuids", "filterTags"), "")
            form.update(type="0", notice_type="0", sort="0", lastValue=cursor)
            payload = self.data(INBOX, form=form, referer=INBOX_HOME)
        return parse_inbox(payload, skipped=skipped)

    def inbox(self):
        # 访问列表入口以初始化通知域会话，不打开单条通知或回传已读。
        if self.uid() and not any(c.domain.lstrip(".") == "notice.chaoxing.com" and
                                  c.name == "JSESSIONID" and not c.is_expired() for c in self.jar):
            try:
                read_page(self.read(INBOX_HOME))
            except (OSError, ValueError):
                pass  # 列表入口暂不可用时，仍可直接请求列表
        items, seen, visited = [], set(), set()
        cursor, mobile, skipped = "", False, []
        for index in range(10):
            try:
                try:
                    page, following = self._notice_page(cursor, mobile, skipped)
                except (InboxUnavailable, ValueError):
                    if index:
                        raise
                    # 仅首页协议不兼容时切换，登录失效、限流及验证提示直接返回。
                    skipped.clear()
                    mobile = True
                    page, following = self._notice_page("", mobile, skipped)
            except (PageError, ValueError, OSError) as exc:
                if not items:
                    if isinstance(exc, PageError):
                        raise
                    raise PageError("收件箱连接或响应异常，请稍后刷新。") from None
                reason = str(exc) if isinstance(exc, PageError) else "收件箱连接或响应异常。"
                return {"items": items, "warning": f"仅更新前 {index} 页。{reason}"}
            visited.add(cursor)
            before = len(items)
            for identifier, row in page:
                key = identifier or _notice_key(row)
                if key not in seen:
                    seen.add(key)
                    items.append(row)
            if len(items) == before or not following or following in visited:
                break
            cursor = following
        result = {"items": items}
        if len(visited) == 10:
            result["note"] = "显示最近 10 页通知"
        if skipped:
            result["warning"] = f"{sum(skipped)} 条通知格式异常，请在学习通核对。"
        return result

    def fetch_section(self, section, progress, course_data=None):
        if section == "work":
            return {"items": parse_list(self.read(LISTS["work"]), "work")}
        if section == "exam":
            return self.exams()
        if section == "inbox":
            return self.inbox()
        courses, skipped = parse_courses(course_data if course_data is not None else self.data(COURSES))
        totals, items, issues = {}, [], []
        keys = list(courses)
        limited = False
        for index in range(0, len(keys), 40):
            if not progress("正在读取课程进度…"):
                return None
            pairs = ",".join(f"{clazz}_{cpi}" for _, clazz, cpi in keys[index:index + 40])
            try:
                url = SUMMARY + "?" + urlencode({"clazzPersonStr": pairs})
                totals.update(course_totals(self.data(url, referer=INTERACTION)))
            except RateLimited:
                limited = True
                break
            except READ_ERRORS:
                # 汇总只覆盖部分课程，缺失不表示已完成。继续使用移动端查询。
                break

        for index, (key, name) in enumerate(courses.items(), 1):
            if not progress(f"正在查询 {index}/{len(courses)} · {name}"):
                return None
            total = totals.get(key[1])
            if total == 0:
                continue
            rows, reason = [], ""
            try:
                if limited:
                    raise RateLimited()
                rows, reason = self.tasks(key, total)
            except RateLimited:
                limited, reason = True, "请求频繁，请稍后刷新"
            except SignedOut:
                raise
            except READ_ERRORS:
                reason = "课程目录暂时不可用"
            if reason and total is not None:
                rows, reason = [("课程剩余任务点", total)], ""
            # 使用课程和班级标识匹配上次记录，避免同名课程串用。
            ref = f"{key[0]}_{key[1]}"
            items.extend(dict(course=name, title=t, count=n, ref=ref) for t, n in rows)
            if reason:
                issues.append(dict(course=name, reason=reason, ref=ref))
        known = len(courses) - len(issues)
        if not courses and not skipped:
            raise PageError("未获取到课程，请在学习通核对。")
        if skipped:
            issues.append(dict(course=f"{skipped} 门课程", reason="缺少课程或班级信息"))
        return {"items": items, "issues": issues,
                "note": f"已核实 {known}/{len(courses) + skipped} 门课",
                "warning": f"{len(courses) + skipped - known} 门待核实" if issues else ""}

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

    def _web_catalog(self, args):
        mid = MIDDLE + "?" + urlencode(dict(args, ismooc2=1, v=2))
        page = read_page(self.read(mid))
        if page.first(cls="chapter_item").tag:
            return chapters(page)
        tokens = fields(page)
        params = dict(args, ut="s", fromMiddle=1, mooc2=1,
                      enc=tokens.get("enc", ""), openc=tokens.get("openc", ""))
        url = CATALOG + "?" + urlencode(params)
        return chapters(read_page(self.read(url, referer=mid)))

    def tasks(self, key, total=None):
        cid, clazz, cpi = key
        args = dict(courseid=cid, clazzid=clazz, cpi=cpi)
        query = dict(id=clazz, personid=cpi, view="json", fields=CHAPTER_FIELDS)
        try:
            nodes, page_total = chapter_data(self.data(CLASS + "?" + urlencode(query)), cid, clazz)
        except (SignedOut, RateLimited):
            raise
        except READ_ERRORS:
            if total is not None:
                return [("课程剩余任务点", total)], ""
            try:
                nodes, page_total = self._web_catalog(args)
            except SignedOut:
                # 仅网页会话失效不能抹去仍有效的移动端会话。
                return [], "网页目录需要重新登录"
        if total is None:
            total = page_total
        if total == 0 and not any(n for _, n in nodes.values()):
            return [], ""
        missing = [k for k, (_, count) in nodes.items() if count is None]
        for i in range(0, len(missing), 60):
            batch = missing[i:i + 60]
            form = dict(args, nodes=",".join(batch), view="json", userid=self.uid(),
                        time=int(time.time() * 1000))
            try:
                data = self.data(NODE_MAP, form=form, referer=MOOC + "/")
            except (SignedOut, RateLimited):
                raise
            except READ_ERRORS:
                break
            counts = data.get("data") or data
            if not isinstance(counts, dict):
                break
            for k in batch:
                nodes[k] = nodes[k][0], pending_count(counts.get(k))
        rows = [(title, n) for title, n in nodes.values() if n]
        known = sum(n for _, n in rows)
        if total is not None:
            if known > total:
                # 目录含父节点汇总或进度冲突。不要把两个来源相加。
                if total == 0:
                    return [], "进度数据不一致"
                return [("课程剩余任务点", total)], ""
            if total > known:
                rows.append(("其他未定位章节" if rows else "课程剩余任务点", total - known))
            return rows, ""
        partial = any(n is None for _, n in nodes.values())
        return rows, "部分章节进度缺失" if partial else ""


def _notice_key(row):
    return row["title"], row["course"], row["info"], row["body"]


def _merge_inbox(result, previous):
    """后续页失败时仍显示新通知，并保留未取回的旧通知及其原始时间。"""
    limit = max(len(result["items"]), 500)
    fresh = {_notice_key(row) for row in result["items"]}
    for row in previous["items"]:
        if _notice_key(row) not in fresh:
            result["items"].append(dict(row, cachedAt=row.get("cachedAt", previous["updated"])))
    # 连续分页失败时限制历史记录数量。
    del result["items"][limit:]


def _merge_tasks(result, previous):
    """失败课程可保留旧条目，已核实的课程始终使用本次结果，包括零任务。"""
    missing = {issue.get("ref") for issue in result["issues"]} - {None}
    fresh = {item["ref"] for item in result["items"]}
    retained = missing - fresh
    for row in previous["items"]:
        if row.get("ref") in retained:
            result["items"].append(dict(row, cachedAt=row.get("cachedAt", previous["updated"])))


class Chaoxing:
    """本机账号会话及其查询快照。后台网络请求不持有界面读锁。"""

    def __init__(self, directory):
        self.lock = threading.Lock()
        self.secret = secure_store.SecretFile(directory, "session-chaoxing")
        self.client = Client()
        self.saved = self.authorized = self.attempted = False
        self.owner = None
        self.qr = None
        self.snapshots = {}
        self.progress = {}
        self.errors = {}
        self.worker = None

    def _restore(self):
        if self.attempted:
            return
        self.attempted = True
        if not self.secret.enc_path.is_file():
            return
        stored = self.secret.load() or {}
        # cx.1 只保存了 Cookie。升级后不自动查询，缺失的分类可手动刷新。
        if isinstance(stored, list):
            stored = {"cookies": stored}
        client = Client()
        for attrs in stored.get("cookies", []):
            cookie = Cookie(**attrs)
            if not cookie.is_expired():
                client.jar.set_cookie(cookie)
        uid = client.uid()
        owner = stored.get("owner", uid)
        if not owner or (uid and owner != uid):
            self._clear()
            return
        self.client, self.saved, self.authorized = client, True, bool(uid)
        self.owner = owner
        self.snapshots = stored.get("sections", {})

    def _save(self):
        cookies = []
        if self.authorized:
            for c in self.client.jar:
                attrs = vars(c).copy()
                attrs["rest"] = attrs.pop("_rest")
                cookies.append(attrs)
        try:
            self.secret.save({"owner": self.owner, "cookies": cookies, "sections": self.snapshots},
                             require_encryption=True)
            self.saved = True
        except (OSError, secure_store.SecureStoreError):
            self.saved = False  # 加密不可用，仅保留内存副本

    def _clear(self):
        self.client = Client()
        self.worker = None
        self.saved = self.authorized = False
        self.owner = None
        self.snapshots = {}
        self.errors = {}
        self.progress = {}
        self.qr = None
        self.attempted = True
        self.secret.delete()

    def _activate(self, client, remember, course_data=None):
        uid = client.uid()
        previous = self.snapshots if self.owner == uid else {}
        self._clear()
        self.owner, self.client, self.authorized = uid, client, True
        self.snapshots = previous
        if remember:
            self._save()
        self._schedule(SECTIONS, course_data)

    def _expire(self):
        # 保留上一次成功的查询结果，失效的 Cookie 不再使用。
        self.client = Client()
        self.worker = None
        self.authorized = False
        self.progress = {}
        self.qr = None
        if self.saved:
            self._save()

    def _schedule(self, sections, course_data=None):
        # 仅新登录或手动刷新调用。每个会话一个串行队列，避免重复查询同一分类。
        for key in sections:
            self.progress.setdefault(key, "等待更新…")
            self.errors.pop(key, None)
        if self.worker and self.worker.is_alive():
            return
        self.worker = threading.Thread(target=self._sync, args=(self.client, course_data),
                                       name="learning-sync", daemon=True)
        self.worker.start()

    def _sync(self, client, course_data):
        while True:
            with self.lock:
                if client is not self.client:
                    return
                if not self.progress:
                    self.worker = None
                    return
                key = next(iter(self.progress))
                self.progress[key] = "正在更新…"

            def report(text):
                with self.lock:
                    if client is not self.client:
                        return False
                    self.progress[key] = text
                    return True

            result, error = None, ""
            try:
                result = client.fetch_section(key, report, course_data if key == "tasks" else None)
                if client.uid() != self.owner:
                    raise SignedOut()
            except SignedOut:
                if key == "inbox" and client.uid() == self.owner:
                    # 通知使用独立域名，单站失效不应中止课程同步。
                    error = "收件箱未授权，请重新登录学习通。"
                else:
                    with self.lock:
                        if client is self.client:
                            self._expire()
                    return
            except PageError as exc:
                error = str(exc)
            except Exception:
                error = "更新失败，请检查网络后重试。"
            with self.lock:
                if client is not self.client:
                    return
                if key == "tasks":
                    course_data = None
                self.progress.pop(key, None)
                if result is not None:
                    if key == "tasks" and key in self.snapshots:
                        _merge_tasks(result, self.snapshots[key])
                    if key == "inbox" and result.get("warning") and key in self.snapshots:
                        _merge_inbox(result, self.snapshots[key])
                    if key not in ("tasks", "inbox") and result.get("warning") and key in self.snapshots:
                        error = result["warning"]
                    else:
                        self.snapshots[key] = dict(result, updated=int(time.time()))
                        if self.saved:
                            self._save()
                if error:
                    self.errors[key] = error

    def _state(self):
        return {"ready": self.authorized, "saved": self.saved, "cached": bool(self.snapshots)}

    def _snapshot(self, section):
        return {**self._state(), "data": self.snapshots.get(section),
                "progress": self.progress.get(section, ""), "failure": self.errors.get(section, "")}

    def finish_android_login(self, api, web, catalog, remember, notice=""):
        """仅由应用内的原生登录窗口调用。按查询主机隔离会话，验证通过才替换旧会话。"""
        client = Client()
        try:
            for url, header in ((MOOC, api), (MIDDLE, web), (CATALOG, catalog), (INBOX, notice)):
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
                self._activate(client, remember, data)
            return "ready"
        except (PageError, ValueError):
            return "verify"
        except Exception:
            return "retry"

    def _start(self, remember):
        self.qr = None
        client = Client()
        form = fields(read_page(client.read(LOGIN), login=True))
        if not form.get("uuid") or not form.get("enc"):
            raise PageError("登录页未提供二维码，请稍后重试。")
        url = PASSPORT + "/createqr?" + urlencode({"uuid": form["uuid"], "fid": -1})
        png = client.read(url, referer=LOGIN, image=True)
        keys = ("uuid", "enc", "doubleFactorLogin", "forbidotherlogin")
        flow = secrets.token_hex(12)
        self.qr = (flow, time.monotonic() + 120, png, {k: form.get(k) or "0" for k in keys}, remember, client)
        return {"flow": flow}

    def image(self, flow):
        with self.lock:
            if self.qr and self.qr[0] == flow and time.monotonic() < self.qr[1]:
                return self.qr[2]
            return None

    def _poll(self, flow):
        if not self.qr or self.qr[0] != flow:
            raise PageError("二维码已失效，请重新获取。")
        _, deadline, _, form, remember, client = self.qr
        if time.monotonic() >= deadline:
            self.qr = None
            raise PageError("二维码已过期，请重新获取。")
        data = client.data(PASSPORT + "/getauthstatus/v2", form=form, referer=LOGIN)
        if str(data.get("status")).lower() in ("true", "1"):
            self.qr = None
            if str(data.get("containTwoFactorLogin")).lower() in ("true", "1") or not client.uid():
                raise PageError("未能确认登录，请先在学习通官方页面完成安全验证。")
            self._activate(client, remember)
            return {"state": "ready", "saved": self.saved}
        state = str(data.get("type"))
        if state in ("2", "6", "7"):
            self.qr = None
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
                self.qr = None
            return {}
        if action == "poll":
            return self._poll(body.get("flow"))
        self._restore()
        if self.authorized and not self.client.uid():
            self._expire()
        if action == "state":
            return self._state()
        section = body.get("section")
        if action in ("snapshot", "refresh") and section in SECTIONS:
            if action == "refresh":
                if not self.authorized:
                    raise SignedOut()
                self._schedule([section])
            return self._snapshot(section)
        raise PageError("未知的学习通请求。")

    def request(self, action, body):
        with self.lock:
            try:
                return {"ok": True, **self._dispatch(action, body)}
            except SignedOut as exc:
                try:
                    self._expire()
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
