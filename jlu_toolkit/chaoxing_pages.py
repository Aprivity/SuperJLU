"""学习通只读页面适配。只提取展示用文本，绝不向前端返回原站 HTML 或操作链接。"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import unquote


class PageError(Exception):
    """可直接展示的读取错误。"""


class SignedOut(PageError):
    def __init__(self):
        super().__init__("学习通登录已失效，请重新登录。")


class Element:
    def __init__(self, tag="", attrs=()):
        self.tag = tag
        self.attrs = {k: v or "" for k, v in attrs}
        self.parts = []

    def has(self, name):
        return name in self.attrs.get("class", "").split()

    def find(self, tag="", cls=""):
        stack = list(reversed(self.parts))
        while stack:
            node = stack.pop()
            if isinstance(node, Element):
                if (not tag or node.tag == tag) and (not cls or node.has(cls)):
                    yield node
                stack.extend(reversed(node.parts))

    def text(self):
        chunks, stack = [], list(reversed(self.parts))
        while stack:
            part = stack.pop()
            if isinstance(part, str):
                chunks.append(part)
            elif part.tag not in ("style", "script"):
                stack.extend(reversed(part.parts))
        return " ".join("".join(chunks).split())

    def first(self, tag="", cls=""):
        return next(self.find(tag, cls), Element())


class _Reader(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = [Element()]

    def handle_starttag(self, tag, attrs):
        node = Element(tag, attrs)
        self.stack[-1].parts.append(node)
        if tag not in ("area", "base", "br", "col", "embed", "hr", "img", "input",
                       "link", "meta", "param", "source", "track", "wbr"):
            self.stack.append(node)

    def handle_endtag(self, tag):
        for n in range(len(self.stack) - 1, 0, -1):
            if self.stack[n].tag == tag:
                del self.stack[n:]
                return

    def handle_data(self, data):
        self.stack[-1].parts.append(data)


def read_page(html, *, login=False):
    reader = _Reader()
    reader.feed(html)
    reader.close()
    page = reader.stack[0]
    if not login and ("登录" in page.first("title").text() or
                      any(i.attrs.get("type") == "password" for i in page.find("input"))):
        raise SignedOut()
    return page


def fields(page):
    return {i.attrs.get("id") or i.attrs.get("name"): i.attrs.get("value", "")
            for i in page.find("input")}


def _row(title, course, status, info, *, expired=False):
    done = bool(re.search("已提交|已完成|已交|已批|待批|已考|已作答|已结束|已过期|已截止", status))
    return dict(title=title, course=course, status=status or ("已过期" if expired else "状态未知"),
                info=info, pending=not (done or expired))


def _exam_id(link):
    # 只使用数字标识去重。不要访问或返回含登录信息的跳转地址。
    match = re.search(r"[?&](?:examId|taskrefId)=([0-9]+)", unquote(unquote(link)), re.I)
    return match[1] if match else ""


def parse_exam_table(html):
    page = read_page(html)
    table = page.first("table", "dataTable")
    if not table.tag:
        raise PageError("未识别网页版考试列表。")
    rows = []
    for tr in table.find("tr", "dataTr"):
        cols = [td.text() for td in tr.find("td")]
        if len(cols) < 6 or not cols[1]:
            raise PageError("网页版考试列表格式已变化。")
        timing = " · ".join(v for v in cols[2:4] if v)
        status = " · ".join(v for v in cols[4:6] if v and v != "--")
        row = _row(cols[1], "", status, timing)
        row["_id"] = _exam_id(tr.first("a").attrs.get("onclick", ""))
        rows.append(row)
    if not rows and table.first("td").tag and not re.search("暂无|没有|无数据", table.text()):
        raise PageError("未识别网页版考试记录。")
    return rows


def parse_list(html, kind):
    page = read_page(html)
    work = kind == "work"
    lists = list(page.find("ul", "nav" if work else "ks_list"))
    label = "作业" if work else "考试"
    if not lists and not re.search(r"(?:暂无|没有)(?:任何|相关|更多|待办|未完成的?)?" + label, page.text()):
        raise PageError(f"未识别学习通{label}列表，请在官方客户端核对。")
    result = []
    for ul in lists:
        for item in ul.find("li"):
            if work:
                option = next((e for e in item.find("div") if e.attrs.get("role") == "option"), item)
                spans = [s for s in option.find("span") if not s.has("fr")]
                title = option.first("p").text()
                row = _row(title, spans[1].text() if len(spans) > 1 else "",
                           spans[0].text() if spans else "", option.first(cls="fr").text())
            else:
                title = item.first("dt").text()
                expired = any("ks_02" in img.attrs.get("src", "") for img in item.find("img"))
                row = _row(title, "", item.first(cls="ks_state").text(),
                           " · ".join(i.text() for i in item.find("dd")), expired=expired)
                row["_id"] = _exam_id(item.attrs.get("data", ""))
            if title:
                result.append(row)
            elif item.text() and not re.search("暂无|没有", item.text()):
                raise PageError(f"部分{label}格式无法识别，请在学习通核对。")
    return result


def _identifier(*values):
    return next((str(v) for v in values if re.fullmatch(r"[1-9][0-9]{0,19}", str(v))), "")


def parse_courses(data):
    channels = data.get("channelList")
    if not isinstance(channels, list) or data.get("result") is False:
        raise PageError("读取课程失败，请检查学习通登录状态。")
    courses, skipped = {}, 0
    enrolled = set()
    for ch in channels:
        if not isinstance(ch, dict):
            skipped += 1
            continue
        content = ch.get("content") or {}
        if not isinstance(content, dict):
            skipped += 1
            continue
        course = content.get("course")
        items = course.get("data") if isinstance(course, dict) else None
        if not isinstance(items, list) or not items:
            if course or str(ch.get("cataid")) == "100000002":
                skipped += 1
            continue
        for item in items:
            if not isinstance(item, dict):
                skipped += 1
                continue
            # 仅从链接提取数字标识，不跟随远端返回的 URL。
            url = str(item.get("courseSquareUrl") or "")
            ids = {k.lower(): v for k, v in re.findall(r"[?&](\w+)=([0-9]+)(?=&|$|#)", url)}
            key = (_identifier(item.get("id"), ids.get("courseid")),
                   _identifier(ch.get("key"), ids.get("classid"), content.get("id")),
                   _identifier(ch.get("cpi"), content.get("cpi"), item.get("cpi"), ids.get("personid")))
            if not all(key):
                skipped += 1
                continue
            if key[:2] not in enrolled:
                enrolled.add(key[:2])
                courses[key] = str(item.get("name") or "未命名课程")
    if channels and not courses and not skipped:
        raise PageError("未识别课程数据，请在学习通核对。")
    return courses, skipped


def _number(*values):
    return next((int(v) for v in values if re.fullmatch(r"[0-9]{1,9}", str(v))), None)


def pending_count(record):
    if not isinstance(record, dict):
        return None
    left = _number(record.get("unfinishcount"), record.get("jobUnfinishedCount"),
                   record.get("unfinishedCount"))
    total = _number(record.get("totalcount"), record.get("jobcount"), record.get("jobCount"))
    done = _number(record.get("finishcount"), record.get("finishtcount"), record.get("jobFinishCount"))
    if left is not None:
        if total and done is not None and left != total - done:
            return None
        return left
    if total == 0 and not done:
        return 0
    if total is None or done is None or done > total:
        return None
    return total - done


def course_totals(data):
    records = data.get("jobArray")
    if not isinstance(records, list) or data.get("status") is False:
        return {}
    totals = {}
    for row in records:
        if not isinstance(row, dict):
            continue
        key = _identifier(row.get("clazzId"))
        count = pending_count(row)
        if key and count is not None:
            totals[key] = count if totals.get(key, count) == count else None
    return totals


def chapter_data(data, cid, clazz):
    """移动端课程目录。不将课程总任务数误读成个人剩余数。"""
    for group in data.get("data") or []:
        if not isinstance(group, dict) or str(group.get("id", clazz)) != clazz:
            continue
        for course in (group.get("course") or {}).get("data") or []:
            if not isinstance(course, dict) or str(course.get("id", cid)) != cid:
                continue
            rows = (course.get("knowledge") or {}).get("data")
            if not isinstance(rows, list):
                continue
            if not rows and _number(course.get("jobcount")) == 0:
                return {}, 0
            parents = {_identifier(r.get("parentnodeid")) for r in rows if isinstance(r, dict)}
            nodes = {}
            for row in rows:
                if not isinstance(row, dict) or not (node := _identifier(row.get("id"))):
                    raise PageError("章节信息缺失")
                if node in parents:
                    continue
                title = f"{row.get('label') or ''} {row.get('name') or '未命名章节'}".strip()
                nodes[node] = title, pending_count(row)
            if nodes:
                if _number(course.get("jobcount")) and all(n == 0 for _, n in nodes.values()):
                    # 总数非零但章节全报零时，仍需核实个人进度。
                    nodes = {k: (t, None) for k, (t, _) in nodes.items()}
                return nodes, None
    raise PageError("未获取到课程目录")


def chapters(page):
    """返回章节编号、名称、目录标明的剩余数。缺失值和零必须区分。"""
    nodes = {}
    for section in page.find(cls="chapter_item"):
        match = re.fullmatch(r"cur(\d+)", section.attrs.get("id", ""))
        if not match:
            raise PageError("章节编号格式已变更。")
        num = section.first(cls="catalog_sbar").text()
        name = section.attrs.get("title") or section.first("a").text() or "未命名章节"
        badge = section.first(cls="catalog_points_yi").text()
        remaining = _number(badge, section.first(cls="orangeNew").text())
        tip = re.search(r"(\d+)\s*个待完成任务点", section.first(cls="bntHoverTips").text())
        if tip and remaining is None:
            remaining = _number(tip[1])
        if section.first(cls="icon_yiwanc").tag:
            remaining = 0
        if any(i.has("knowledgeJobCount") and i.attrs.get("value") == "0"
               for i in section.find("input")):
            remaining = 0
        nodes[match[1]] = ((num + " " + name).strip(), remaining)
    progress = re.search(r"已完成任务点\s*[:：]\s*(\d+)\s*/\s*(\d+)", page.text())
    total_left = int(progress[2]) - int(progress[1]) if progress else None
    if total_left is not None and total_left < 0:
        total_left = None
    if not nodes and total_left is None:
        raise PageError("未识别章节目录，无法判断任务点是否完成。")
    return nodes, total_left


def _notice_text(value):
    """将平台富文本转为纯文本。离线查看时不加载远程图片、不执行链接。"""
    if not isinstance(value, str):
        return ""
    blocks = re.sub(r"(?i)<(?:br\s*/?|/p|/div|/li)>", "\n", value)
    reader = _Reader()
    reader.feed(blocks)
    reader.close()
    parts, stack = [], [reader.stack[0]]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            parts.append(node)
        elif node.tag == "img":
            parts.append("[图片]")
        elif node.tag not in ("script", "style", "iframe", "object"):
            stack.extend(reversed(node.parts))
    return "\n".join(line.strip() for line in "".join(parts).splitlines() if line.strip())


def _notice_time(value):
    from datetime import datetime, timedelta, timezone
    raw = str(value or "").strip()
    if raw.isdecimal() and len(raw) in (10, 13):
        ts = int(raw) / (1000 if len(raw) == 13 else 1)
        return datetime.fromtimestamp(ts, timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    return raw[:32]


def parse_inbox(data):
    """兼容 notices.list、data.notices 和直接列表；格式不明时不覆盖缓存。"""
    cursor = None
    block = data
    for _ in range(6):
        if not isinstance(block, dict):
            break
        if any(str(block.get(k)).lower() in ("false", "-1") for k in ("result", "success", "status")):
            raise PageError("收件箱读取失败，请检查学习通登录状态。")
        cursor = block.get("lastGetId", cursor)
        block = next((block[k] for k in ("notices", "noticeList", "list", "data", "rows", "items", "results")
                      if isinstance(block.get(k), (list, dict))), None)
    if not isinstance(block, list):
        raise PageError("无法识别学习通收件箱，请在官方客户端核对。")
    rows = []
    for raw in block:
        if not isinstance(raw, dict):
            raise PageError("收件箱返回了无法识别的记录。")
        title = _notice_text(raw.get("noticeTitle") or raw.get("title"))
        body = _notice_text(raw.get("content") or raw.get("noticeContent"))
        if not (title or body):
            raise PageError("部分通知无法读取，请在学习通核对。")
        sender = _notice_text(raw.get("createrName") or raw.get("creatorName") or raw.get("senderName"))
        course = _notice_text(raw.get("courseName"))
        stamp = _notice_time(raw.get("completeTime") or raw.get("time") or
                             raw.get("createDate") or raw.get("publishTime"))
        flag = str(raw.get("isRead", raw.get("isread"))).lower()
        status = {"true": "已读", "1": "已读", "false": "未读", "0": "未读"}.get(flag, "状态未知")
        identity = str(raw.get("id") or raw.get("noticeId") or "")
        rows.append((identity, dict(title=title or "无标题通知", course=" · ".join(filter(None, (sender, course))),
                                    info=stamp, status=status, pending=status == "未读",
                                    body=body or "无文字正文，请到学习通查看附件。")))
    return rows, str(cursor or "")
