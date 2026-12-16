# -*- coding: utf-8 -*-
"""不接 AI agent 时，也能回答一部分常见问法。

把问题拆成“谁（会话）+ 什么时候（时间范围）+ 要什么（意图）”，直接走查询层。
识别不了的问法返回 None，由上层提示用户接入 agent。
"""
import datetime
import re
import time

WD = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_KIND_WORDS = [
    ("file", r"文件|文档|表格|压缩包|\bpdf\b|\bexcel\b|\bxlsx\b|\bdocx\b|\bppt\b"),
    ("image", r"图片|照片|截图|图"),
    ("video", r"视频|录像"),
    ("voice", r"语音|录音"),
    ("link", r"链接|网址|文章|公众号"),
    ("sticker", r"表情|表情包"),
]
_EARLIEST = r"最早|第一次|第一条|什么时候认识|何时认识|刚认识|初次|什么时候加的|何时加的|刚加"
_STATS = r"多少条|几条|统计|聊了多久|聊了多少|频率|数量"
_WHOIS = r"是谁|微信号|谁的备注|什么来头|哪个人"
_LATEST = r"最近一次|最后一次|最后一条|最近聊了|最近说了|最新的"


def _mk(y, m, d, h=0, mi=0):
    try:
        return int(time.mktime((y, m, d, h, mi, 0, 0, 0, -1)))
    except (ValueError, OverflowError):
        return None


def _fmt(ts, with_time=True):
    try:
        dt = datetime.datetime.fromtimestamp(ts)
    except (ValueError, OSError, OverflowError):
        return ""
    return dt.strftime("%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d")


def _cn_int(s):
    """把“3 / 三 / 十 / 十二 / 二十”这类数字转成整数。"""
    if not s:
        return 1
    if s.isdigit():
        return int(s)
    digits = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if "十" in s:
        a, _, b = s.partition("十")
        return digits.get(a, 1) * 10 + digits.get(b, 0)
    return digits.get(s, 1)


def _span(start, end, label, kind):
    return {"start": start, "end": end, "label": label, "kind": kind}


