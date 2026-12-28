# -*- coding: utf-8 -*-
"""图片资源定位与 .dat 解密。支持明文、旧版单字节 XOR，以及微信 4.x 的 V1/V2 容器。"""
import datetime
import hashlib
import html
import json
import os
import re
import struct

V1_MAGIC = b"\x07\x08V1\x08\x07"
V2_MAGIC = b"\x07\x08V2\x08\x07"
V1_AES_KEY = b"cfcd208495d565ef"

_HEADER_SIZE = 15
_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_IMG_FILE_RE = re.compile(r"^[0-9a-zA-Z_.-]+\.(?:dat|jpg|jpeg|png|gif|webp|bmp)$", re.I)
_STATISTIC_RE = re.compile(r"^key_(\d+)_.*\.statistic$")

_TRAILERS = {
    "image/jpeg": b"\xff\xd9",
    "image/png": b"IEND\xaeB`\x82",
    "image/gif": b"\x00;",
}

_LEGACY_MAGICS = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"RIFF", "image/webp"),
    (b"BM", "image/bmp"),
)

_THUMB_SUFFIXES = ("_t.dat", "_c.dat", ".dat", "_h.dat", ".jpg", ".png", ".gif", ".webp")
_FULL_SUFFIXES = ("_h.dat", ".dat", "_c.dat", "_t.dat", ".jpg", ".png", ".gif", ".webp")


def sniff_image(data):
    """按文件头魔数识别图片 MIME 类型。"""
    if not data:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:2] == b"BM":
        return "image/bmp"
    return None


def _xor_bytes(data, key):
    key &= 0xFF
    if key == 0 or not data:
        return data
    table = bytes(i ^ key for i in range(256))
    return data.translate(table)


def _deduce_tail_xor(mime, tail):
    """从图片尾部特征反推单字节 XOR 密钥。"""
    trailer = _TRAILERS.get(mime)
    if not trailer or not tail:
        return None
    n = min(len(tail), len(trailer))
    keys = {tail[-n + i] ^ trailer[-n + i] for i in range(n)}
    if len(keys) == 1:
        return next(iter(keys))
    return None


def _decrypt_vx(data, aes, keys, xor_keys):
    """解密微信 4.x V1 / V2 容器（15 字节头 + AES-128-ECB 段 + 明文段 + XOR 尾段）。"""
    if len(data) < _HEADER_SIZE:
        return None
    aes_size, xor_size = struct.unpack_from("<II", data, 6)
    aligned_aes = (aes_size + (16 - (aes_size % 16))) if aes_size > 0 else 0
    if _HEADER_SIZE + aligned_aes + xor_size > len(data) and aes_size % 16 == 0:
        aligned_aes = aes_size
    if _HEADER_SIZE + aligned_aes + xor_size > len(data):
        return None
    aes_end = _HEADER_SIZE + aligned_aes
    tail_start = len(data) - xor_size
    aes_ct = data[_HEADER_SIZE:aes_end]
    mid = data[aes_end:tail_start]
    tail = data[tail_start:] if xor_size else b""

    if aligned_aes == 0:
        mime = sniff_image(mid[:16])
        if not mime:
            return None
        xk = _deduce_tail_xor(mime, tail)
        if xk is None:
            xk = xor_keys[0] if xor_keys else 0
        return mid + _xor_bytes(tail, xk), mime

    seen = set()
    for key in keys:
        if not key or len(key) != 16 or key in seen:
            continue
        seen.add(key)
        try:
            aes_plain = aes.decrypt_ecb(key, aes_ct)[:aes_size]
        except Exception:
            continue
        mime = sniff_image(aes_plain + mid[:16])
        if mime:
            xk = _deduce_tail_xor(mime, tail)
            if xk is None:
                xk = xor_keys[0] if xor_keys else 0
            return aes_plain + mid + _xor_bytes(tail, xk), mime
    return None


def _decrypt_legacy_xor(data):
    """尝试旧版单字节 XOR 图片格式。"""
    if len(data) < 12:
        return None
    for magic, expected_mime in _LEGACY_MAGICS:
        k = data[0] ^ magic[0]
        head_ok = all((data[i] ^ k) == magic[i] for i in range(1, len(magic)))
        if not head_ok:
            continue
        if expected_mime == "image/webp":
            if not all((data[8 + i] ^ k) == b"WEBP"[i] for i in range(4)):
                continue
        out = _xor_bytes(data, k)
        mime = sniff_image(out)
        if mime:
            return out, mime
    return None


