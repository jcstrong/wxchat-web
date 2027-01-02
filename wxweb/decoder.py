# -*- coding: utf-8 -*-
"""消息解码：把库里的一行翻译成适合网页展示的结构。"""
import html
import re

try:
    import compression.zstd as _stdlib_zstd
except Exception:
    _stdlib_zstd = None

try:
    import zstandard as _zstd
except Exception:  # 可选依赖：没装时，压缩存储的内容只能显示占位
    _zstd = None

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def split_type(v):
    """微信把“子类型”放在高 32 位。例如 25769803825 = 49 + (6 << 32) 表示“文件”。"""
    v = int(v or 0)
    return v & 0xFFFFFFFF, v >> 32


def type_value(base, sub=0):
    return base + (sub << 32)


# 各类消息对应的 local_type 取值（给 SQL 过滤用）
TYPE_VALUES = {
    "text": [type_value(1, 0), type_value(1, 57)],
    "image": [3, type_value(3, 57)],
    "voice": [34],
    "video": [43, type_value(49, 4)],
    "sticker": [47, type_value(49, 8)],
    "file": [type_value(49, 6)],
    "link": [type_value(49, 5)],
    "system": [10000, 10002],
    "card": [42],
    "location": [48, type_value(49, 17)],
    "call": [50],
    "redpacket": [type_value(49, 57), type_value(49, 2001)],
    "transfer": [type_value(49, 2000)],
    "miniprogram": [type_value(49, 33), type_value(49, 36)],
    "forward": [type_value(49, 19)],
    "channels": [type_value(49, 51), type_value(49, 63)],
    "music": [type_value(49, 3)],
}

_APP_KIND = {
    5: "link", 6: "file", 57: "redpacket", 2001: "redpacket", 2000: "transfer",
    33: "miniprogram", 36: "miniprogram", 19: "forward", 51: "channels", 63: "channels",
    3: "music", 8: "sticker", 4: "video", 17: "location",
}
_BASE_LABEL = {1: "消息", 3: "图片", 34: "语音", 43: "视频", 47: "表情", 47 + 0: "表情", 49: "文件或链接", 42: "名片", 48: "位置"}


class ContentDecoder:
    """还原 message_content。文本直接返回；被 zstd 压缩的二进制需要（可选的）字典来解压。"""

    def __init__(self, dicts=None):
        self.dicts = {int(k): bytes(v) for k, v in (dicts or {}).items() if v}
        self._ctx = {}
        self._plan = {}

    def text(self, raw, ct=0):
        if raw is None:
            return ""
        if isinstance(raw, str):
            return raw
        b = bytes(raw)
        if not b:
            return ""
        if ct in (3, 4) or b[:4] == ZSTD_MAGIC:
            return self._zstd_text(b, ct)
        try:
            return b.decode("utf-8")
        except UnicodeDecodeError:
            return b.decode("utf-8", "replace")

    def _dctx(self, did):
        ctx = self._ctx.get(did)
        if ctx is None:
            if _stdlib_zstd is not None:
                if did is not None:
                    blob = self.dicts[did]
                    try:
                        ctx = _stdlib_zstd.ZstdDict(blob)
                    except ValueError:
                        ctx = _stdlib_zstd.ZstdDict(blob, is_raw=True)
                else:
                    ctx = False
            else:
                kw = {}
                if did is not None:
                    kw["dict_data"] = _zstd.ZstdCompressionDict(self.dicts[did])
                ctx = _zstd.ZstdDecompressor(**kw)
            self._ctx[did] = ctx
        return ctx

    def _try(self, did, data):
        try:
            if _stdlib_zstd is not None:
                d = self._dctx(did)
                out = _stdlib_zstd.decompress(data, zstd_dict=d) if d else _stdlib_zstd.decompress(data)
            else:
                out = self._dctx(did).decompressobj().decompress(data)
        except Exception:
            return None
        try:
            return out.decode("utf-8")
        except UnicodeDecodeError:
            return out.decode("utf-8", "replace")

    def _zstd_text(self, b, ct):
        if _stdlib_zstd is None and _zstd is None:
            return ""
        plan = self._plan.get(ct)
        tries = []
        if plan:
            tries.append(plan)
        if b[:4] == ZSTD_MAGIC:
            if (None, 0) not in tries:
                tries.append((None, 0))
            for did in self.dicts:
                if (did, 0) not in tries:
                    tries.append((did, 0))
        if ct == 4 and len(b) > 4:
            head = b[:4]
            for did in (int.from_bytes(head, "little"), int.from_bytes(head, "big")):
                if did in self.dicts and (did, 4) not in tries:
                    tries.append((did, 4))
            if (None, 4) not in tries:
                tries.append((None, 4))
            for did in self.dicts:
                if (did, 4) not in tries:
                    tries.append((did, 4))
        elif ct == 3:
            if (None, 0) not in tries:
                tries.append((None, 0))
            for did in self.dicts:
                if (did, 0) not in tries:
                    tries.append((did, 0))
        else:
            if (None, 0) not in tries:
                tries.append((None, 0))
        for did, skip in tries:
            out = self._try(did, b[skip:])
            if out is not None:
                self._plan[ct] = (did, skip)
                return out
        return ""


def _tag(xml, tag):
    m = re.search(r"<%s(?:\s[^>]*)?>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</%s>" % (tag, tag), xml or "", re.S)
    return html.unescape(m.group(1).strip()) if m else ""


def _attr(xml, tag, attr):
    m = re.search(r"<%s\b[^>]*\b%s=\"([^\"]*)\"" % (tag, attr), xml or "")
    return html.unescape(m.group(1)) if m else ""