def parse_time(text, now=None):
    """识别问题里的时间说法。返回 {start, end, label, kind} 或 None。"""
    now = now or datetime.datetime.now()
    t = text.strip()
    this_year = now.year

    # 2024-03-18 到 2024-03-20 / 3月18日~3月20日
    m = re.search(r"(?:(\d{4})[年\-./])?(\d{1,2})[月\-./](\d{1,2})[日号]?\s*(?:到|至|~|—|-|和|与)\s*(?:(\d{4})[年\-./])?(\d{1,2})[月\-./](\d{1,2})[日号]?", t)
    if m:
        y1, mo1, d1, y2, mo2, d2 = m.groups()
        y1 = int(y1) if y1 else this_year
        y2 = int(y2) if y2 else (y1 if int(mo2) >= int(mo1) else y1 + 1)
        s = _mk(y1, int(mo1), int(d1))
        e = _mk(y2, int(mo2), int(d2))
        if s and e and e >= s:
            return _span(s, e + 86400, "%s 到 %s" % (_fmt(s, False), _fmt(e, False)), "range")

    # 2026-09-10 / 9月10号 / 9.10
    m = re.search(r"(?:(\d{4})[年\-./])?(\d{1,2})[月\-./](\d{1,2})[日号]?(?![\d月\-./])", t)
    if m and not re.search(r"\d+\s*(天|日|周|个月|月)(?![-\d])", t[: m.start()]):
        y, mo, d = int(m.group(1)) if m.group(1) else this_year, int(m.group(2)), int(m.group(3))
        s = _mk(y, mo, d)
        if s and not m.group(1) and s > int(now.timestamp()):
            s = _mk(y - 1, mo, d)
        if s:
            return _span(s, s + 86400, _fmt(s, False), "day")

    # 上个月 / 这个月 / 本月
    m = re.search(r"(上|这|本)个?月", t)
    if m:
        y, mo = now.year, now.month
        if m.group(1) == "上":
            mo -= 1
        if mo == 0:
            y, mo = y - 1, 12
        s = _mk(y, mo, 1)
        e = _mk(y + (mo == 12), mo % 12 + 1, 1)
        label = "%d 年 %d 月" % (y, mo)
        if s and e:
            return _span(s, e, label, "month")
    # 10月 / 2025年10月 / 去年10月 / 前年10月
    m = re.search(r"(前年|去年)?\s*(?:(\d{4})\s*年\s*)?(\d{1,2})\s*月(?!\s*\d{1,2}\s*[日号])(?!\s*\d+\s*(天|日))", t)
    if m and not re.search(r"最近\s*$", t[: m.start()]):
        offset = {"前年": 2, "去年": 1}.get(m.group(1), 0)
        y, mo = int(m.group(2)) if m.group(2) else this_year - offset, int(m.group(3))
        s = _mk(y, mo, 1)
        if s and not m.group(2) and not offset and s > int(now.timestamp()):
            s = _mk(y - 1, mo, 1)
            y -= 1
        e = _mk(y + (mo == 12), mo % 12 + 1, 1)
        if s and e:
            return _span(s, e, "%d 年 %d 月" % (y, mo), "month")

    # 今天 / 昨天 / 前天 / 大前天
    m = re.search(r"(大前天|前天|昨天|今天|今天到现在)", t)
    if m:
        back = {"今天": 0, "今天到现在": 0, "昨天": 1, "前天": 2, "大前天": 3}[m.group(1)]
        s = _mk(*(now - datetime.timedelta(days=back)).timetuple()[:3])
        return _span(s, s + 86400, _fmt(s, False), "day")

    # 上周末 / 这周末 / 周五 / 上周三 / 本周一
    m = re.search(r"(上|这|本)?(个)?(周|星期|礼拜)(末|[一二三四五六日天])", t)
    if m:
        prefix, unit, day = m.group(1), m.group(3), m.group(4)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        monday = today - datetime.timedelta(days=today.weekday())
        if day == "末":
            base = monday - datetime.timedelta(days=7 if prefix == "上" else (0 if today.weekday() >= 5 else 7))
            s, e = base + datetime.timedelta(days=5), base + datetime.timedelta(days=7)
            return _span(int(s.timestamp()), int(e.timestamp()), "上周末" if prefix == "上" else "周末", "weekend")
        wd = WD[day]
        if prefix == "上":
            d = monday - datetime.timedelta(days=7) + datetime.timedelta(days=wd)
        elif prefix in ("这", "本"):
            d = monday + datetime.timedelta(days=wd)
            if d > today:
                d -= datetime.timedelta(days=7)
        else:
            d = today - datetime.timedelta(days=(today.weekday() - wd) % 7)
        s = int(d.timestamp())
        return _span(s, s + 86400, _fmt(s, False) + "（%s%s%s）" % (prefix or "", unit, day), "day")

    # 最近一周 / 最近3天 / 最近三个月 / 近一个月 / 这一周
    m = re.search(r"(?:最近|近|这)(?:的)?([0-9]+|[一二两三四五六七八九十]+)?\s*(天|日|周|星期|个?月)", t)
    if m:
        n = _cn_int(m.group(1))
        unit = m.group(2)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if unit in ("天", "日"):
            start = today - datetime.timedelta(days=n - 1)
        elif unit in ("周", "星期"):
            start = today - datetime.timedelta(days=7 * n)
            if not m.group(1):
                start = today - datetime.timedelta(days=today.weekday())
        else:
            first = today.replace(day=1)
            for _ in range(n):
                first = (first - datetime.timedelta(days=1)).replace(day=1)
            start = first
        return _span(int(start.timestamp()), int(now.timestamp()) + 1, m.group(0), "recent")

    # 去年 / 今年 / 2025年
    m = re.search(r"(前年|去年|今年)|(\d{4})\s*年(?!\s*\d)", t)
    if m:
        if m.group(1):
            y = now.year - {"前年": 2, "去年": 1, "今年": 0}[m.group(1)]
        else:
            y = int(m.group(2))
        s, e = _mk(y, 1, 1), _mk(y + 1, 1, 1)
        if s and e:
            return _span(s, e, "%d 年" % y, "year")
    return None