def decrypt_dat(data, aes=None, v2_keys=(), xor_keys=()):
    """解密图片内容，返回 (bytes, mime) 或 None。"""
    if not data:
        return None
    mime = sniff_image(data)
    if mime:
        return data, mime
    if data[:6] == V1_MAGIC:
        if not aes:
            return None
        return _decrypt_vx(data, aes, (V1_AES_KEY,), xor_keys)
    if data[:6] == V2_MAGIC:
        if not aes:
            return None
        return _decrypt_vx(data, aes, tuple(v2_keys) + (V1_AES_KEY,), xor_keys)
    return _decrypt_legacy_xor(data)


def _parse_key_value(value):
    if not isinstance(value, str):
        return None
    s = value.strip()
    if len(s) == 16:
        try:
            b = s.encode("ascii")
            return b
        except UnicodeEncodeError:
            return None
    if len(s) == 32 and _HEX32_RE.match(s):
        return bytes.fromhex(s)
    return None


def discover_v2_keys(account_dir, my_username="", key_file=""):
    """从密钥文件或账号目录的 statistic 文件名推导 V2 AES 密钥和 XOR 候选键。"""
    v2_keys = []
    xor_keys = []
    seen_k = set()
    seen_x = set()

    def add_key(k):
        if k and len(k) == 16 and k not in seen_k:
            seen_k.add(k)
            v2_keys.append(k)

    def add_xor(x):
        x = int(x) & 0xFF
        if x not in seen_x:
            seen_x.add(x)
            xor_keys.append(x)

    if key_file and os.path.isfile(key_file):
        try:
            with open(key_file, "rb") as f:
                raw = f.read(8192)
            text = raw.decode("utf-8", "replace").strip()
            if text.startswith("{"):
                obj = json.loads(text)
                if isinstance(obj, dict):
                    for field in ("img_key", "image_key", "aes_key"):
                        add_key(_parse_key_value(obj.get(field)))
                    if "xor_key" in obj:
                        try:
                            add_xor(int(obj["xor_key"], 0) if isinstance(obj["xor_key"], str) else int(obj["xor_key"]))
                        except (TypeError, ValueError):
                            pass
        except (OSError, ValueError):
            pass

    if not account_dir or not os.path.isdir(account_dir):
        return tuple(v2_keys), tuple(xor_keys)

    account_name = os.path.basename(os.path.abspath(account_dir))
    names = []
    for n in (my_username, account_name, account_name.rsplit("_", 1)[0]):
        n = (n or "").strip()
        if n and n not in names:
            names.append(n)

    uins = set()
    checked = 0
    for rel in ("app_data/net", "ilink/kvcomm", "kvcomm"):
        base = os.path.join(account_dir, rel)
        if not os.path.isdir(base):
            continue
        for root, dirs, files in os.walk(base):
            depth = os.path.relpath(root, base).count(os.sep) if root != base else 0
            if depth >= 3:
                dirs[:] = []
            for fname in files:
                checked += 1
                if checked > 2000:
                    break
                m = _STATISTIC_RE.match(fname)
                if m:
                    uins.add(m.group(1))
            if checked > 2000:
                break
        if checked > 2000:
            break

    for uin in sorted(uins):
        try:
            add_xor(int(uin))
        except ValueError:
            pass
        for name in names:
            digest = hashlib.md5((uin + name).encode("utf-8")).hexdigest()[:16]
            add_key(digest.encode("ascii"))

    return tuple(v2_keys), tuple(xor_keys)


def _read_varint(buf, pos, end):
    val = 0
    shift = 0
    while pos < end and shift < 70:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    return None, end


def _walk_protobuf(buf, out, depth=0):
    if depth > 3 or not buf:
        return
    pos = 0
    end = len(buf)
    while pos < end:
        tag, pos = _read_varint(buf, pos, end)
        if tag is None:
            return
        wire = tag & 7
        if wire == 0:  # varint
            val, pos = _read_varint(buf, pos, end)
            if val is None:
                return
        elif wire == 1:  # 64-bit
            if pos + 8 > end:
                return
            pos += 8
        elif wire == 2:  # length-delimited
            length, pos = _read_varint(buf, pos, end)
            if length is None or length < 0 or pos + length > end:
                return
            chunk = buf[pos:pos + length]
            pos += length
            try:
                text = chunk.decode("ascii")
            except UnicodeDecodeError:
                text = None
            if text:
                if _HEX32_RE.match(text):
                    out.append(text.lower())
                    continue
                if _IMG_FILE_RE.match(text):
                    out.append(text)
                    continue
            if depth < 3 and length > 2:
                _walk_protobuf(chunk, out, depth + 1)
        elif wire == 5:  # 32-bit
            if pos + 4 > end:
                return
            pos += 4
        else:
            return


