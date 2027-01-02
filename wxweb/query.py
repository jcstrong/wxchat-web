# -*- coding: utf-8 -*-
"""查询层：在“已经解密好的库目录”上检索。真实引擎和演示引擎共用这一层。

依赖 engine 提供这些方法：
    get_db(rel) -> 解密后的库文件路径
    generation(rel) -> 整数，文件被替换时会变（用于让连接和缓存失效）
    message_shards() -> 消息分片的相对路径列表，新 → 旧
    tables(rel) -> 该分片里的全部消息表名
    decoder(rel) -> ContentDecoder
    invalidate(rel) -> 丢弃该库的解密副本
以及属性 my_username（自己的微信内部 id）。
"""
import os
import re
import sqlite3
import threading
import time
import urllib.parse

from . import media
from .decoder import TYPE_VALUES, decode_content, split_type
from .errors import EngineError
from .util import sqlite_ro_uri, table_name, ts_to_str

TABLE_RE = re.compile(r"^Msg_[0-9a-f]{32}$")
_COLS = "local_id, local_type, real_sender_id, create_time, message_content, WCDB_CT_message_content"
_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_MAX_IMAGE_BYTES = 50 * 1024 * 1024
_MAX_LIMIT = 200
_MAX_INT = 2 ** 63 - 1  # SQLite 的整数是 64 位；超出范围的值绑定时会抛 OverflowError
_ME = {"username": "", "name": "我", "remark": "", "nickname": "我", "alias": "", "is_me": True, "is_group": False, "kind": "me"}
_BUILTIN_NAMES = {
    "filehelper": "文件传输助手",
    "weixin": "微信团队",
    "notifymessage": "服务通知",
    "fmessage": "朋友推荐消息",
    "medianote": "语音记事本",
    "qmessage": "QQ 离线消息",
    "floatbottle": "漂流瓶",
}
_HIDDEN_SESSIONS = frozenset((
    "brandsessionholder",
    "brandservicesessionholder",
    "officialaccounts",
    "notification_messages",
    "opencustomerservicemsg",
))


def _is_holder_session(username):
    u = (username or "").strip().lower()
    return u in _HIDDEN_SESSIONS or u.endswith("sessionholder")


def _like(q):
    return "%" + str(q).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _summary(s):
    if not s:
        return ""
    s = str(s).strip()
    if s.startswith("<"):
        return "[消息]"
    return s if len(s) <= 80 else s[:80] + "…"


def _sq(v, code="bad_request", message="时间或位置编号超出范围"):
    """要绑定给 SQLite 的整数：超出 64 位范围的提前拒掉，变成 400 而不是 500（L-12）。"""
    v = int(v)
    if not -_MAX_INT - 1 <= v <= _MAX_INT:
        raise EngineError(code, message)
    return v