def find_contacts(queries, text):
    """在问题里找联系人。返回 (选中的 username 或 None, 重名候选列表)。"""
    low = (text or "").lower()
    if not low:
        return None, []
    best = {}
    for username, c in queries.contacts().items():
        if c.get("deleted"):
            continue
        for rank, (field, value) in enumerate((("remark", c.get("remark")), ("nickname", c.get("nickname")), ("alias", c.get("alias")))):
            v = (value or "").strip()
            if len(v) < 2 or v in ("我", "我自己"):
                continue
            pos = low.find(v.lower())
            if pos < 0:
                continue
            key = (len(v), -rank, -pos)
            if username not in best or key > best[username][0]:
                best[username] = (key, v, field, pos)
    if not best:
        return None, []
    ordered = sorted(best.items(), key=lambda kv: kv[1][0], reverse=True)
    top = ordered[0][1]
    same = [kv for kv in ordered if kv[1][1] == top[1]]  # 匹配到同一个词的所有人
    if len(same) > 1:
        values = {kv[1][1] for kv in same}
        if len(values) > 1:
            return min(same, key=lambda kv: kv[1][3])[0], []  # 同时提到了不同的人：取最先提到的那个
        matched = top[1].lower()
        extra = []
        for username, c in queries.contacts().items():
            # 名字以这个词开头的也算候选，比如问“小李”时把“小李同学”列出来
            if username in best or c.get("deleted"):
                continue
            for rank, (field, value) in enumerate((("remark", c.get("remark")), ("nickname", c.get("nickname")), ("alias", c.get("alias")))):
                if (value or "").strip().lower().startswith(matched):
                    extra.append((username, (None, value.strip(), field, -1)))
                    break
        opts = []
        for username, (key, v, field, pos) in same + extra:
            info = queries.info(username)
            label = {"remark": "备注匹配", "nickname": "昵称匹配", "alias": "微信号匹配"}[field]
            suffix = " · %s" % info["nickname"] if info["nickname"] and info["nickname"] != info["name"] else ""
            opts.append({"id": username, "label": info["name"], "sub": label + suffix})
        return None, opts
    return ordered[0][0], []


def _keyword(text):
    """问题里要搜的关键词：带引号的，或“提到 / 关于 / 聊过 XX 的消息”。"""
    m = re.search(r"[“\"「『]([^”\"」』\n]{1,40})[”\"」』]", text)
    if m:
        return m.group(1).strip()
    if re.search(r"聊了什么|说了什么|讲了什么|说了啥|聊了啥|聊天记录", text):
        return None  # 问的是“整段记录”，不是关键词
    m = re.search(r"提到(?:过)?\s*[“\"「]?(.{1,20}?)\s*(?:的?(?:消息|内容|事情|话题|记录)|$)", text)
    if not m:
        m = re.search(r"(?:关于|讲过|聊过|说过)\s*[“\"「]?(.{1,20}?)\s*的(?:消息|内容|事情|话题|记录)", text)
    if m:
        kw = m.group(1).strip(" ，。？?的")
        return kw or None
    return None


def _kind(text):
    for kind, pattern in _KIND_WORDS:
        if re.search(pattern, text):
            return kind
    return None


def _thread(username, **kw):
    t = {"username": username}
    t.update({k: v for k, v in kw.items() if v is not None and v != ""})  # 注意 0 是有意义的（从最早开始）
    return t


