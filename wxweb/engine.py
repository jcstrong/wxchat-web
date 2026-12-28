# -*- coding: utf-8 -*-
"""引擎：决定查询层看到的库文件从哪来。

RealEngine：用密钥按需解密真实微信库。解密副本放在私有缓存目录里（仅本人可读），
            闲置一段时间后自动清除；微信数据目录本身始终只读。
DemoEngine：一套虚构数据，结构与真实库一致，用于演示和开发。
"""
import glob
import os
import re
import sqlite3
import threading
import time

from . import demo, wcdb
from .decoder import ContentDecoder
from .errors import EngineError
from .util import ensure_dir_private, parse_listen_host, short_path, sqlite_ro_uri, wipe_dir

TABLE_RE = re.compile(r"^Msg_[0-9a-f]{32}$")
_SHARD_RE = re.compile(r"message_(\d+)\.db$")

# 常见的密钥文件位置：先是本工具自己的默认位置，最后是 wcdb-key-tool 的默认输出
KEY_CANDIDATES = (
    "~/.wxchat-web/wechat-passphrase.json",
    "~/.wxchat-web/key.txt",
    "~/.config/wxchat-web/key.txt",
    "~/.wcdb-key-tool/wechat-passphrase.json",
)
# 微信 4.x for Mac 默认数据位置的通配形式
DATA_GLOBS = (
    "~/Library/Containers/com.tencent.xinWeChat*/Data/Documents/xwechat_files/*",
)


def _shard_num(rel):
    m = _SHARD_RE.search(rel)
    return int(m.group(1)) if m else 0


def resolve_data_dir(path):
    """接受 xwechat_files/<账号>、<账号>/db_storage 或 xwechat_files（只含一个账号时）。返回 (db_storage 路径, 错误信息)。"""
    if not path:
        return None, "还没有填写数据目录"
    path = os.path.abspath(os.path.expanduser(path.strip().rstrip("/")))
    if not os.path.isdir(path):
        return None, "目录不存在：%s" % short_path(path)
    if os.path.isdir(os.path.join(path, "db_storage")):
        return os.path.join(path, "db_storage"), None
    if os.path.basename(path) == "db_storage":
        return path, None
    subs = sorted(d for d in os.listdir(path) if os.path.isdir(os.path.join(path, d, "db_storage")))
    if len(subs) == 1:
        return os.path.join(path, subs[0], "db_storage"), None
    if len(subs) > 1:
        return None, "这个目录下有多个账号（%s），请选到具体的账号目录" % "、".join(subs[:6])
    return None, "这个目录下没有找到 db_storage。微信 4.x 的数据目录（形如 xwechat_files/<账号>/）里应该有这个文件夹"


def detect_data_dirs():
    """在本机常见位置找微信 4.x 的数据目录。"""
    out = []
    for pattern in DATA_GLOBS:
        for d in sorted(glob.glob(os.path.expanduser(pattern))):
            if os.path.isdir(os.path.join(d, "db_storage")):
                out.append(os.path.abspath(d))
    return out


def detect_key_files():
    out = []
    for cand in KEY_CANDIDATES:
        p = os.path.expanduser(cand)
        if os.path.isfile(p) and p not in out:
            out.append(p)
    return out


def detect_tailscale():
    """返回 (tailscale IPv4, MagicDNS 主机名)；没装或没联网返回 (None, None)。"""
    import json
    import subprocess

    cli = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    ip = host = None
    try:
        r = subprocess.run([cli, "ip", "-4"], capture_output=True, text=True, timeout=4)
        line = (r.stdout or "").strip().splitlines()
        if r.returncode == 0 and line:
            # 只认 IPv4 字面量：命令输出异常时，不给页面一个能拼进跳转地址的字符串（L-14）
            ip = parse_listen_host(line[0])
        r = subprocess.run([cli, "status", "--json"], capture_output=True, text=True, timeout=6)
        if r.returncode == 0:
            st = json.loads(r.stdout or "{}")
            if isinstance(st, dict):
                me, magic = st.get("Self"), st.get("MagicDNSSuffix")
                dns = me.get("DNSName") if isinstance(me, dict) else ""
                # 命令输出的域名可能带结尾的点：去掉，拼出来的主机名不带点
                magic = magic.rstrip(".") if isinstance(magic, str) else ""
                name = dns.rstrip(".") if isinstance(dns, str) else ""
                if name and magic:
                    host = name if name.endswith(magic) else name.split(".")[0] + "." + magic
    except (OSError, ValueError, AttributeError, TypeError, subprocess.SubprocessError):
        pass
    return ip, host