def extract_image_refs(xml, packed_info_data=None):
    """从消息 XML 和 packed_info_data protobuf 中提取图片 MD5 / 文件名候选。"""
    refs = []
    seen = set()

    def add(v):
        if not v:
            return
        s = str(v).strip()
        if not s:
            return
        if _HEX32_RE.match(s):
            s = s.lower()
        if s not in seen:
            seen.add(s)
            refs.append(s)

    if xml:
        for attr in ("md5", "cdnthumbmd5"):
            m = re.search(r'<img\b[^>]*\b%s="([^"]+)"' % attr, xml)
            if m:
                add(html.unescape(m.group(1)))

    if packed_info_data:
        try:
            raw = bytes(packed_info_data)
        except Exception:
            raw = b""
        found = []
        _walk_protobuf(raw, found, 0)
        for item in found:
            add(item)

    return refs


def _month_candidates(create_time):
    try:
        dt = datetime.datetime.fromtimestamp(int(create_time))
    except (TypeError, ValueError, OSError, OverflowError):
        return []
    months = [(dt.year, dt.month)]
    if dt.month == 1:
        months.append((dt.year - 1, 12))
    else:
        months.append((dt.year, dt.month - 1))
    if dt.month == 12:
        months.append((dt.year + 1, 1))
    else:
        months.append((dt.year, dt.month + 1))
    return ["%04d-%02d" % (y, m) for y, m in months]


def _file_variants(name, suffixes):
    out = []
    base, ext = os.path.splitext(name)
    if ext.lower() == ".dat":
        stem = base
        for tail in ("_t", "_c", "_h"):
            if stem.endswith(tail) and len(stem) > len(tail):
                stem = stem[:-len(tail)]
                break
        for suf in suffixes:
            cand = stem + suf
            if cand not in out:
                out.append(cand)
        if name not in out:
            out.append(name)
    else:
        out.append(name)
    return out


def _safe_file(base_real, *parts):
    if any(not p or "\x00" in p for p in parts):
        return None
    cand = os.path.realpath(os.path.join(base_real, *parts))
    if not cand.startswith(base_real + os.sep):
        return None
    return cand if os.path.isfile(cand) else None


def find_image_file(media_dir, chat_username, create_time, refs, thumb=False, hardlink_rows=()):
    """在本地附件目录里查找图片文件，严格限制在 media_dir 内。"""
    if not media_dir or not os.path.isdir(media_dir):
        return None
    base_real = os.path.realpath(media_dir)
    suffixes = _THUMB_SUFFIXES if thumb else _FULL_SUFFIXES

    # 策略 1：按 msg/attach/<md5(chat_username)>/<YYYY-MM>/Img/<ref><suffix> 查找
    if chat_username and refs:
        chat_hash = hashlib.md5(chat_username.encode("utf-8")).hexdigest()
        months = _month_candidates(create_time)
        for month in months:
            for ref in refs:
                if os.sep in ref or "/" in ref or "\\" in ref or ref in (".", ".."):
                    continue
                if "." in ref:
                    hit = _safe_file(base_real, "msg", "attach", chat_hash, month, "Img", ref)
                    if hit:
                        return hit
                for suf in suffixes:
                    hit = _safe_file(base_real, "msg", "attach", chat_hash, month, "Img", ref + suf)
                    if hit:
                        return hit

    # 策略 2：通过 hardlink.db 的 (dir1, dir2, file_name) 查找
    for d1, d2, fname in hardlink_rows or ():
        if not fname:
            continue
        variants = _file_variants(fname, suffixes)
        for v in variants:
            hit = _safe_file(base_real, "msg", "attach", d1, d2, "Img", v)
            if hit:
                return hit
        for v in variants:
            hit = _safe_file(base_real, "msg", "attach", d1, d2, v)
            if hit:
                return hit

    return None