def _thread_from(t, **kw):
    """把时间范围记进 thread，翻页时才能保持在同一个范围内。

    单日从头开始取（around_ts）；更长的区间取其中最新的一段，并限制在范围 [start, end) 内。
    """
    if not t:
        return dict(kw, around_ts=None, from_ts=None, until_ts=None)
    # 单日：从当天第一条开始取，并限制在当天之内；更长的区间：取其中最新的一段，同样限制在范围内
    return dict(kw, around_ts=t["start"] if t["kind"] == "day" else None, from_ts=t["start"], until_ts=t["end"])


def _thread_result(app, username, title, t, types=None, q=None):
    params = _thread_from(t, types=types, q=q)
    page = app.queries.messages(username, limit=50, **params)
    return {
        "type": "messages", "contact": page["contact"], "title": title,
        "range": t["label"] if t else "", "count": len(page["messages"]), "summary": None,
        "messages": page["messages"], "older": page["older"], "newer": page["newer"],
        "thread": _thread(username, **params), "by": "builtin",
    }


def _need_agent(text):
    return {
        "type": "need_agent", "title": "这个问题我需要 AI agent 帮忙才能回答",
        "detail": "没接入 agent 时，我只能回答几种固定的问法：某个人的最早聊天、某天的聊天记录、带关键词的消息、文件图片等。",
        "acts": [["去设置里接入 agent", "__connect__"], ["看看我能直接回答的问法", "帮助"]],
    }


def _help_result():
    return {
        "type": "answer",
        "main": "不接 agent 时，我能直接回答这几类问题：",
        "sub": "想问更自由的问题（比如“帮我总结一下上周和老板聊了什么”），在设置里点“让 agent 接入”。",
        "facts": [
            ["最早聊天", "我和张三最早一次聊天是什么时候"],
            ["某天记录", "查 2026-09-10 和张三的聊天记录"],
            ["找关键词", "张三提到预算的消息"],
            ["找文件", "小李上周发我的文件"],
        ],
        "clickable": True,
    }