class Queries:
    def __init__(self, engine):
        self.engine = engine
        self._local = threading.local()  # 每个线程自己的名称编号缓存
        self._contacts = None
        self._contacts_gen = None
        self._md5_user = None
        self._stats = {}
        self._hardlink_meta = None
        self._video_hardlink_meta = None
        self._dir2id = None
        self._dir2id_gen = None
        self._v2_keys_cache = None
        # 一把锁管三件事：缓存的读写、执行查询、打开和关闭连接。
        # 执行查询和关连接必须互斥：在别的线程正在读的时候关掉它用的连接，整个进程会段错误。
        self._lock = threading.RLock()
        self._epoch = 0  # 解密副本被清掉或重新加载过就 +1；各线程据此丢掉自己的名称缓存
        self._conns = {}  # (库, 代次) → 连接。所有线程共用，数量不超过库文件的个数，不随网络连接数增长

    # ---------------------------------------------------------------- 连接
    def _conn(self, rel):
        """取某个库的连接。调用方必须已经持有 _lock：连接由所有线程共用，同一时刻只能有一个线程在用。"""
        path = self.engine.get_db(rel)
        gen = self.engine.generation(rel)
        for k in [k for k in self._conns if k[0] == rel and k[1] != gen]:
            self._close(self._conns.pop(k))  # 这个库重新解密过：指向旧副本的连接关掉
        c = self._conns.get((rel, gen))
        if c is None:
            # check_same_thread=False：同一个连接会在不同线程里被先后使用（始终在 _lock 里，不会同时在两个线程里）
            c = sqlite3.connect(sqlite_ro_uri(path), uri=True, timeout=10, check_same_thread=False)
            self._conns[(rel, gen)] = c
        return c

    @staticmethod
    def _close(conn):
        try:
            conn.close()
        except sqlite3.Error:
            pass

    def close_all(self):
        """解密副本被清掉时调用：立刻关掉所有连接。
        被删掉的明文文件通过还开着的连接仍然读得到，不能等下次碰巧用到时再关。
        在 _lock 里关：正在执行的那条查询先跑完（单条查询都很短），绝不在它读的时候关。"""
        with self._lock:
            opened = list(self._conns.values())
            self._conns.clear()
            self._epoch += 1
            for conn in opened:
                self._close(conn)
        self._local.n2i = {}
        self._local.epoch = self._epoch

    def open_count(self):
        """现在开着的数据库连接数（自检和测试用）。"""
        with self._lock:
            return len(self._conns)

    def _corrupt(self, rel):
        """某个库的解密副本读不了（拷贝时微信正在写库）：关掉它的连接、丢掉副本，下次重新解密。调用方持有 _lock。"""
        for k in [k for k in self._conns if k[0] == rel]:
            self._close(self._conns.pop(k))
        self.engine.invalidate(rel)
        raise EngineError("copy_corrupt", "读到的数据库副本不完整（微信可能正在写入），请稍后重试")

    def _run(self, rel, sql, args=()):
        # 查询和出错后的善后都在 _lock 里做：别的线程不会夹在中间拿到同一个坏连接，也不会有刚开好的新连接被误关
        with self._lock:
            try:
                if getattr(self._local, "epoch", None) != self._epoch:
                    # 解密副本已经被清除：本线程缓存的名称编号作废
                    self._local.n2i = {}
                    self._local.epoch = self._epoch
                return self._conn(rel).execute(sql, args).fetchall()
            except sqlite3.ProgrammingError:
                # 接口用错了（代码问题）：重新解密没用，副本也没坏，不丢副本
                raise EngineError("io", "读取数据库时出错，请稍后重试")
            except sqlite3.OperationalError as e:
                text = str(e).lower()
                if "unable to open" in text or "too many open files" in text or "database is locked" in text:
                    # 打不开副本是临时的环境问题（文件数用完、被别的进程占着）：副本本身没坏，不丢副本，
                    # 免得真实数据上每个失败的请求都触发一次重新解密
                    raise EngineError("io", "暂时打不开数据库副本，请稍后重试")
                self._corrupt(rel)
            except sqlite3.DatabaseError:
                self._corrupt(rel)

    # ---------------------------------------------------------------- 联系人与会话
    def contacts(self):
        gen = self.engine.generation("contact/contact.db")
        with self._lock:
            if self._contacts is None or self._contacts_gen != gen:
                rows = self._run(
                    "contact/contact.db",
                    "SELECT username, local_type, alias, nick_name, remark, delete_flag FROM contact",
                )
                out = {}
                for username, local_type, alias, nick, remark, deleted in rows:
                    if not username:
                        continue
                    out[username] = {
                        "username": username, "local_type": local_type or 0, "alias": alias or "",
                        "nickname": nick or "", "remark": remark or "", "deleted": bool(deleted),
                    }
                self._contacts = out
                self._contacts_gen = gen
            return self._contacts

    def info(self, username):
        """某个用户名的展示信息：名称优先取备注，其次昵称、微信号。"""
        username = username or ""
        if username == self.engine.my_username:
            me = dict(_ME)
            me["username"] = username
            return me
        c = self.contacts().get(username) or {}
        is_group = username.endswith("@chatroom")
        is_official = "@gh_" in username or username.startswith("gh_")
        return {
            "username": username,
            "name": c.get("remark") or c.get("nickname") or c.get("alias") or _BUILTIN_NAMES.get(username.lower()) or username,
            "remark": c.get("remark", ""), "nickname": c.get("nickname", ""), "alias": c.get("alias", ""),
            "is_me": False, "is_group": is_group,
            "kind": "group" if is_group else ("official" if is_official else ("friend" if c else "other")),
        }

    def sessions(self):
        return self._run(
            "session/session.db",
            "SELECT username, summary, last_timestamp, sort_timestamp, unread_count, is_hidden FROM SessionTable",
        )

    def conversations(self, q=None, limit=100, offset=0, kind=None):
        """会话列表（按最近消息时间倒序）。q 按备注/昵称/微信号过滤；kind 可选 chat/friend/group/official（chat 排除公众号）。"""
        ql = (q or "").strip().lower()
        kl = (kind or "").strip().lower()
        items = []
        for username, summary, last, sort_ts, unread, hidden in self.sessions():
            if not username or _is_holder_session(username):
                continue
            info = self.info(username)
            if kl == "chat" and info["kind"] == "official":
                continue
            if kl == "friend" and info["kind"] not in ("friend", "other", "me"):
                continue
            if kl == "group" and info["kind"] != "group":
                continue
            if kl == "official" and info["kind"] != "official":
                continue
            if ql:
                hay = " ".join((info["name"], info["nickname"], info["alias"], username)).lower()
                if ql not in hay:
                    continue
            ts = int(last or sort_ts or 0)
            items.append(dict(info, last_ts=ts, last_time=ts_to_str(ts), summary=_summary(summary), unread=unread or 0, hidden=bool(hidden)))
        items.sort(key=lambda x: -x["last_ts"])
        offset = max(0, int(offset or 0))
        limit = max(1, min(int(limit or 100), _MAX_LIMIT * 5))
        page = items[offset: offset + limit]
        return {"items": page, "total": len(items), "offset": offset, "has_more": offset + len(page) < len(items)}

    def contact_search(self, q, limit=20):
        """按备注 / 昵称 / 微信号找联系人，用于自然语言提问时消歧。"""
        ql = (q or "").strip().lower()
        if not ql:
            return []
        out = []
        for username, c in self.contacts().items():
            hay = " ".join((c["remark"], c["nickname"], c["alias"], username)).lower()
            if ql in hay:
                out.append(dict(self.info(username), local_type=c["local_type"]))
        out.sort(key=lambda i: (i["kind"] != "friend", len(i["name"]), i["name"]))
        return out[: max(1, min(int(limit or 20), 50))]

    def conversation_info(self, username):
        info = self.info(username)
        shards = self.shards_for(username)
        info["has_messages"] = bool(shards)
        info["stats"] = self.stats(username) if shards else {"count": 0, "first_ts": None, "last_ts": None, "first_time": "", "last_time": "", "years": {}}
        return info

    # ---------------------------------------------------------------- 消息
    def shards_for(self, username):
        """某个会话的消息分布在哪些分片里（新 → 旧）。"""
        t = table_name(username)
        return [rel for rel in self.engine.message_shards() if t in self.engine.tables(rel)]

    def _n2i(self, rel):
        gen = self.engine.generation(rel)
        cache = getattr(self._local, "n2i", None)
        if cache is None:
            cache = self._local.n2i = {}
        hit = cache.get((rel, gen))
        if hit is None:
            hit = {int(rid): name or "" for rid, name in self._run(rel, "SELECT rowid, user_name FROM Name2Id")}
            cache[(rel, gen)] = hit
        return hit

    def _table_map(self):
        """md5 表名 → username。"""
        with self._lock:
            if self._md5_user is not None:
                return self._md5_user
        out = {table_name(u): u for u in self.contacts()}
        for username in (r[0] for r in self.sessions()):
            if username:
                out[table_name(username)] = username
        for rel in self.engine.message_shards():
            for name in (r[0] for r in self._run(rel, "SELECT user_name FROM Name2Id")):
                if name:
                    out.setdefault(table_name(name), name)
        with self._lock:
            self._md5_user = out
        return out

    def invalidate_names(self):
        """联系人库重新解密后，调用方让名称类缓存失效；解密副本被清除后也调用它，各线程随之丢掉旧连接。"""
        self.close_all()
        with self._lock:
            self._md5_user = None
            self._stats = {}
            self._hardlink_meta = None
            self._video_hardlink_meta = None
            self._dir2id = None
            self._dir2id_gen = None
            self._v2_keys_cache = None

    @staticmethod
    def _filter(types, q, from_ts=None, until_ts=None):
        conds, args = [], []
        if types:
            names = types.split(",") if isinstance(types, str) else list(types)
            vals = []
            for name in names:
                vals += TYPE_VALUES.get((name or "").strip(), [])
            if vals:
                conds.append("local_type IN (%s)" % ",".join("?" * len(vals)))
                args += vals
        if q:
            conds.append("message_content LIKE ? ESCAPE '\\'")
            args.append(_like(q))
        if from_ts:
            conds.append("create_time >= ?")
            args.append(_sq(from_ts))
        if until_ts:
            conds.append("create_time < ?")
            args.append(_sq(until_ts))
        return (" AND ".join(conds) if conds else ""), args

    def _fetch(self, rel, table, desc, limit, lt=None, gt=None, where="", args=()):
        order = "DESC" if desc else "ASC"
        sql = 'SELECT %s FROM "%s"' % (_COLS, table)
        # 注意：参数顺序必须和下面占位符出现的顺序一致（边界 → 附加条件 → 条数）
        conds, a = [], []
        if lt is not None:
            conds.append("local_id < ?")
            a.append(int(lt))
        if gt is not None:
            conds.append("local_id > ?")
            a.append(int(gt))
        if where:
            conds.append(where)
            a.extend(args)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY local_id %s LIMIT ?" % order
        a.append(int(limit))
        return self._run(rel, sql, a)

    def _page(self, shards, table, start, step, bound, want, where, args):
        """从 shards[start] 开始沿列表方向一直取，直到够 want 条或没有分片。

        shards 是“新 → 旧”排列，所以 step=+1 是往更旧的分片走，step=-1 是往更新的分片走。
        bound 是起始分片里 local_id 的边界（开区间），到下一个分片时不再限制。
        """
        out = []
        i = start
        while len(out) < want and 0 <= i < len(shards):
            rel = shards[i]
            kw = {"gt": bound} if step < 0 else {"lt": bound}
            rows = self._fetch(rel, table, desc=(step > 0), limit=want - len(out), where=where, args=args, **kw)
            out += [(rel, r) for r in rows]
            bound = None
            i += step
        return out

    def _seek(self, shards, table, ts):
        """找到全局范围内第一条 create_time >= ts 的消息的位置（分片序号, local_id）。

        shards 是新 → 旧排列，所以要从最旧的分片开始找，才能保证是“最早的那一条”。
        """
        for si in range(len(shards) - 1, -1, -1):
            rel = shards[si]
            first = self._run(rel, 'SELECT local_id, create_time FROM "%s" ORDER BY local_id ASC LIMIT 1' % table)
            last = self._run(rel, 'SELECT local_id, create_time FROM "%s" ORDER BY local_id DESC LIMIT 1' % table)
            if not first or not last:
                continue
            if last[0][1] < ts:
                continue  # 这个分片全部早于目标时间
            if first[0][1] >= ts:
                return si, first[0][0]
            lo, hi = first[0][0], last[0][0]
            while lo < hi:
                mid = (lo + hi) // 2
                row = self._run(rel, 'SELECT create_time FROM "%s" WHERE local_id = ?' % table, (mid,))
                if row and row[0][0] < ts:
                    lo = mid + 1
                else:
                    hi = mid
            return si, lo
        return None

    def _to_message(self, rel, row, conv):
        local_id, local_type, sender_id, create_time, content, ct = row
        sender = self._n2i(rel).get(int(sender_id), "") if sender_id else ""
        who = self.info(sender) if sender else conv
        d = decode_content(self.engine.decoder(rel).text(content, ct), local_type)
        create_time = int(create_time or 0)
        msg = {
            "id": "%s:%d" % (rel, local_id), "ts": create_time,
            "time": ts_to_str(create_time), "date": ts_to_str(create_time, "%Y-%m-%d"),
            "sender": "我" if who["is_me"] else who["name"], "sender_username": sender, "me": bool(who["is_me"]),
        }
        msg.update(d)
        if msg.get("type") == "image" and conv.get("username"):
            u_q = urllib.parse.quote(conv["username"], safe="")
            id_q = urllib.parse.quote(msg["id"], safe="")
            msg["image"] = {
                "url": "/api/image?username=%s&id=%s" % (u_q, id_q),
                "thumb": "/api/image?username=%s&id=%s&thumb=1" % (u_q, id_q),
            }
        elif msg.get("type") == "video" and split_type(local_type)[0] == 43 and conv.get("username"):
            u_q = urllib.parse.quote(conv["username"], safe="")
            id_q = urllib.parse.quote(msg["id"], safe="")
            msg["video"] = {
                "url": "/api/video?username=%s&id=%s" % (u_q, id_q),
                "thumb": "/api/video?username=%s&id=%s&thumb=1" % (u_q, id_q),
            }
        return msg

    def messages(self, username, cursor=None, direction="latest", limit=50, types=None, q=None, around_ts=None, from_ts=None, until_ts=None):
        """取一页消息（按时间正序返回）。

        direction: latest（最新一页）/ older（比 cursor 更旧）/ newer（比 cursor 更新）
        cursor:     "分片序号:local_id"
        around_ts:  从该时间的第一条消息开始往后取（用于“跳到某天”）
        from_ts / until_ts: 只取这个时间范围 [from_ts, until_ts) 内的消息，翻页时同样生效
        """
        limit = max(1, min(int(limit or 50), _MAX_LIMIT))
        conv = self.info(username)
        empty = {"contact": conv, "messages": [], "older": {"cursor": None, "has_more": False}, "newer": {"cursor": None, "has_more": False}}
        shards = self.shards_for(username)
        if not shards:
            return empty
        if cursor:
            _parse_cursor(cursor, len(shards))  # 带了游标就先校验：格式不对直接拒绝，不往下走
        table = table_name(username)
        where, args = self._filter(types, q, from_ts, until_ts)
        want = limit + 1
        has_older = has_newer = False

        if around_ts is not None and not cursor:
            # 只在第一页时定位起点；翻页时以 cursor 为准
            pos = self._seek(shards, table, int(around_ts))
            if pos is not None:
                direction, cursor = "newer", "%d:%d" % (pos[0], pos[1] - 1)

        if direction in ("newer", "older") and cursor:
            si, lid = _parse_cursor(cursor, len(shards))
            if direction == "newer":
                got = self._page(shards, table, si, -1, lid, want, where, args)
                has_newer = len(got) > limit
                got = got[:limit]
            else:
                got = self._page(shards, table, si, 1, lid, want, where, args)  # 新 → 旧
                has_older = len(got) > limit
                got = got[:limit][::-1]
        else:
            got = self._page(shards, table, 0, 1, None, want, where, args)  # 新 → 旧
            has_older = len(got) > limit
            got = got[:limit][::-1]

        index_of = {rel: i for i, rel in enumerate(shards)}
        if got:
            # 没能从“多取一条”判断出来的一侧，单独探一条（有时间范围时那一侧可能是空的）
            if not has_older:
                has_older = bool(self._page(shards, table, index_of[got[0][0]], 1, got[0][1][0], 1, where, args))
            if not has_newer:
                has_newer = bool(self._page(shards, table, index_of[got[-1][0]], -1, got[-1][1][0], 1, where, args))
        msgs = [self._to_message(rel, row, conv) for rel, row in got]

        def at(i):
            if not got:
                return None
            rel, row = got[i]
            return "%d:%d" % (index_of[rel], row[0])

        return {
            "contact": conv, "messages": msgs,
            "older": {"cursor": at(0), "has_more": bool(got) and has_older},
            "newer": {"cursor": at(len(got) - 1), "has_more": bool(got) and has_newer},
        }

    def stats(self, username, ttl=60):
        """消息总数、起止时间、按年分布。结果缓存一分钟。"""
        key = (username, tuple(self.shards_for(username)), tuple(self.engine.generation(r) for r in self.shards_for(username)))
        with self._lock:
            hit = self._stats.get(username)
            if hit and hit[0] == key and time.time() - hit[1] < ttl:
                return dict(hit[2])
        total, first, last, years = 0, None, None, {}
        table = table_name(username)
        for rel in self.shards_for(username):
            n, mn, mx = self._run(rel, 'SELECT count(*), min(create_time), max(create_time) FROM "%s"' % table)[0]
            total += n or 0
            first = mn if first is None else min(first, mn or first)
            last = mx if last is None else max(last, mx or last)
            for year, cnt in self._run(rel, "SELECT strftime('%%Y', create_time, 'unixepoch', 'localtime'), count(*) FROM \"%s\" GROUP BY 1" % table):
                years[year] = years.get(year, 0) + cnt
        out = {
            "count": total, "first_ts": first, "last_ts": last,
            "first_time": ts_to_str(first) if first else "", "last_time": ts_to_str(last) if last else "",
            "years": dict(sorted(years.items())),
        }
        with self._lock:
            self._stats[username] = (key, time.time(), out)
        return dict(out)

    def search_messages(self, username, q, limit=50):
        """在一个会话里按关键词搜（只覆盖文字类消息），新 → 旧。"""
        conv = self.info(username)
        table = table_name(username)
        out = []
        for rel in self.shards_for(username):
            rows = self._fetch(rel, table, True, limit, where="message_content LIKE ? ESCAPE '\\'", args=(_like(q),))
            out += [self._to_message(rel, row, conv) for row in rows]
        out.sort(key=lambda m: -m["ts"])
        return out[: max(1, min(int(limit or 50), _MAX_LIMIT))]

    def search_all(self, q, limit=100):
        """跨所有会话按关键词搜，新 → 旧。数据量大时会花几秒。"""
        tmap = self._table_map()
        out = []
        for rel in self.engine.message_shards():
            for table in sorted(self.engine.tables(rel)):
                rows = self._fetch(rel, table, True, 40, where="message_content LIKE ? ESCAPE '\\'", args=(_like(q),))
                username = tmap.get(table)
                if not username:
                    continue
                conv = self.info(username)
                for row in rows:
                    m = self._to_message(rel, row, conv)
                    m["conversation"] = {"username": username, "name": conv["name"], "is_group": conv["is_group"]}
                    out.append(m)
        out.sort(key=lambda m: -m["ts"])
        return out[: max(1, min(int(limit or 100), _MAX_LIMIT))]

    def files(self, username=None, kinds="file", limit=100):
        """某个会话（或全部会话）里收发的文件等附件，新 → 旧。"""
        names = kinds.split(",") if isinstance(kinds, str) else list(kinds or ["file"])
        vals = []
        for name in names:
            vals += TYPE_VALUES.get((name or "").strip(), [])
        if not vals:
            return []
        where = "local_type IN (%s)" % ",".join("?" * len(vals))
        tmap = {table_name(username): username} if username else self._table_map()
        out = []
        for rel in self.engine.message_shards():
            for table in sorted(self.engine.tables(rel)):
                username = tmap.get(table)
                if not username:
                    continue
                conv = self.info(username)
                for row in self._fetch(rel, table, True, limit, where=where, args=vals):
                    m = self._to_message(rel, row, conv)
                    m["conversation"] = {"username": username, "name": conv["name"], "is_group": conv["is_group"]}
                    out.append(m)
        out.sort(key=lambda m: -m["ts"])
        return out[: max(1, min(int(limit or 100), _MAX_LIMIT))]

    def _v2_keys(self):
        media_dir = self.engine.media_dir()
        key_path = self.engine.key_path()
        try:
            key_mtime = int(os.path.getmtime(key_path)) if key_path else 0
        except OSError:
            key_mtime = 0
        sig = (media_dir, self.engine.my_username, key_path, key_mtime)
        with self._lock:
            if self._v2_keys_cache and self._v2_keys_cache[0] == sig:
                return self._v2_keys_cache[1]
        keys = media.discover_v2_keys(media_dir, self.engine.my_username, key_path)
        with self._lock:
            self._v2_keys_cache = (sig, keys)
        return keys

    def _hardlink_lookup(self, md5s):
        if not md5s:
            return []
        rel = "hardlink/hardlink.db"
        try:
            self.engine.get_db(rel)
            gen = self.engine.generation(rel)
        except EngineError:
            return []
        try:
            with self._lock:
                meta = self._hardlink_meta
                if meta is None or meta[0] != gen:
                    rows = self._run(rel, "SELECT name FROM sqlite_master WHERE type='table'")
                    names = {r[0] for r in rows}
                    tbl = "image_hardlink_info_v4" if "image_hardlink_info_v4" in names else ("image_hardlink_info_v3" if "image_hardlink_info_v3" in names else None)
                    info = None
                    if tbl:
                        cols = [r[1] for r in self._run(rel, 'PRAGMA table_info("%s")' % tbl)]
                        md5_col = "md5" if "md5" in cols else ("md5_hash" if "md5_hash" in cols else None)
                        if md5_col and "dir1" in cols and "dir2" in cols and "file_name" in cols:
                            dir_tbl = "dir2id" if "dir2id" in names else None
                            dir_col = None
                            if dir_tbl:
                                dcols = [r[1] for r in self._run(rel, 'PRAGMA table_info("%s")' % dir_tbl)]
                                dir_col = "username" if "username" in dcols else (dcols[1] if len(dcols) > 1 else (dcols[0] if dcols else None))
                            info = (tbl, md5_col, "dir1", "dir2", "file_name", dir_tbl, dir_col)
                    meta = (gen, info)
                    self._hardlink_meta = meta
                info = meta[1]
                if not info:
                    return []
                tbl, md5_col, dir1_col, dir2_col, fname_col, dir_tbl, dir_col = info
                if dir_tbl and dir_col and (self._dir2id is None or self._dir2id_gen != gen):
                    drows = self._run(rel, 'SELECT rowid, "%s" FROM "%s"' % (dir_col, dir_tbl))
                    self._dir2id = {int(rid): str(val or "") for rid, val in drows}
                    self._dir2id_gen = gen
                d2i = self._dir2id or {}
                norm = sorted({m.lower() for m in md5s if m})
                if not norm:
                    return []
                ph = ",".join("?" * len(norm))
                found = self._run(
                    rel,
                    'SELECT "%s", "%s", "%s" FROM "%s" WHERE lower("%s") IN (%s)' % (dir1_col, dir2_col, fname_col, tbl, md5_col, ph),
                    norm,
                )
        except EngineError:
            return []
        out = []
        for d1, d2, fname in found:
            s1 = d2i.get(int(d1), str(d1 or "")) if isinstance(d1, int) else str(d1 or "")
            s2 = d2i.get(int(d2), str(d2 or "")) if isinstance(d2, int) else str(d2 or "")
            if s1 and s2 and fname:
                out.append((s1, s2, str(fname)))
        return out

    def image(self, username, msg_id, thumb=False, with_quality=False):
        """定位并解密一条图片消息对应的本地图片，返回 (bytes, mime) 或 None；with_quality=True 时返回 (bytes, mime, quality)。"""
        if not username or not msg_id or ":" not in msg_id:
            return None
        rel, lid_s = msg_id.rsplit(":", 1)
        if rel not in self.shards_for(username):
            return None
        try:
            lid = _sq(lid_s)
        except (TypeError, ValueError, EngineError):
            return None
        table = table_name(username)
        try:
            rows = self._run(
                rel,
                'SELECT local_type, create_time, message_content, WCDB_CT_message_content, packed_info_data FROM "%s" WHERE local_id = ? LIMIT 1' % table,
                (lid,),
            )
        except EngineError:
            return None
        if not rows:
            return None
        local_type, create_time, content, ct, packed_info = rows[0]
        if split_type(local_type)[0] != 3:
            return None
        media_dir = self.engine.media_dir()
        if not media_dir:
            return None
        xml = self.engine.decoder(rel).text(content, ct)
        refs = media.extract_image_refs(xml, packed_info)
        md5s = [r for r in refs if _HEX32_RE.match(r)]
        hardlink_rows = self._hardlink_lookup(md5s)
        candidates = media.iter_image_candidates(media_dir, username, create_time, refs, thumb=thumb, hardlink_rows=hardlink_rows)
        if not candidates:
            return None
        v2_keys, xor_keys = self._v2_keys()
        aes = self.engine.aes_cipher()
        for path in candidates:
            try:
                if os.path.getsize(path) > _MAX_IMAGE_BYTES:
                    continue
                with open(path, "rb") as f:
                    raw = f.read(_MAX_IMAGE_BYTES + 1)
                if len(raw) > _MAX_IMAGE_BYTES:
                    continue
            except OSError:
                continue
            got = media.decrypt_dat(raw, aes=aes, v2_keys=v2_keys, xor_keys=xor_keys)
            if got:
                if with_quality:
                    return got[0], got[1], media.image_quality_for_path(path)
                return got
        return None

    def _video_hardlink_lookup(self, md5s):
        if not md5s:
            return []
        rel = "hardlink/hardlink.db"
        try:
            self.engine.get_db(rel)
            gen = self.engine.generation(rel)
        except EngineError:
            return []
        try:
            with self._lock:
                meta = self._video_hardlink_meta
                if meta is None or meta[0] != gen:
                    rows = self._run(rel, "SELECT name FROM sqlite_master WHERE type='table'")
                    names = {r[0] for r in rows}
                    tbl = "video_hardlink_info_v4" if "video_hardlink_info_v4" in names else ("video_hardlink_info_v3" if "video_hardlink_info_v3" in names else None)
                    info = None
                    if tbl:
                        cols = [r[1] for r in self._run(rel, 'PRAGMA table_info("%s")' % tbl)]
                        md5_col = "md5" if "md5" in cols else ("md5_hash" if "md5_hash" in cols else None)
                        if md5_col and "dir1" in cols and "dir2" in cols and "file_name" in cols:
                            dir_tbl = "dir2id" if "dir2id" in names else None
                            dir_col = None
                            if dir_tbl:
                                dcols = [r[1] for r in self._run(rel, 'PRAGMA table_info("%s")' % dir_tbl)]
                                dir_col = "username" if "username" in dcols else (dcols[1] if len(dcols) > 1 else (dcols[0] if dcols else None))
                            info = (tbl, md5_col, "dir1", "dir2", "file_name", dir_tbl, dir_col)
                    meta = (gen, info)
                    self._video_hardlink_meta = meta
                info = meta[1]
                if not info:
                    return []
                tbl, md5_col, dir1_col, dir2_col, fname_col, dir_tbl, dir_col = info
                if dir_tbl and dir_col and (self._dir2id is None or self._dir2id_gen != gen):
                    drows = self._run(rel, 'SELECT rowid, "%s" FROM "%s"' % (dir_col, dir_tbl))
                    self._dir2id = {int(rid): str(val or "") for rid, val in drows}
                    self._dir2id_gen = gen
                d2i = self._dir2id or {}
                norm = sorted({m.lower() for m in md5s if m})
                if not norm:
                    return []
                ph = ",".join("?" * len(norm))
                found = self._run(
                    rel,
                    'SELECT "%s", "%s", "%s" FROM "%s" WHERE lower("%s") IN (%s)' % (dir1_col, dir2_col, fname_col, tbl, md5_col, ph),
                    norm,
                )
        except EngineError:
            return []
        out = []
        for d1, d2, fname in found:
            s1 = d2i.get(int(d1), str(d1 or "")) if isinstance(d1, int) else str(d1 or "")
            s2 = d2i.get(int(d2), str(d2 or "")) if isinstance(d2, int) else str(d2 or "")
            if s1 and fname:
                out.append((s1, s2, str(fname)))
        return out

    def video(self, username, msg_id, thumb=False):
        """定位一条视频消息对应的本地视频文件或封面。
        thumb=True 返回 (bytes, mime)；thumb=False 返回 (path, size, mime)；找不到返回 None。
        """
        if not username or not msg_id or ":" not in msg_id:
            return None
        rel, lid_s = msg_id.rsplit(":", 1)
        if rel not in self.shards_for(username):
            return None
        try:
            lid = _sq(lid_s)
        except (TypeError, ValueError, EngineError):
            return None
        table = table_name(username)
        try:
            rows = self._run(
                rel,
                'SELECT local_type, create_time, message_content, WCDB_CT_message_content, packed_info_data FROM "%s" WHERE local_id = ? LIMIT 1' % table,
                (lid,),
            )
        except EngineError:
            return None
        if not rows:
            return None
        local_type, create_time, content, ct, packed_info = rows[0]
        if split_type(local_type)[0] != 43:
            return None
        media_dir = self.engine.media_dir()
        if not media_dir:
            return None
        xml = self.engine.decoder(rel).text(content, ct)
        refs = media.extract_video_refs(xml, packed_info)
        md5s = [r for r in refs if _HEX32_RE.match(r)]
        hardlink_rows = self._video_hardlink_lookup(md5s)
        path = media.find_video_file(media_dir, create_time, refs, thumb=thumb, hardlink_rows=hardlink_rows)
        if not path:
            return None
        if thumb:
            try:
                if os.path.getsize(path) > _MAX_IMAGE_BYTES:
                    return None
                with open(path, "rb") as f:
                    raw = f.read(_MAX_IMAGE_BYTES + 1)
                if len(raw) > _MAX_IMAGE_BYTES:
                    return None
            except OSError:
                return None
            v2_keys, xor_keys = self._v2_keys()
            return media.decrypt_dat(raw, aes=self.engine.aes_cipher(), v2_keys=v2_keys, xor_keys=xor_keys)
        try:
            size = os.path.getsize(path)
        except OSError:
            return None
        if size <= 0:
            return None
        mime = "video/quicktime" if path.lower().endswith(".mov") else "video/mp4"
        return path, size, mime

    def avatar(self, username):
        """从头像库取头像，返回 (bytes, mime) 或 None。"""
        if not username:
            return None
        try:
            row = self._run(
                "head_image/head_image.db",
                "SELECT image_buffer FROM head_image WHERE username = ? ORDER BY update_time DESC LIMIT 1",
                (username,),
            )
        except EngineError:
            return None
        if not row or not row[0][0]:
            return None
        data = bytes(row[0][0])
        if data[:3] == b"\xff\xd8\xff":
            mime = "image/jpeg"
        elif data[:8] == b"\x89PNG\r\n\x1a\n":
            mime = "image/png"
        elif data[:6] in (b"GIF87a", b"GIF89a"):
            mime = "image/gif"
        elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            mime = "image/webp"
        else:
            return None
        return data, mime


def _parse_cursor(cursor, n):
    try:
        si, lid = cursor.split(":")
        si, lid = _sq(si, "bad_cursor", "翻页位置无效"), _sq(lid, "bad_cursor", "翻页位置无效")
    except (ValueError, AttributeError):
        raise EngineError("bad_cursor", "翻页位置无效")
    if n and not 0 <= si < n:
        raise EngineError("bad_cursor", "数据已更新，请刷新后重试")
    return si, lid
