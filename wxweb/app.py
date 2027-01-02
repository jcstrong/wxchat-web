# -*- coding: utf-8 -*-
"""应用层：把配置、引擎、查询层、登录、agent 接入组装起来，并管理“提问”。"""
import collections
import os
import queue
import secrets
import threading
import time
import traceback

from . import agents, ask, auth, engine, query
from .config import MAX_ALLOWED_HOSTS, Config, check_host_name
from .crypto import make_aes
from .errors import EngineError
from .util import VERSION, atomic_write_json, now_ts, rand_token, read_json, short_path, ts_to_str, wipe_dir

ERROR_TITLE = {
    "not_configured": "还没有完成设置", "data_dir": "数据目录有问题", "key_file": "密钥文件有问题",
    "bad_key": "密钥和数据库对不上", "missing_db": "找不到数据库文件", "no_shard": "没有找到消息数据库",
    "index_failed": "消息索引没建起来", "copy_corrupt": "读到的数据不完整，请重试", "io": "读取数据时出错",
    "bad_cursor": "翻页位置无效", "bad_request": "请求有误", "not_found": "没有找到", "busy": "请稍等",
    "bad_listen_host": "监听地址无效",
}
STOPIF = (KeyboardInterrupt, SystemExit)


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


class QueryManager:
    """提问队列：每个问题在后台线程里处理，结果内存里留一份、落盘一份精简的。"""

    HISTORY_FILE = "history.json"
    HISTORY_MAX = 100
    TOKEN_TTL = 900  # 给 agent 的一次性令牌有效期（秒）

    def __init__(self, app):
        self.app = app
        self._lock = threading.RLock()
        self._items = collections.OrderedDict()  # 新的在前
        self._queue = queue.Queue()
        self._tokens = {}
        self._thread = None
        self._load()

    def start(self):
        if not self._thread or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, name="wxchat-queries", daemon=True)
            self._thread.start()

    # ------------------------------------------------------------ 对外
    def submit(self, text, context=None):
        text = (text or "").strip()
        if not text:
            raise EngineError("bad_request", "问题不能为空")
        if len(text) > 2000:
            raise EngineError("bad_request", "问题太长了（最多 2000 字）")
        with self._lock:
            working = sum(1 for r in self._items.values() if r["status"] == "working")
        if working >= 5:
            raise EngineError("busy", "还有 %d 个问题在处理中，请等它们完成" % working)
        rec = {
            "id": rand_token(8), "text": text, "status": "working", "created_at": now_ts(), "done_at": None,
            "type": None, "by": None, "result": None, "context": dict(context or {}),
        }
        with self._lock:
            self._items[rec["id"]] = rec
            self._items.move_to_end(rec["id"], last=False)
            while len(self._items) > self.HISTORY_MAX:
                self._items.popitem(last=True)
        self._queue.put(rec["id"])
        return self.public(rec)

    def get(self, qid):
        with self._lock:
            rec = self._items.get(qid)
        if not rec:
            raise EngineError("not_found", "没有找到这个问题")
        out = self.public(rec)
        if rec["status"] == "done":
            res = self._materialize(rec)
            # 下划线开头的键只在服务内部用（比如落盘时省掉聊天原文的标记），不返回给页面
            out["result"] = {k: v for k, v in res.items() if not k.startswith("_")} if isinstance(res, dict) else res
        return out

    def listing(self, limit=50):
        out = []
        with self._lock:
            items = list(self._items.values())
        for rec in items[: max(1, min(int(limit or 50), self.HISTORY_MAX))]:
            out.append(self.public(rec))
        return out

    def page(self, qid, cursor=None, direction="latest", limit=50):
        """问答结果里的聊天记录翻页（“加载更早 / 后续的消息”）。

        不带游标时，用这个结果自己那一侧的游标（结果里最早 / 最新一条消息的位置）；
        结果本身没有游标（一句话答案那种）时，按它的起点取一页。"""
        rec = self._rec(qid)
        res = self._materialize(rec)
        thread = res.get("thread") or {}
        username = thread.get("username") or (res.get("contact") or {}).get("username")
        if not username:
            raise EngineError("bad_request", "这个结果没有可以翻页的聊天记录")
        direction = direction if direction in ("older", "newer") else "latest"
        if not cursor and direction != "latest":
            cursor = ((res.get(direction) or {}).get("cursor")) or None
        return self.app.queries.messages(
            username, cursor=cursor, direction=direction, limit=limit,
            types=thread.get("types"), q=thread.get("q"),
            around_ts=_int(thread.get("around_ts")), from_ts=_int(thread.get("from_ts")), until_ts=_int(thread.get("until_ts")),
        )

    def choose(self, qid, choice_id):
        """联系人重名时，用户选了一个，带着这个选择重新问一遍。"""
        rec = self._rec(qid)
        res = self._materialize(rec)
        if res.get("type") != "choice":
            raise EngineError("bad_request", "这个问题不需要选择")
        valid = {o.get("id") for o in res.get("options") or []}
        if choice_id not in valid:
            raise EngineError("bad_request", "这个选项不在候选里")
        return self.submit(rec["text"], {"username": choice_id, "parent": qid})

    def remove(self, qid):
        with self._lock:
            if self._items.pop(qid, None):
                self._save_locked()

    def clear(self):
        with self._lock:
            self._items = collections.OrderedDict()
            self._save_locked()

    def hints(self, exclude=None, limit=5):
        """最近的几个问题和结论，写进给 agent 的提示词里，用来理解“那上个月呢”。"""
        out = []
        with self._lock:
            items = list(self._items.values())
        for rec in items:
            if rec["id"] == exclude or rec["status"] != "done" or not rec.get("result"):
                continue
            res = rec["result"]
            head = res.get("main") or res.get("title") or ""
            out.append("%s → %s" % (rec["text"][:60], str(head)[:80]))
            if len(out) >= limit:
                break
        return out

    # ------------------------------------------------------------ 一次性令牌
    def issue_token(self, qid):
        token = rand_token(18)
        now = time.time()
        with self._lock:
            for t in [t for t, (q, exp) in self._tokens.items() if exp < now]:
                self._tokens.pop(t, None)
            self._tokens[token] = (qid, now + self.TOKEN_TTL)
        return token

    def check_token(self, token):
        if not token:
            return None
        with self._lock:
            hit = self._tokens.get(token)
        if hit and hit[1] >= time.time():
            return hit[0]
        return None

    # ------------------------------------------------------------ 处理
    def _rec(self, qid):
        with self._lock:
            rec = self._items.get(qid)
        if not rec:
            raise EngineError("not_found", "没有找到这个问题")
        return rec

    def _loop(self):
        while True:
            qid = self._queue.get()
            try:
                self._process(qid)
            except STOPIF:
                raise
            except Exception:
                traceback.print_exc()
            finally:
                self._queue.task_done()

    def _process(self, qid):
        rec = self._rec(qid)
        started = time.time()
        by = "builtin"
        try:
            self.app.require_ready()
            mode = self.app.agent_mode()
            if mode in ("openclaw", "hermes"):
                by = mode
                result = self._via_bridge(rec)
            elif mode == "poll":
                by = "poll"
                result = self._via_poll(rec)
            else:
                result = ask.answer(self.app, rec["text"], rec.get("context")) or self._need_agent()
        except EngineError as e:
            result = {"type": "error", "code": e.code, "title": ERROR_TITLE.get(e.code, "查询没成功"), "detail": e.message}
        except STOPIF:
            raise
        except Exception as e:
            traceback.print_exc()
            result = {"type": "error", "title": "处理这个问题时出了错", "detail": short_path("%s: %s" % (type(e).__name__, str(e)))[:200]}
        result.setdefault("by", by)
        result["elapsed"] = round(time.time() - started, 1)
        with self._lock:
            rec.update(status="done", type=result.get("type", "error"), result=result, by=by, done_at=now_ts())
            rec.pop("_event", None)
            rec.pop("_agent_result", None)
            self._save_locked()

    @staticmethod
    def _need_agent():
        return {
            "type": "need_agent", "title": "这个问题需要 AI agent 来回答",
            "detail": "没接入 agent 时，我只能回答几种固定问法。接入后就可以自由提问，比如总结、归纳、连续追问。",
        }

    def _via_bridge(self, rec):
        """交给本机的 agent（OpenClaw 或 Hermes，看 self.app.bridge 是哪个）：它只负责理解问题、调工具、给结构化结论。"""
        settings = self.app.cfg.data["agent"]
        token = self.issue_token(rec["id"])
        focus_u = (rec.get("context") or {}).get("username")
        focus = self.app.queries.info(focus_u) if focus_u else None
        prompt = agents.build_prompt(
            rec["text"], self.app.base_url(), token,
            ts_to_str(now_ts(), "%Y-%m-%d %H:%M（星期%a）"), self.hints(exclude=rec["id"]),
            focus=focus,
        )
        out = self.app.bridge.run(prompt, timeout=_int(settings.get("timeout")) or 600)
        if not out.get("ok"):
            return {"type": "error", "title": "AI agent 没能完成这次回答", "detail": "\n\n".join(x for x in (out.get("error"), out.get("hint")) if x)}
        obj = agents.extract_json(out.get("text"))
        if not isinstance(obj, dict) or not obj.get("type"):
            text = (out.get("text") or "").strip()
            return {"type": "answer", "main": text[:4000] or "agent 没有返回内容。", "sub": "", "facts": []}
        return self.from_agent(obj)

    def _via_poll(self, rec):
        event = threading.Event()
        with self._lock:
            rec["_event"] = event
        self.app.poll_hub.enqueue(rec["id"])
        if not event.wait(min(3600, _int(self.app.cfg.data["agent"].get("timeout")) or 1800)):
            return {"type": "error", "title": "等不到 agent 来处理这个问题", "detail": "请确认你的 agent 正在按协议轮询 /api/agent/next。"}
        with self._lock:
            obj = rec.get("_agent_result")
        if not isinstance(obj, dict):
            return {"type": "error", "title": "agent 没有给出有效的结果", "detail": ""}
        return self.from_agent(obj)

    def next_pending(self, wait=25):
        """给轮询模式的 agent 领一个待处理的问题。"""
        qid = self.app.poll_hub.next(wait)
        if not qid:
            return None
        with self._lock:
            rec = self._items.get(qid)
        return self.public(rec) if rec and rec["status"] == "working" else None

    def submit_agent_answer(self, qid, result):
        with self._lock:
            rec = self._items.get(qid)
            if not rec or rec["status"] != "working":
                raise EngineError("bad_request", "这个问题不存在或已经处理完了")
            rec["_agent_result"] = result
            if rec.get("_event"):
                rec["_event"].set()
                return
        # openclaw / 内置模式下也允许直接提交：直接落结果
        self._finish_external(rec, result)

    def _finish_external(self, rec, result):
        res = self.from_agent(result) if isinstance(result, dict) and result.get("type") else {"type": "error", "title": "agent 没有给出有效的结果", "detail": ""}
        res.setdefault("by", "poll")
        with self._lock:
            if rec["status"] != "working":
                return
            rec.update(status="done", type=res.get("type"), result=res, by="poll", done_at=now_ts())
            self._save_locked()

    @staticmethod
    def _params(thread):
        return {
            "types": thread.get("types") or None, "q": thread.get("q") or None,
            "around_ts": _int(thread.get("around_ts")), "from_ts": _int(thread.get("from_ts")),
            "until_ts": _int(thread.get("until_ts")) if _int(thread.get("until_ts")) is not None else _int(thread.get("end_ts")),
        }

    def from_agent(self, obj):
        """把 agent 给的结论补全成前端要的结构：聊天原文、文件列表由服务自己查。"""
        q = self.app.queries
        kind = str(obj.get("type") or "answer")
        thread = obj.get("thread") if isinstance(obj.get("thread"), dict) else {}
        username = thread.get("username") if thread else None
        if username and not q.info(username):
            username = None
        if kind == "messages":
            if not username:
                return {"type": "empty", "title": obj.get("title") or "还不确定要看哪个会话", "detail": "请告诉我是和谁的聊天记录。"}
            params = self._params(thread)
            page = q.messages(username, limit=max(1, min(_int(thread.get("limit")) or 50, 200)), **params)
            return {
                "type": "messages", "contact": page["contact"], "title": obj.get("title") or ("%s 的聊天记录" % page["contact"]["name"]),
                "range": str(obj.get("range") or ""), "count": len(page["messages"]), "summary": obj.get("summary"),
                "messages": page["messages"], "older": page["older"], "newer": page["newer"],
                "thread": dict(thread, **params),
            }
        if kind == "files":
            kinds = obj.get("kinds") or thread.get("kinds") or "file"
            items = q.files(username, kinds, 200)
            return {
                "type": "files", "contact": q.info(username) if username else None,
                "scope": str(obj.get("scope") or ""), "title": obj.get("title") or "收到的文件",
                "files": items, "count": len(items), "thread": {"username": username, "kinds": kinds},
            }
        if kind == "choice":
            options = []
            for o in obj.get("options") or []:
                if isinstance(o, dict) and o.get("id") and q.info(o["id"]):
                    options.append({"id": o["id"], "label": str(o.get("label") or q.info(o["id"])["name"]), "sub": str(o.get("sub") or "")})
            if not options:
                return {"type": "empty", "title": obj.get("title") or "没有找到匹配的联系人", "detail": str(obj.get("detail") or "")}
            return {"type": "choice", "title": obj.get("title") or "你问的是哪一位？", "options": options}
        if kind == "empty":
            return {"type": "empty", "title": obj.get("title") or "没有找到", "detail": str(obj.get("detail") or ""), "acts": []}
        facts = [list(map(str, f)) for f in (obj.get("facts") or []) if isinstance(f, (list, tuple)) and len(f) == 2][:6]
        res = {
            "type": "answer", "main": str(obj.get("main") or obj.get("text") or "（agent 没有给出结论）"),
            "sub": str(obj.get("sub") or ""), "facts": facts,
        }
        if username:
            params = self._params(thread)
            page = q.messages(username, limit=max(1, min(_int(thread.get("limit")) or 5, 200)), **params)
            res["first"] = page["messages"][:5]
            res["thread"] = dict(thread, **params)
        return res

    # ------------------------------------------------------------ 存取
    def public(self, rec):
        out = {k: rec.get(k) for k in ("id", "text", "status", "created_at", "done_at", "type", "by", "context")}
        res = rec.get("result")
        if isinstance(res, dict):
            out["summary"] = res.get("main") or res.get("title") or ""
        return out

    def _materialize(self, rec):
        res = rec.get("result")
        if isinstance(res, dict) and res.get("_lazy"):
            res = self._hydrate(res)
            with self._lock:
                rec["result"] = res
        return res

    def _hydrate(self, res):
        """历史记录只存了精简信息，这里按需把聊天原文补回来。"""
        q = self.app.queries
        res = dict(res)
        try:
            thread = res.get("thread") or {}
            username = thread.get("username")
            if res.get("type") == "messages" and username:
                page = q.messages(username, limit=max(1, min(_int(thread.get("limit")) or 50, 200)), **self._params(thread))
                res.update(messages=page["messages"], older=page["older"], newer=page["newer"], contact=page["contact"])
            elif res.get("type") == "answer" and username:
                page = q.messages(username, limit=max(1, min(_int(thread.get("n_first")) or 5, 5)), **self._params(thread))
                res["first"] = page["messages"]
                if res.get("_sub_head") and res["first"]:
                    # 落盘时没保存聊天原文（见 _trim）：这里用第一条消息的开头把 sub 补全
                    res["sub"] = "%s：%s" % (res["_sub_head"], res["first"][0]["text"][:40])
            elif res.get("type") == "files":
                items = q.files(username, thread.get("kinds") or "file", 200)
                res["files"] = items
                res["count"] = len(items)
        except EngineError as e:
            res["error"] = e.message
        res.pop("_lazy", None)
        return res

    @staticmethod
    def _trim(result):
        if not isinstance(result, dict):
            return result
        out = {k: v for k, v in result.items() if k not in ("messages", "first", "files", "elapsed")}
        if result.get("_sub_head"):
            out["sub"] = result["_sub_head"]  # sub 里有聊天原文：历史文件里只留不带原文的那一句（M-3）
        if result.get("type") in ("messages", "files") or result.get("first"):
            out["_lazy"] = True
        return out

    def _load(self):
        data = read_json(os.path.join(self.app.cfg.home, self.HISTORY_FILE), [])
        items = collections.OrderedDict()
        for rec in data if isinstance(data, list) else []:
            if isinstance(rec, dict) and rec.get("id") and rec.get("text"):
                rec.setdefault("status", "done")
                rec.setdefault("result", None)
                rec["context"] = rec.get("context") or {}
                items[rec["id"]] = rec
        self._items = items

    def _save_locked(self):
        data = []
        for rec in self._items.values():
            out = {k: rec.get(k) for k in ("id", "text", "status", "created_at", "done_at", "type", "by", "context")}
            out["result"] = self._trim(rec.get("result"))
            data.append(out)
        try:
            atomic_write_json(os.path.join(self.app.cfg.home, self.HISTORY_FILE), data, 0o600)
        except OSError:
            pass