def answer(app, text, context=None, now=None):
    """返回结果字典；识别不了返回 None。now 只给测试用：固定“现在”，相对时间（上周五、上个月）才有确定答案。"""
    text = (text or "").strip()
    if not text:
        return None
    if re.fullmatch(r"帮助|help|你能做什么|怎么用|？|\?", text, re.I):
        return _help_result()
    q = app.queries
    now = now or datetime.datetime.now()
    t = parse_time(text, now)
    contact, options = find_contacts(q, text)
    chosen = (context or {}).get("username") if isinstance(context, dict) else None
    if chosen and (chosen in q.contacts() or chosen == q.engine.my_username):
        contact, options = chosen, []  # 用户已经选过是谁：以他的选择为准，不再追问
    if options:
        return {"type": "choice", "title": "你问的是哪一位？", "options": options, "text": text}
    if contact is None and chosen and q.info(chosen).get("username"):
        contact = chosen

    if re.search(_EARLIEST, text):
        if not contact:
            return _need_agent(text)
        info = q.info(contact)
        st = q.stats(contact)
        if not st["count"]:
            return {"type": "empty", "title": "没有找到和「%s」的聊天记录" % info["name"], "detail": "这个会话在本机的数据里还没有消息。", "acts": []}
        page = q.messages(contact, around_ts=0, limit=3)
        first = page["messages"][0]
        who = "你" if first["me"] else "对方"
        main = "你和「%s」最早的一次聊天是 %s" % (info["name"], first["time"][:16])
        sub = "第一条是%s发的：%s" % (who, first["text"][:40])
        return {
            "type": "answer", "main": main, "sub": sub,
            # 落盘的问答历史只保存这一句（不带聊天原文，M-3）；读回来时再用第一条消息把它补全。下划线开头的键不会返回给页面
            "_sub_head": "第一条是%s发的" % who,
            "facts": [["最早聊天", first["time"][:16]], ["全部消息", "%s 条" % format(st["count"], ",")], ["最近聊天", st["last_time"][:16]]],
            "first": page["messages"], "thread": _thread(contact, around_ts=0, limit=50, n_first=len(page["messages"])), "by": "builtin",
        }

    if re.search(_STATS, text) and contact:
        info = q.info(contact)
        st = q.stats(contact)
        if not st["count"]:
            return {"type": "empty", "title": "没有找到和「%s」的聊天记录" % info["name"], "detail": "", "acts": []}
        years = sorted(st["years"].items(), key=lambda kv: -kv[1])
        top = ("聊得最多的是 %s 年（%s 条）" % (years[0][0], format(years[0][1], ","))) if years else ""
        return {
            "type": "answer",
            "main": "你和「%s」在本机共有 %s 条消息" % (info["name"], format(st["count"], ",")),
            "sub": "时间从 %s 到 %s。%s" % (st["first_time"][:10], st["last_time"][:10], top),
            "facts": [["最早聊天", st["first_time"][:16]], ["全部消息", "%s 条" % format(st["count"], ",")], ["最近聊天", st["last_time"][:16]]],
            "by": "builtin",
        }

    if re.search(_WHOIS, text) and contact and not t:
        info = q.info(contact)
        kind = {"group": "群聊", "official": "公众号", "friend": "好友", "other": "联系人"}.get(info["kind"], "联系人")
        lines = ["备注：%s" % (info["remark"] or "（没有）"), "昵称：%s" % (info["nickname"] or info["name"]), "微信号：%s" % (info["alias"] or "（看不到）")]
        return {"type": "answer", "main": "「%s」是你的%s" % (info["name"], kind), "sub": " · ".join(lines), "facts": [], "by": "builtin"}

    keyword = _keyword(text)
    kind = _kind(text)
    wants_log = bool(re.search(r"聊天记录|聊了什么|说了什么|记录", text))
    if contact:
        info = q.info(contact)
        name = info["name"]
        if keyword:
            return _thread_result(app, contact, "和「%s」提到“%s”的消息" % (name, keyword), t, q=keyword)
        if kind and not t and kind == "file":
            items = q.files(contact, "file", 100)
            return {"type": "files", "contact": info, "scope": "全部", "title": "和「%s」收发的文件" % name, "files": items, "count": len(items), "thread": _thread(contact, kinds="file"), "by": "builtin"}
        if kind or wants_log or t:
            label = ("%s%s" % (_KIND_LABEL.get(kind, ""), "记录")) if kind else "聊天记录"
            title = "和「%s」的%s" % (name, label)
            return _thread_result(app, contact, title, t, types=kind)
        if re.search(_LATEST, text):
            return _thread_result(app, contact, "和「%s」最近的聊天" % name, None)
    elif t and kind == "file":
        items = q.files(None, "file", 100)
        return {"type": "files", "contact": None, "scope": "全部会话", "title": "所有会话里的文件", "files": items, "count": len(items), "by": "builtin"}
    if re.search(r"文件|文档", text) and not contact:
        items = q.files(None, "file", 100)
        if items:
            return {"type": "files", "contact": None, "scope": "全部会话", "title": "所有会话里的文件", "files": items, "count": len(items), "by": "builtin"}
    if keyword and not contact:
        hits = q.search_all(keyword, 100)
        return {
            "type": "messages", "contact": {"name": "全部会话", "username": "", "is_group": False}, "title": "所有会话里提到“%s”的消息" % keyword,
            "range": "", "count": len(hits), "summary": "", "messages": hits, "older": {"cursor": None, "has_more": False}, "newer": {"cursor": None, "has_more": False},
            "by": "builtin",
        }
    return None


_KIND_LABEL = {"image": "图片", "video": "视频", "voice": "语音", "link": "链接", "sticker": "表情", "file": "文件"}

