# -*- coding: utf-8 -*-
"""WCDB / SQLCipher 4 数据库解密。

微信 4.x 的库：页大小 4096，每页尾部保留 80 字节（16 字节 IV + 64 字节 HMAC），
每页用 AES-256-CBC 加密；每个库的密钥 =
    PBKDF2-HMAC-SHA512(passphrase, 库文件头 16 字节盐值, 256000 轮)
本模块只做“拿着 passphrase 把库解开”，不涉及密钥提取。
"""
import hashlib
import hmac
import json
import os
import re
import struct

from .util import short_path

PAGE = 4096
RESERVE = 80  # IV(16) + HMAC(64)
SALT = 16
KDF_ITER = 256000
SQLITE_HEADER = b"SQLite format 3\x00"
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")


class KeyFileError(Exception):
    """密钥文件读不出可用的 passphrase。"""


class BadKeyError(Exception):
    """passphrase 与数据库不匹配，或文件不是有效的加密库。"""


def load_passphrase(key_file):
    """读取 passphrase（32 字节）。支持：
    - wechat-passphrase.json：{"passphrase": "<64 位十六进制>"}
    - 只含 64 位十六进制的文本文件
    - 恰好 32 字节的原始文件
    """
    if not key_file or not os.path.isfile(key_file):
        raise KeyFileError("找不到密钥文件: %s" % short_path(key_file))
    with open(key_file, "rb") as f:
        raw = f.read(8192)
    text = raw.decode("utf-8", "replace").strip()
    if text.startswith("{"):
        try:
            obj = json.loads(text)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            for field in ("passphrase", "key", "passphrase_hex"):
                value = obj.get(field)
                if isinstance(value, str) and _HEX64.match(value):
                    return bytes.fromhex(value)
        raise KeyFileError("密钥 JSON 里没有 passphrase 字段")
    if _HEX64.match(text):
        return bytes.fromhex(text)
    if len(raw) == 32:
        return raw
    raise KeyFileError("密钥文件格式无法识别：需要 wechat-passphrase.json 或 64 位十六进制文本")


def derive_key(passphrase, salt):
    return hashlib.pbkdf2_hmac("sha512", passphrase, salt, KDF_ITER, dklen=32)


def _mac_key(enc_key, salt):
    mac_salt = bytes(b ^ 0x3A for b in salt)
    return hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, dklen=32)


def page_hmac_ok(mac_key, page, pgno):
    """按 SQLCipher 4 规则校验一页的 HMAC。"""
    data = page[SALT: PAGE - 64] if pgno == 1 else page[: PAGE - 64]
    hm = hmac.new(mac_key, data, hashlib.sha512)
    hm.update(struct.pack("<I", pgno))
    return hmac.compare_digest(hm.digest(), page[PAGE - 64: PAGE])


def _write(out, chunk):
    out.write(chunk)


def _open_part(tmp):
    """写解密结果的临时文件。里面是明文，所以一创建出来就只有本人可读，不等写完再 chmod（M-3）。"""
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    return os.fdopen(fd, "wb")


def decrypt_db(src, dst, passphrase, aes, progress=None):
    """把加密库 src 解密成普通 SQLite 文件 dst。

    逐页流式处理，写完临时文件后再改名，所以 dst 要么是旧内容、要么是完整的新内容。
    第一页 HMAC 校验不过会抛 BadKeyError；后面个别页校验失败只计数不中断
    （微信正在写库时读到半页属于正常情况）。
    中途出错时会删掉临时文件——它里面已经是明文。
    """
    # 源文件要一直开着：除了第一页，后面每一页都从这里读
    with open(src, "rb") as f:
        first = f.read(PAGE)
        if len(first) < PAGE:
            raise BadKeyError("文件太小，不是有效的数据库")
        salt = first[:SALT]
        tmp = dst + ".part"
        os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", mode=0o700, exist_ok=True)
        try:
            if salt == SQLITE_HEADER:
                # 本来就是明文库，原样拷贝
                with _open_part(tmp) as out:
                    _write(out, first)
                    while True:
                        chunk = f.read(1 << 20)
                        if not chunk:
                            break
                        _write(out, chunk)
                    out.flush()
                    os.fsync(out.fileno())
                _finish(tmp, dst)
                return {"pages": 1, "hmac_failures": 0, "plain": True}

            enc_key = derive_key(passphrase, salt)
            mac_key = _mac_key(enc_key, salt)
            if not page_hmac_ok(mac_key, first, 1):
                raise BadKeyError("密钥与数据库不匹配")

            failures = 0
            pages = 0
            total = os.path.getsize(src)
            with _open_part(tmp) as out:
                pos = 0
                page = first
                while page:
                    pos += PAGE
                    pages += 1
                    if len(page) < PAGE:
                        page = page + b"\x00" * (PAGE - len(page))
                    if pages > 1 and not page_hmac_ok(mac_key, page, pages):
                        failures += 1
                    body = page[SALT: PAGE - RESERVE] if pages == 1 else page[: PAGE - RESERVE]
                    iv = page[PAGE - RESERVE: PAGE - RESERVE + 16]
                    plain = aes.decrypt(enc_key, iv, body)
                    if pages == 1:
                        plain = SQLITE_HEADER + plain
                    out.write(plain)
                    out.write(b"\x00" * RESERVE)
                    if progress and pages % 20000 == 0:
                        progress(pos, total)
                    page = f.read(PAGE)
                out.flush()
                os.fsync(out.fileno())
            _finish(tmp, dst)
            return {"pages": pages, "hmac_failures": failures, "plain": False}
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def _finish(tmp, dst):
    os.chmod(tmp, 0o600)
    os.replace(tmp, dst)