class _Trial:
    """用来试一下新填的路径和密钥对不对的临时配置。"""

    def __init__(self, data):
        self.data = data

    def get(self, key, default=None):
        return self.data.get(key, default)


class App:
    def __init__(self, home=None, demo=False, demo_gate=False):
        self.demo = demo
        self.demo_gate = bool(demo and demo_gate)  # 演示模式下也走一遍“首次设置 → 登录”的流程，方便开发测试
        self.demo_password = ""
        self.listen_host, self.port = None, None  # 这次实际监听的地址（命令行参数可以临时覆盖设置里的）
        self.supervised = os.environ.get("WXWEB_SUPERVISED", "").strip() == "1"  # 由 launchd 之类的服务管理器拉起、退出后会被重新启动
        self.cfg = Config(home)
        # 还没完成首次设置时生成设置码（S-1）：只打印在本机终端、只存内存、每次启动都不一样
        self.setup_code = None if self.is_setup() else secrets.token_urlsafe(12)
        # 上次运行被强行结束（崩溃、kill -9）时留下的东西：试解密出的明文库（M-3）、给 agent 的提示词（L-10）
        for name in ("check", "prompt"):
            wipe_dir(os.path.join(self.cfg.home, name))
        self.aes = make_aes()
        self.engine = engine.DemoEngine(self.cfg.home) if demo else engine.RealEngine(self.cfg, self.aes, self.cfg.home)
        self.queries = query.Queries(self.engine)
        self.sessions = auth.Sessions()
        self.throttle = auth.LoginThrottle()
        self.poll_hub = agents.PollHub()
        self.qm = QueryManager(self)
        self.reset_bridge()
        self.start_error = None
        self.quiet = False
        # 处理提问的线程：正式模式也必须启动。以前只在演示模式下启动，结果在真实数据上任何提问都会永远停在“处理中”
        self.qm.start()
        if not demo:
            if self.cfg.configured:
                self.start_error = self.reload_engine()
            threading.Thread(target=self._idle_loop, name="wxchat-idle", daemon=True).start()

    def reset_bridge(self):
        """agent 设置变了之后重建 bridge（它记着 agent 设置和检测结果）。两种本机 agent 的 bridge 都建好，
        设置页要同时展示两边的检测结果；self.bridge 指向 mode 选中的那个。"""
        s = self.cfg.data.get("agent") or {}
        self.openclaw_bridge = agents.OpenClawBridge(s, self.cfg.home)
        self.hermes_bridge = agents.HermesBridge(s, self.cfg.home)
        self.bridge = self.hermes_bridge if (s.get("mode") or "off") == "hermes" else self.openclaw_bridge

    def bridge_for(self, mode):
        return self.hermes_bridge if mode == "hermes" else self.openclaw_bridge

    # ------------------------------------------------------------ 引擎
    def reload_engine(self, warm=True):
        if self.demo:
            return None
        if not self.cfg.configured:
            return EngineError("not_configured", "还没有完成初始设置")
        err = self.engine.configure()
        self.start_error = err
        if err is None:
            self.queries.invalidate_names()
            if warm:
                threading.Thread(target=self.engine.warm, daemon=True).start()
        return err

    def require_ready(self):
        if self.demo:
            return
        if self.start_error:
            raise self.start_error

    def validate_paths(self, data_dir, key_file, my_username=""):
        """用临时配置真的解一次联系人库，确认路径和密钥可用。返回 EngineError 或 None。"""
        if self.demo:
            return None
        trial = engine.RealEngine(_Trial({"data_dir": data_dir, "key_file": key_file, "my_username": my_username}), self.aes,
                           os.path.join(self.cfg.home, "check"))
        try:
            trial.configure()
            trial.get_db("contact/contact.db")
            return None
        except EngineError as e:
            return e
        finally:
            trial.wipe_cache()
            try:
                os.rmdir(trial.cache_dir)
            except OSError:
                pass

    def apply_settings(self, data_dir=None, key_file=None, my_username=None):
        """保存数据目录 / 密钥；变了就重新加载引擎。返回 (是否变了, 错误)。

        先在校验用的副本上改，通过了才写回 self.cfg.data（M-2）：校验失败时内存里的配置必须原封不动，
        否则“已设置”的状态会被清掉，首次设置接口就对未登录的人重新打开了。"""
        if self.demo:
            return False, None
        new = dict(self.cfg.data)
        changed = False
        for key, value in (("data_dir", data_dir), ("key_file", key_file), ("my_username", my_username)):
            if value is not None and str(value).strip() != new.get(key, ""):
                new[key] = str(value).strip()
                changed = True
        if not changed:
            return False, None
        if not new["data_dir"] or not new["key_file"]:
            # 数据目录和密钥文件是“已设置”的依据，留空就等于取消设置：这里直接拒绝，不改配置
            empty = "data_dir" if not new["data_dir"] else "key_file"
            return True, EngineError(empty, "数据目录不能留空" if empty == "data_dir" else "密钥文件不能留空")
        err = self.validate_paths(new["data_dir"], new["key_file"], new.get("my_username") or "")
        if err:
            return True, err  # self.cfg.data 没有被碰
        self.cfg.data.update(data_dir=new["data_dir"], key_file=new["key_file"], my_username=new["my_username"])
        self.cfg.save()
        return True, self.reload_engine()

    def allowed_hosts(self):
        """Host 头里额外允许的主机名（小写）。"""
        hosts = self.cfg.data.get("allowed_hosts")
        return [h for h in hosts if isinstance(h, str)] if isinstance(hosts, list) else []

    def allow_host(self, name):
        """把一个主机名加进允许列表（比如检测到的 Tailscale MagicDNS 名）。已经在列表里、不合法或列表已满时不做事。返回是否新增。"""
        try:
            name = check_host_name(name)
        except ValueError:
            return False
        hosts = self.allowed_hosts()
        if name in hosts or len(hosts) >= MAX_ALLOWED_HOSTS:
            return False
        self.cfg.data["allowed_hosts"] = hosts + [name]
        self.cfg.save()
        return True

    def agent_mode(self):
        return self.cfg.data["agent"].get("mode") or "off"

    def is_setup(self):
        """是否已完成首次设置。"""
        if self.demo:
            return not self.demo_gate or bool(self.demo_password)
        return self.cfg.configured

    def is_authenticated(self, cookie):
        if self.demo and not self.demo_gate:
            return True
        return bool(cookie and self.sessions.check(cookie))

    def bind(self, host, port):
        """记下这次实际监听的地址。命令行参数可以临时覆盖设置里的监听地址和端口，但不会写进设置。"""
        self.listen_host, self.port = host, int(port)

    def base_url(self):
        return "http://127.0.0.1:%s" % (self.port or self.cfg.data.get("port") or 8797)

    def status(self):
        eng = self.engine.status()
        return {
            "version": VERSION, "demo": self.demo, "setup": self.is_setup(),
            "agent_mode": self.agent_mode(), "engine": eng,
            "error": self.start_error.message if isinstance(self.start_error, EngineError) else None,
        }

    def schedule_restart(self):
        def _exit():
            time.sleep(0.8)
            self.engine.shutdown()  # os._exit 不执行 finally 和 atexit：先把解密副本清掉（M-3）
            os._exit(0)
        threading.Thread(target=_exit, daemon=True).start()

    def _idle_loop(self):
        while True:
            time.sleep(60)
            idle = _int(self.cfg.data.get("cache_idle_minutes"))
            try:
                if idle and self.engine.cached_count() and time.time() - self.engine.last_access > idle * 60:
                    self.engine.wipe_cache()
                    self.queries.invalidate_names()
            except Exception:
                traceback.print_exc()
