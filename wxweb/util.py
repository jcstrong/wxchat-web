# -*- coding: utf-8 -*-
"""通用小工具：时间、哈希、原子写入。"""
import base64
import datetime
import hashlib
import ipaddress
import json
import os
import secrets
import tempfile
import time
import urllib.parse

VERSION = "0.1.0"


def now_ts():
    return int(time.time())


def ts_to_str(ts, fmt="%Y-%m-%d %H:%M:%S"):
    """Unix 秒 → 本地时间字符串。"""
    try:
        return datetime.datetime.fromtimestamp(int(ts)).strftime(fmt)
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def table_name(username):
    """微信 4.x 里每个会话的消息表名：Msg_ + md5(username)。"""
    return "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()


def rand_token(nbytes=32):
    return secrets.token_hex(nbytes)


def atomic_write(path, data, mode=0o600):
    """先写临时文件再改名，避免读到写了一半的文件。"""
    path = os.path.abspath(path)
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path, obj, mode=0o600):
    atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"), mode)


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def human_size(n):
    try:
        n = float(n)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return ""


def ensure_dir_private(path):
    """创建仅本人可读写的目录。"""
    os.makedirs(path, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def short_path(text):
    """给接口返回的错误信息用：把本机主目录缩写成 ~，不暴露用户名（L-7）。"""
    home = os.path.expanduser("~")
    text = str(text)
    return text.replace(home + os.sep, "~" + os.sep) if home and home != os.sep else text


def sqlite_ro_uri(path):
    """sqlite3.connect(uri=True) 用的只读 URI。路径按 URL 规则转义，
    运行目录里有空格、中文或 ? # % 时也不会打开错的文件（L-12）。"""
    return "file:" + urllib.parse.quote(os.path.abspath(path)) + "?mode=ro&immutable=1"


def parse_listen_host(value):
    """监听地址只接受 IPv4 字面量（127.0.0.1、0.0.0.0、Tailscale 的地址等）。
    返回规范写法；不是 IPv4 地址就返回 None。服务只按 IPv4 监听，别把主机名或任意字符串拿去绑定、拿去拼跳转地址（L-14）。"""
    try:
        return str(ipaddress.IPv4Address(str(value or "").strip()))
    except ValueError:
        return None


def wipe_dir(path):
    """清空目录内容（保留目录本身）。"""
    if not os.path.isdir(path):
        return
    for name in os.listdir(path):
        p = os.path.join(path, name)
        try:
            if os.path.isdir(p) and not os.path.islink(p):
                import shutil

                shutil.rmtree(p, ignore_errors=True)
            else:
                os.unlink(p)
        except OSError:
            pass


def b64e(b):
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


def b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