class BaseEngine:
    my_username = ""

    def get_db(self, rel):
        raise EngineError("not_configured", "还没有配置数据目录和密钥")

    def generation(self, rel):
        return 0

    def message_shards(self):
        return []

    def tables(self, rel):
        return set()

    def decoder(self, rel):
        return ContentDecoder()

    def invalidate(self, rel):
        pass

    def status(self):
        return {}

    def warm(self):
        pass

    def wipe_cache(self):
        pass

    def shutdown(self):
        """进程退出前调用：之后不再解密新的库，并把解密副本清掉。"""
        pass

    def cached_count(self):
        return 0

    def media_dir(self):
        return None

    def aes_cipher(self):
        return None

    def key_path(self):
        return ""


class DemoEngine(BaseEngine):
    def __init__(self, home):
        self.dir = ensure_dir_private(os.path.join(home, "demo"))
        info = demo.build(self.dir)
        self._shards = info["shards"]
        self._tables = info["tables"]
        self.my_username = demo.ME
        self._dec = ContentDecoder()

    def get_db(self, rel):
        path = os.path.join(self.dir, rel)
        if not os.path.isfile(path):
            raise EngineError("missing_db", "演示数据里没有这个库：%s" % rel)
        return path

    def message_shards(self):
        return list(self._shards)

    def tables(self, rel):
        return set(self._tables.get(rel, ()))

    def decoder(self, rel):
        return self._dec

    def status(self):
        return {"engine": "demo", "configured": True, "index": {"ready": True, "building": False, "done": 2, "total": 2}}

    def media_dir(self):
        return self.dir

    def aes_cipher(self):
        if not hasattr(self, "_aes") or self._aes is None:
            from .crypto import make_aes
            self._aes = make_aes()
        return self._aes