def _int(s):
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return 0


def _fmt_dur(sec):
    return "%d:%02d" % (sec // 60, sec % 60)


def _quote(xml):
    m = re.search(r"<refermsg>(.*?)</refermsg>", xml or "", re.S)
    if not m:
        return None
    blk = m.group(1)
    text = _tag(blk, "content")
    if _int(_tag(blk, "type")) != 1 or not text:
        text = "[%s]" % _BASE_LABEL.get(_int(_tag(blk, "type")), "消息")
    return {"name": _tag(blk, "displayname"), "text": text}


def decode_content(text, local_type):
    """返回统一结构：type / text / title / file / link / duration / quote。"""
    base, sub = split_type(local_type)
    xml = text or ""
    out = {"type": "other", "text": "", "title": "", "file": None, "link": None, "duration": None, "quote": None}

    if sub == 57 and "<refermsg>" in xml:
        out["quote"] = _quote(xml)
        if base in (1, 49):
            title = _tag(xml, "title")
            out.update(type="quote", text=title or "「消息」", title=title)
            return out

    if base == 1:
        out.update(type="text", text=xml)
    elif base == 3:
        out.update(type="image", text="[图片]")
    elif base == 34:
        dur = _int(_attr(xml, "voicemsg", "voicelength")) // 1000
        out.update(type="voice", text="[语音] %d″" % dur if dur else "[语音]", duration=dur)
    elif base == 43:
        dur = _int(_attr(xml, "videomsg", "playlength"))
        out.update(type="video", text="[视频] " + _fmt_dur(dur) if dur else "[视频]", duration=dur)
    elif base == 47:
        out.update(type="sticker", text="[动图]" if sub == 8 else "[表情]")
    elif base == 42:
        out.update(type="card", text="[名片] " + _attr(xml, "msg", "nickname"))
    elif base == 48:
        name = _attr(xml, "location", "poiname") or _attr(xml, "location", "label")
        out.update(type="location", text="[位置] " + name)
    elif base == 50:
        dur = _int(_attr(xml, "voipmsg", "dur")) // 1000
        kind = "视频通话" if _attr(xml, "voipmsg", "type") == "1" else "语音通话"
        out.update(type="call", text="[%s] %s" % (kind, _fmt_dur(dur) if dur else "未接通"), duration=dur)
    elif base in (10000, 10002):
        shown = xml
        m = re.search(r"<newmsginfo>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</newmsginfo>", xml, re.S)
        if m:
            shown = html.unescape(m.group(1))
        elif xml.lstrip().startswith("<"):
            shown = html.unescape(re.sub(r"<[^>]+>", "", xml)).strip()
        out.update(type="system", text=shown)
    elif base == 49:
        kind = _APP_KIND.get(sub, "app")
        title = _tag(xml, "title")
        des = _tag(xml, "des")
        if kind == "file":
            name = title or "未命名文件"
            size = _int(_tag(xml, "totallen"))
            out.update(type="file", text="[文件] " + name, title=name,
                       file={"name": name, "size": size, "ext": _tag(xml, "fileext")})
        elif kind == "link":
            url = _tag(xml, "url")
            shown = title or des or url
            out.update(type="link", text="[链接] " + shown, title=shown,
                       link={"title": shown, "url": url, "source": _tag(xml, "sourcedisplayname"), "desc": des})
        elif kind == "redpacket":
            out.update(type="redpacket", text="[红包] " + (title or "微信红包"))
        elif kind == "transfer":
            out.update(type="transfer", text="[转账] " + (_tag(xml, "pay_memo") or title))
        elif kind == "miniprogram":
            out.update(type="miniprogram", text="[小程序] " + (title or _tag(xml, "sourcedisplayname")))
        elif kind == "forward":
            m = re.search(r'<dataitem\b[^>]*\bcount="(\d+)"', xml)
            out.update(type="forward", text="[聊天记录]" + (" · %s 条" % m.group(1) if m else ""), title=title)
        elif kind == "channels":
            out.update(type="channels", text="[视频号] " + (title or _tag(xml, "desc") or _tag(xml, "nickname")))
        elif kind == "music":
            out.update(type="music", text="[音乐] " + title)
        elif kind == "sticker":
            out.update(type="sticker", text="[动图]")
        elif kind == "video":
            out.update(type="video", text="[视频] " + (title or ""), title=title)
        elif kind == "location":
            out.update(type="location", text="[位置] " + (title or ""))
        elif sub == 62 and ("<patMsg>" in xml or "<patinfo>" in xml or "<template>" in xml or "<templete>" in xml):
            tpl = _tag(xml, "template") or _tag(xml, "templete")
            cleaned = re.sub(r"\$\{[^}]+\}", "", tpl).strip() if tpl else ""
            out.update(type="system", text=cleaned or "拍了拍")
        elif sub == 74 and title:
            size = _int(_tag(xml, "totallen"))
            out.update(type="file", text="[文件] " + title, title=title,
                       file={"name": title, "size": size, "ext": _tag(xml, "fileext")})
        elif sub == 53:
            out.update(type="text", text=title or "[群接龙]")
        elif sub == 87:
            out.update(type="system", text="[群公告] " + title if title else "[群公告]")
        elif sub == 24:
            note = title or des
            out.update(type="app", text="[笔记] " + note if note else "[笔记]", title=note)
        else:
            out.update(type="app", text=("[%s] %s" % (sub, title)) if title else "[消息]")
    elif base == 51:
        out.update(type="status", text=xml)
    else:
        out.update(type="other", text="[消息]")
    return out