class RealEngine(BaseEngine):
    # 解密副本的复用时间（秒）：(源文件正在变化时的最短复用, 源文件没变时的复用)
    SMALL_TTL = (15, 600)
    BIG_TTL = (300, 3600)

    def __init__(self, cfg, aes, home):
        self.cfg = cfg
        self.aes = aes
        self.home = home
        self.cache_dir = ensure_dir_private(os.path.join(home, "cache"))
        self.db_dir = None
        self.key_file = None
        self.passphrase = None
        self._sig = None
        self._lock = threading.RLock()
        self._meta = {}  # rel -> {sig, at, path, gen}
        self._gen = 0
        self._index = {}  # rel -> {消息表名}
        self._shards = []  # 新 → 旧
        self._files = None
        self._ready = threading.Event()
        self._building = False
        self._progress = {"done": 0, "total": 0}
        self._errors = []
        self._decoders = {}
        self._stopping = False  # 进程要退出了：get_db 不再解密
        self.last_access = time.time()

    # ------------------------------------------------------------ 配置
    def configure(self):
        """读取设置里的路径和密钥；和之前不同就清空缓存。失败抛 EngineError。"""
        data_dir = (self.cfg.get("data_dir") or "").strip()
        key_file = (self.cfg.get("key_file") or "").strip()
        db_dir, err = resolve_data_dir(data_dir)
        if err:
            raise EngineError("data_dir", err)
        key_path = os.path.abspath(os.path.expanduser(key_file))
        if not os.path.isfile(key_path):
            raise EngineError("key_file", "找不到密钥文件：%s" % short_path(key_path))
        try:
            passphrase = wcdb.load_passphrase(key_path)
        except wcdb.KeyFileError as e:
            raise EngineError("key_file", str(e))
        account = os.path.basename(os.path.dirname(db_dir))
        my = (self.cfg.get("my_username") or account.rsplit("_", 1)[0]).strip()
        sig = (db_dir, key_path, passphrase)
        with self._lock:
            if self._sig != sig:
                self._reset_locked()
                self._sig = sig
            self.db_dir, self.key_file, self.passphrase, self.my_username = db_dir, key_path, passphrase, my

    def _reset_locked(self):
        wipe_dir(self.cache_dir)
        self._meta.clear()
        self._index = {}
        self._shards = []
        self._files = None
        self._decoders.clear()
        self._errors = []
        self._gen += 1
        self._ready.clear()

    def wipe_cache(self):
        """删除全部解密副本（闲置时调用）。"""
        with self._lock:
            self._reset_locked()

    def shutdown(self):
        """进程要退出了（M-3）：os._exit 不执行 finally，所以先在这里清掉解密副本；
        之后 get_db 拒绝再解密，免得后台建索引的线程又把明文写回来。"""
        self._stopping = True
        self.wipe_cache()

    def cached_count(self):
        with self._lock:
            return len(self._meta)

    def media_dir(self):
        return os.path.dirname(self.db_dir) if self.db_dir else None

    def aes_cipher(self):
        return self.aes

    def key_path(self):
        return self.key_file or ""

    # ------------------------------------------------------------ 解密
    def get_db(self, rel):
        if not self.db_dir:
            raise EngineError("not_configured", "还没有配置数据目录和密钥")
        if self._stopping:
            raise EngineError("busy", "服务正在重新启动，请稍后刷新")
        self.last_access = time.time()
        src = os.path.join(self.db_dir, rel)
        big = rel.startswith("message/message_")
        min_changed, min_same = self.BIG_TTL if big else self.SMALL_TTL
        with self._lock:
            try:
                st = os.stat(src)
                sig = (st.st_size, int(st.st_mtime))
            except OSError:
                raise EngineError("missing_db", "找不到数据库文件：%s" % rel)
            m = self._meta.get(rel)
            if m and time.time() - m["at"] < (min_same if m["sig"] == sig else min_changed) and os.path.isfile(m["path"]):
                return m["path"]
            dst = os.path.join(self.cache_dir, rel)
            try:
                wcdb.decrypt_db(src, dst, self.passphrase, self.aes)
            except wcdb.BadKeyError:
                raise EngineError("bad_key", "密钥与数据库不匹配。请确认密钥文件属于这个微信账号、且是这次安装生成的")
            except OSError as e:
                # 不把缓存目录的绝对路径回给页面（L-7），只说系统层面的原因
                raise EngineError("io", "读取数据库失败：%s" % (e.strerror or e.__class__.__name__))
            self._gen += 1
            self._meta[rel] = {"sig": sig, "at": time.time(), "path": dst, "gen": self._gen}
            return dst

    def generation(self, rel):
        with self._lock:
            m = self._meta.get(rel)
            return m["gen"] if m else 0

    def invalidate(self, rel):
        with self._lock:
            self._meta.pop(rel, None)

    # ------------------------------------------------------------ 消息索引
    def _list_shard_files(self):
        """消息分片：message/message_<编号>.db。同目录下的 message_fts.db（全文索引）、message_resource.db 不是消息库，不算。"""
        files = [f for f in glob.glob(os.path.join(self.db_dir or "", "message", "message_*.db")) if _SHARD_RE.search(os.path.basename(f))]
        return sorted((os.path.relpath(f, self.db_dir) for f in files), key=_shard_num)

    def message_shards(self):
        if not self.db_dir:
            raise EngineError("not_configured", "还没有配置数据目录和密钥")
        self.ensure_index()
        with self._lock:
            shards = list(self._shards)
        if not shards:
            raise EngineError("no_shard", "数据目录里没有找到消息数据库（message/message_*.db），请确认数据目录选对了")
        return shards

    def ensure_index(self, wait=True):
        """保证“分片里有哪些消息表”的索引是最新的。wait=True 时等它建好。"""
        files = self._list_shard_files()
        done = None
        with self._lock:
            if self._ready.is_set() and self._files == files:
                return True
            if not self._building:
                self._building = True
                done = threading.Event()
                threading.Thread(target=self._build_index, args=(files, done), daemon=True).start()
        if not wait:
            return False
        if done is None:
            # 别的线程正在建：每秒看一次结果。建完了但没成功就立刻报错，不再空等到超时（L-18）
            for _ in range(240):
                with self._lock:
                    if not self._building:
                        if self._ready.is_set():
                            return True
                        break
                time.sleep(1)
        elif done.wait(240):
            with self._lock:
                return self._ready.is_set()
        raise EngineError("index_failed", "消息索引还没准备好：%s" % (self._errors[0] if self._errors else "请稍后重试"))

    def warm(self):
        try:
            self.ensure_index(wait=False)
        except EngineError:
            pass

    def _build_index(self, files, done):
        index, order, errors = {}, [], []
        self._progress = {"done": 0, "total": len(files)}
        try:
            for rel in files:
                try:
                    path = self.get_db(rel)
                    conn = sqlite3.connect(sqlite_ro_uri(path), uri=True, timeout=10)
                    try:
                        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                        row = conn.execute("SELECT max(timestamp) FROM TimeStamp").fetchone()
                    finally:
                        conn.close()
                    index[rel] = {n for n in names if TABLE_RE.match(n)}
                    order.append((int(row[0] or 0), _shard_num(rel), rel))
                except Exception as e:  # 单个分片出错（包括没预料到的异常）只记下来，不让整个索引线程死掉
                    errors.append("%s：%s" % (rel, getattr(e, "message", None) or "%s: %s" % (type(e).__name__, short_path(str(e))[:200])))
                self._progress["done"] += 1
            # 新的分片排在前面：先按分片记录的时间戳，再按编号（编号小的更新）
            order.sort(key=lambda x: (-x[0], x[1]))
            with self._lock:
                self._index = index
                self._files = files
                self._errors = errors
                self._shards = [o[2] for o in order]
                if self._shards:
                    self._ready.set()
        finally:
            # 不论成败都要放下“正在建”的标记并唤醒等着的线程；否则之后每次查询都会先等 240 秒再报 index_failed（L-12）
            self._building = False
            done.set()

    def tables(self, rel):
        with self._lock:
            return set(self._index.get(rel, ()))

    # ------------------------------------------------------------ 内容解码
    def decoder(self, rel):
        gen = self.generation(rel)
        with self._lock:
            hit = self._decoders.get(rel)
            if hit and hit[0] == gen:
                return hit[1]
        dec = ContentDecoder(self._load_dicts(rel))
        with self._lock:
            self._decoders[rel] = (gen, dec)
        return dec

    def _load_dicts(self, rel):
        """消息库里非文字内容用 zstd 字典压缩，字典就存在这个库自己的压缩记录表里。"""
        if not rel.startswith("message/"):
            return {}
        dicts = {}
        try:
            path = self.get_db(rel)
            conn = sqlite3.connect(sqlite_ro_uri(path), uri=True, timeout=10)
            try:
                for row in conn.execute("SELECT rowid, * FROM wcdb_builtin_compression_record"):
                    for value in row[1:]:
                        if isinstance(value, bytes) and len(value) > 64:
                            dicts[int(row[0])] = value
                            break
            finally:
                conn.close()
        except (EngineError, sqlite3.Error, OSError):
            return {}
        return dicts

    # ------------------------------------------------------------ 状态
    def status(self):
        # 这里不拿引擎锁（L-12）：解密大库时锁会被占很久，状态查询被卡住页面就像死了一样。
        # 读的字段要么是整体替换的，要么先一次性拷贝一份（list(...)）再慢慢读，不会和写的一方交错。
        for _ in range(5):
            try:
                cache = [m["path"] for m in list(self._meta.values())]
                break
            except RuntimeError:  # 正好有别的线程在增删副本：重来一次
                time.sleep(0.01)
        else:
            cache = []
        out = {
            "engine": "real", "configured": bool(self.db_dir),
            "data_dir": os.path.dirname(self.db_dir) if self.db_dir else "",
            "key_file": self.key_file or "", "my_username": self.my_username,
            "index": dict(self._progress, ready=self._ready.is_set(), building=self._building),
            "shards": len(self._shards) if self._ready.is_set() else None,
            "errors": list(self._errors), "cache_files": len(cache),
        }
        size = 0
        for p in cache:
            try:
                size += os.path.getsize(p)
            except OSError:
                pass
        out["cache_bytes"] = size
        if self.db_dir:
            try:
                out["db_files"] = sum(1 for _ in glob.glob(os.path.join(self.db_dir, "**", "*.db"), recursive=True))
            except OSError:
                out["db_files"] = None
        return out
