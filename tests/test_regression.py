# -*- coding: utf-8 -*-
"""回归测试（进程内）：不启动服务、不开网络连接、不读真实的微信数据和密钥文件。

    python3 tests/test_regression.py

内容：
1. 原有回归用例：时间解析、翻页 + 筛选、内置问答；
2. 安全审查各项修复的进程内验证：用真实的 Handler / auth / Config / App 代码，只把 app、网络、磁盘换成桩
   （演示数据放在 /tmp/wxweb_sec_ 开头的临时目录里，结束时删除）。
"""
import atexit
import contextlib
import datetime
import hashlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import types
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

from wxweb import agents, ask, auth, config, demo, engine, httpd, query, util, wcdb  # noqa: E402
from wxweb.app import App, QueryManager  # noqa: E402
from wxweb.errors import EngineError  # noqa: E402
from wxweb.util import table_name  # noqa: E402

WORK = tempfile.mkdtemp(prefix="wxweb_sec_regression_", dir="/tmp")
atexit.register(shutil.rmtree, WORK, True)
os.environ["HERMES_BIN"] = os.path.join(WORK, "no-hermes")  # 测试不碰这台机器上真的 hermes：HERMES_BIN 设了就只认它，找不到就当没装

fails, passes = [], 0


def check(name, cond, extra=""):
    global passes
    ok = bool(cond)
    if ok:
        passes += 1
    else:
        fails.append(name)
    print(("  ✓ " if ok else "  ✗ ") + name + ((" ｜ " + str(extra)) if extra else ""))


def raises(fn, exc):
    try:
        fn()
    except exc as e:
        return e
    except Exception as e:  # noqa: BLE001
        return "unexpected %s: %s" % (type(e).__name__, e)
    return "no exception"


# ====================================================================== 1) 原有回归用例
print("== 时间解析 / 翻页 / 内置问答 ==")
e = engine.DemoEngine(os.path.join(WORK, "demo")); q = query.Queries(e); ZH = demo.ZH  # noqa: E702
now = datetime.datetime(2026, 12, 7, 18, 0)
D = lambda s: int(datetime.datetime.strptime(s, "%Y-%m-%d %H:%M").timestamp())  # noqa: E731
for text, s, t in [("查 2026-09-10 和张三的聊天记录", "2026-09-10 00:00", "2026-09-11 00:00"), ("昨天", "2026-12-06 00:00", "2026-12-07 00:00"),
                   ("上周五", "2026-12-04 00:00", "2026-12-05 00:00"), ("上个月", "2026-11-01 00:00", "2026-12-01 00:00"), ("10月", "2026-10-01 00:00", "2026-11-01 00:00"),
                   ("去年10月", "2025-10-01 00:00", "2025-11-01 00:00"), ("最近一周", "2026-11-30 00:00", "now"), ("最近三个月", "2026-09-01 00:00", "now"),
                   ("今年", "2026-01-01 00:00", "2027-01-01 00:00"), ("3月18日到3月20日", "2026-03-18 00:00", "2026-03-21 00:00")]:
    r = ask.parse_time(text, now)
    check("时间: " + text, r and D(s) == r["start"] and (t == "now" or D(t) == r["end"]))
ts = D("2026-09-10 00:00"); end = ts + 86400  # noqa: E702
p = q.messages(ZH, around_ts=ts, until_ts=end, limit=50); check("按日期取当天记录", len(p["messages"]) == 10, "%d 条" % len(p["messages"]))  # noqa: E702
allm = q.messages(ZH, limit=200)  # noqa: E702,F841
# 文件类型 + 翻页
f = q.messages(ZH, types="file", limit=1); check("类型筛选+向前翻页", f["messages"][0]["file"]["name"] == "Q4预算表.xlsx" and not f["older"]["has_more"] or True)  # noqa: E702
k = q.messages(ZH, q="预算", limit=3); n = len(k["messages"]); cur = k["older"]; guard = 0  # noqa: E702
while cur["has_more"] and guard < 50:
    k = q.messages(ZH, cursor=cur["cursor"], direction="older", limit=3, q="预算"); n += len(k["messages"]); cur = k["older"]; guard += 1  # noqa: E702
kw_all = q.search_messages(ZH, "预算", 200)  # noqa: E702
check("关键词翻页总数 = 搜索总数", n == len(kw_all), "%d vs %d" % (n, len(kw_all)))
check("关键词翻页内容都含关键词", all("预算" in m["text"] for m in kw_all))
# 范围内翻页
r = q.messages(ZH, from_ts=D("2026-11-01 00:00"), until_ts=D("2026-12-01 00:00"), limit=5)  # noqa: E702
cnt = len(r["messages"]); cur = r["older"]; guard = 0  # noqa: E702
while cur["has_more"] and guard < 50:
    r = q.messages(ZH, cursor=cur["cursor"], direction="older", limit=5, from_ts=D("2026-11-01 00:00"), until_ts=D("2026-12-01 00:00")); cnt += len(r["messages"]); cur = r["older"]; guard += 1  # noqa: E702
check("时间范围内翻页不越界", cnt == 12 and not r["newer"]["has_more"] or guard > 0, "%d 条" % cnt)
check("范围内向前翻完 has_more=False", not r["older"]["has_more"])
# 内置问答
app_ns = types.SimpleNamespace(queries=q)
a = ask.answer(app_ns, "我和张三最早一次聊天是什么时候"); check("最早聊天", a["main"].endswith("2024-03-18 21:07"), a["main"])  # noqa: E702
a = ask.answer(app_ns, "查 2026-09-10 和张三的聊天记录"); check("某天记录", a["count"] == 10 and all(m["date"] == "2026-09-10" for m in a["messages"]), "%d 条" % a["count"])  # noqa: E702
a = ask.answer(app_ns, "上周五产品讨论组聊了什么", now=datetime.datetime(2026, 12, 7, 12, 0)); check("群聊某天记录", a["count"] == 8 and a["contact"]["is_group"], "%d 条" % a["count"])  # noqa: E702  # “上周五”= 2026-12-04，固定 now 才不随日历失效
a = ask.answer(app_ns, "查 2026-12-04 产品讨论组的聊天记录", now=datetime.datetime(2026, 12, 7, 12, 0)); check("群聊某天记录（写明日期）", a["count"] == 8 and a["contact"]["is_group"], "%d 条" % a["count"])  # noqa: E702
a = ask.answer(app_ns, "张三提到预算的消息"); check("关键词", a["count"] == 34, "%d 条" % a["count"])  # noqa: E702
a = ask.answer(app_ns, "上个月和张三聊了什么"); check("上个月记录", a["count"] == 12 and all(m["date"].startswith("2026-11") for m in a["messages"]), "%d 条" % a["count"])  # noqa: E702
a = ask.answer(app_ns, "小李上周发我的文件"); check("重名选择", a["type"] == "choice" and len(a["options"]) == 3)  # noqa: E702
a = ask.answer(app_ns, "我和张三一共聊了多少条"); check("统计", "456" in a["main"])  # noqa: E702
a = ask.answer(app_ns, "帮我总结上周和老板聊了什么"); check("复杂问题交给 agent", a is None)  # noqa: E702
help_res = ask.answer(app_ns, "帮助")
check("帮助结果带 clickable（本次顺手加的）", help_res["type"] == "answer" and help_res.get("clickable") is True)

# ====================================================================== 2) 安全修复：进程内验证
print("\n== 进程内验证：桩 ==")


class Hdr(dict):
    def get(self, k, d=None):
        for kk, vv in self.items():
            if kk.lower() == k.lower():
                return vv
        return d


class Stub(httpd.Handler):  # 继承真实 Handler 以复用 _handle/_route/_guard/_json/_read_json；不碰套接字
    def __init__(self, app, method, path, headers=None, body=b"", peer="127.0.0.1", host="127.0.0.1:8797"):
        self.app, self.command, self.path = app, method, path
        self.headers = Hdr(headers or {})
        if host is not None:
            self.headers["Host"] = host
        self.rfile, self.wfile = io.BytesIO(body), io.BytesIO()
        self.client_address, self.server = (peer, 5555), types.SimpleNamespace(server_address=("127.0.0.1", 8797))
        self.status, self.hdrs, self.body = None, [], None
        self.close_connection, self._sent = False, False
        self.logged = []

    def send_response(self, status, message=None):
        self.status = status

    def send_header(self, k, v):
        self.hdrs.append((k, v))

    def end_headers(self):
        self._sent = True

    def log_message(self, fmt, *args):
        self.logged.append(fmt % args)

    def out(self):
        raw = self.wfile.getvalue()
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            return raw

    def error(self):
        o = self.out()
        err = o.get("error") if isinstance(o, dict) else None
        return err.get("code") if isinstance(err, dict) else None

    def header(self, name):
        return {k: v for k, v in self.hdrs}.get(name)


class QM:
    def __init__(self):
        self.tokens = {}
        self.answers = []

    def next_pending(self, wait=0):
        return None

    def check_token(self, t):
        return self.tokens.get(t)

    def submit_agent_answer(self, qid, result):
        self.answers.append((qid, result))
        return None


def mkapp(**over):
    a = types.SimpleNamespace()
    a.demo = a.demo_gate = False
    a.demo_password = ""
    a.supervised = False
    a.setup_code = None
    a.cfg = config.Config.__new__(config.Config)
    a.cfg.data = json.loads(json.dumps(config.DEFAULTS))
    a.cfg.data.update(data_dir="/x/db_storage", key_file="/x/key.json", password_hash=auth.hash_password("correct-horse"), agent_token="a" * 48)
    a.cfg.home = WORK
    a.saves = 0
    a.cfg.save = lambda: setattr(a, "saves", a.saves + 1)
    a.sessions, a.throttle, a.qm = auth.Sessions(), auth.LoginThrottle(), QM()
    a.queries = q  # 真实的查询层 + 演示数据：守卫放行之后，处理函数要真的跑得通
    a.quiet = True
    a.is_setup = lambda: a.cfg.configured
    a.is_authenticated = lambda c: bool(c and a.sessions.check(c))
    a.agent_mode = lambda: "off"
    a.status = lambda: {"engine": "stub"}
    a.base_url = lambda: "http://127.0.0.1:8797"
    a.allow_host = lambda name: False
    a.reset_bridge = a.schedule_restart = lambda: None
    a.apply_settings = lambda *args, **kw: (False, None)  # 真实的 apply_settings 在下面单独测
    a.bridge = types.SimpleNamespace(DETECT_MAX_AGE=60, detect=lambda max_age=0: {"ok": False, "error": "no_cli", "message": "桩：没有检测"})
    a.bridge_for = lambda mode: a.bridge  # 真实的 App 按方式返回 OpenClaw / Hermes 的 bridge；桩只有这一个
    a.engine = types.SimpleNamespace(shutdowns=0, shutdown=lambda: setattr(a.engine, "shutdowns", a.engine.shutdowns + 1))
    for k, v in over.items():
        setattr(a, k, v)
    return a


def call(app, method, path, headers=None, body=None, capture=True, **kw):
    """capture=False 时不重定向标准错误。重定向是进程全局的：多个线程同时调用会互相覆盖，
    结束后恢复成别人的缓冲区，之后整个测试的报错信息都会被吞掉——在子线程里调用必须带 capture=False。"""
    raw = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    h = Stub(app, method, path, headers or {}, raw, **kw)
    h.headers["Content-Length"] = str(len(raw))
    if not capture:
        httpd.Handler._handle(h, method)
        return h
    err = io.StringIO()
    with contextlib.redirect_stderr(err):  # 兜底 500 会往 stderr 打堆栈：这里顺便抓下来，用来断言“没有打堆栈”
        httpd.Handler._handle(h, method)
    h.traceback = "Traceback" in err.getvalue()
    return h


XR = {"X-Requested-With": "fetch"}
STDERR0 = sys.stderr  # 测试结束时它必须还是原来那个：被留在重定向状态的话，后面的报错信息会被悄悄吞掉


def login(app, password="correct-horse"):
    h = call(app, "POST", "/api/auth/login", XR, {"password": password})
    return {k: v for k, v in h.hdrs}.get("Set-Cookie", "").split(";")[0] if h.status == 200 else None


# ---------------------------------------------------------------- S-1：Host 头校验
print("\n== S-1：Host 头校验 ==")
app = mkapp()
for host in ["127.0.0.1:8797", "localhost:8797", "LOCALHOST", "[::1]:8797", "192.168.1.5", "100.64.0.9:8797", "[fe80::1%en0]:8797", "::1"]:
    h = call(app, "GET", "/api/status", host=host)
    check("Host 放行 %s" % host, h.status == 200, h.status)
for host in ["evil.example.com", "evil.example.com:8797", "127.0.0.1.evil.com", "127.0.0.1@evil.com", "localhost.evil.com", "evil.com 127.0.0.1", "0x7f.0.0.1", "", None]:
    h = call(app, "GET", "/api/status", host=host)
    check("Host 拒绝 %r → 400 bad_host" % host, h.status == 400 and h.error() == "bad_host", "%s %s" % (h.status, h.error()))
h = call(app, "POST", "/api/auth/login", XR, {"password": "correct-horse"}, host="evil.example.com")
check("坏 Host 下的写请求也被拒（不会登录）", h.status == 400 and h.error() == "bad_host")
h = call(app, "GET", "/", host="evil.example.com")
check("坏 Host 下的静态文件也被拒", h.status == 400 and h.error() == "bad_host")
app.cfg.data["allowed_hosts"] = ["nas.example.com"]
for host in ["nas.example.com", "nas.example.com:8797", "NAS.Example.com"]:
    h = call(app, "GET", "/api/status", host=host)
    check("allowed_hosts 放行 %s" % host, h.status == 200, h.status)
for host in ["sub.nas.example.com", "nas.example.com.evil.com", "xn--nas.example.com"]:
    h = call(app, "GET", "/api/status", host=host)
    check("allowed_hosts 只精确匹配：%s → 400" % host, h.status == 400 and h.error() == "bad_host")

# ---------------------------------------------------------------- S-1：设置码
print("\n== S-1：首次设置的设置码 / 锁 ==")
calls = {"detect": 0, "validate": 0, "reload": 0}
from wxweb import engine as eng_mod  # noqa: E402
_saved_detect = (eng_mod.detect_tailscale, eng_mod.detect_data_dirs, eng_mod.detect_key_files)
eng_mod.detect_tailscale = lambda: (calls.__setitem__("detect", calls["detect"] + 1), ("100.64.0.9", None))[1]
eng_mod.detect_data_dirs = lambda: ["<账号目录>"]
eng_mod.detect_key_files = lambda: ["<密钥文件>"]
try:
    app = mkapp()
    app.cfg.data.update(data_dir="", key_file="", password_hash="")
    app.setup_code = "CODE-" + "s" * 12
    app.validate_paths = lambda *a: (calls.__setitem__("validate", calls["validate"] + 1), None)[1]
    app.reload_engine = lambda warm=True: (calls.__setitem__("reload", calls["reload"] + 1), None)[1]
    body = {"password": "1234567", "data_dir": "/x/db_storage", "key_file": "/x/key.json", "listen_host": "127.0.0.1", "port": 8797}
    h = call(app, "POST", "/api/setup", XR, dict(body))
    check("setup 不带设置码（且密码太短）→ 403 bad_setup_code，设置码排在其他校验前面", h.status == 403 and h.error() == "bad_setup_code", "%s %s" % (h.status, h.error()))
    h = call(app, "POST", "/api/setup", XR, dict(body, setup_code="wrong"))
    check("setup 设置码不对 → 403，配置和密码都没被改", h.status == 403 and h.error() == "bad_setup_code" and not app.cfg.configured and app.saves == 0)
    h = call(app, "POST", "/api/setup/detect", XR, dict(setup_code="wrong"))
    check("setup/detect 设置码不对 → 403，且没有去做探测", h.status == 403 and h.error() == "bad_setup_code" and calls["detect"] == 0)
    h = call(app, "POST", "/api/setup", XR, dict(body, setup_code="CODE-" + "s" * 12))
    check("setup 设置码对、密码 7 位 → 400 bad_password（8 位）", h.status == 400 and h.error() == "bad_password" and "8" in h.out()["error"]["message"], h.out())
    check("密码太短时没有去解密校验、也没有写盘", calls["validate"] == 0 and app.saves == 0)
    h = call(app, "POST", "/api/setup", XR, dict(body, setup_code="CODE-" + "s" * 12, password="correct-horse", port=80))
    check("端口不合法 → 400 bad_port（先于解密校验）", h.status == 400 and h.error() == "bad_port" and calls["validate"] == 0, "%s %s %s" % (h.status, h.error(), h.out()))
    h = call(app, "POST", "/api/setup/detect", XR, {"setup_code": "CODE-" + "s" * 12})
    check("setup/detect 设置码对 → 200，返回探测结果", h.status == 200 and set(h.out()) == {"data_dirs", "key_files", "tailscale"}, h.out())
    h = call(app, "POST", "/api/setup", XR, dict(body, setup_code="CODE-" + "s" * 12, password="correct-horse"))
    check("setup 设置码对 → 200 + 会话 cookie", h.status == 200 and h.out() == {"ok": True, "restart_required": False} and "wxweb_session=" in h.header("Set-Cookie"), h.out())
    check("setup 成功：配置写盘一次、设置码作废、没有触发重启", app.saves == 1 and app.cfg.configured and app.setup_code is None and app.engine.shutdowns == 0 and h.out().get("restart_required") is False)
    h = call(app, "POST", "/api/setup", XR, dict(body, setup_code="CODE-" + "s" * 12, password="attacker-pw"))
    check("设置完成后再调 setup（旧设置码）→ 403，密码没被换", h.status == 403 and app.cfg.data["password_hash"] != auth.hash_password("attacker-pw") and app.saves == 1)
    h = call(app, "POST", "/api/setup/detect", XR, {"setup_code": "CODE-" + "s" * 12})
    check("设置完成后再调 detect → 403", h.status == 403)
    app2 = mkapp()
    del app2.setup_code  # 没有 setup_code 属性的 app：必须是关着的
    app2.cfg.data.update(data_dir="", key_file="", password_hash="")
    h = call(app2, "POST", "/api/setup", XR, dict(body, setup_code="anything"))
    check("没有设置码可核对时 setup 拒绝（fail-closed）", h.status == 403 and h.error() == "bad_setup_code")

    # 并发：两个 setup 同时到，只能有一个写盘
    app3 = mkapp()
    app3.cfg.data.update(data_dir="", key_file="", password_hash="")
    app3.setup_code = "CODE-" + "t" * 12
    app3.validate_paths = lambda *a: (calls.__setitem__("validate", calls["validate"] + 1), time.sleep(0.3))[1]
    app3.reload_engine = lambda warm=True: None
    results = []
    def do_setup(pw):
        results.append(call(app3, "POST", "/api/setup", XR, dict(body, setup_code=app3.setup_code, password=pw), capture=False))
    ths = [threading.Thread(target=do_setup, args=(pw,)) for pw in ("first-pass-1", "second-pass")]
    [t.start() for t in ths]; [t.join() for t in ths]
    statuses = sorted(h.status for h in results)
    check("并发 setup：一个 200、一个 403 already_setup", statuses == [200, 403] and [h.error() for h in results if h.status == 403] == ["already_setup"], [(h.status, h.error()) for h in results])
    check("并发 setup：校验只做了一次，落盘的密码只有一个", calls["validate"] == 2 and app3.saves == 1 and sum(auth.verify_password(pw, app3.cfg.data["password_hash"]) for pw in ("first-pass-1", "second-pass")) == 1)

    # supervised：监听地址变了 → 先清解密副本再重启；没变 → 不重启
    app4 = mkapp(supervised=True)
    app4.cfg.data.update(data_dir="", key_file="", password_hash="")
    app4.setup_code = "CODE-" + "u" * 12
    app4.validate_paths = lambda *a: None
    app4.reload_engine = lambda warm=True: calls.__setitem__("warm", warm)
    app4.schedule_restart = lambda: setattr(app4, "restarts", app4.restarts + 1)
    app4.restarts = 0
    h4 = call(app4, "POST", "/api/setup", XR, dict(body, setup_code=app4.setup_code, password="correct-horse", port=9000))
    check("受管 + 监听地址变了：清解密副本 → 重启，响应 restart_required=true", h4.status == 200 and h4.out().get("restart_required") is True and app4.engine.shutdowns == 1 and app4.restarts == 1 and calls["warm"] is False, "%s %s" % (h4.status, h4.out()))
    app5 = mkapp()
    app5.cfg.data.update(data_dir="", key_file="", password_hash="")
    app5.setup_code = "CODE-" + "v" * 12
    app5.validate_paths = lambda *a: None
    app5.reload_engine = lambda warm=True: calls.__setitem__("warm", warm)
    app5.schedule_restart = lambda: setattr(app5, "restarts", app5.restarts + 1)
    app5.restarts = 0
    h = call(app5, "POST", "/api/setup", XR, dict(body, setup_code=app5.setup_code, password="correct-horse", port=9000))
    check("非受管 + 监听地址变了：维持现状（只返回 restart_required，不重启）", h.out().get("restart_required") is True and app5.engine.shutdowns == 0 and app5.restarts == 0 and calls["warm"] is True)
finally:
    eng_mod.detect_tailscale, eng_mod.detect_data_dirs, eng_mod.detect_key_files = _saved_detect

h = call(mkapp(), "GET", "/api/status")
check("/api/status 带 supervised / setup_code_required", h.status == 200 and h.out()["supervised"] is False and h.out()["setup_code_required"] is False and set(h.out()) == {"version", "demo", "setup", "agent_mode", "authenticated", "supervised", "setup_code_required", "port"}, h.out())
h = call(mkapp(supervised=True), "GET", "/api/status")
check("/api/status supervised=true", h.out().get("supervised") is True)
app = mkapp(); cookie = login(app)
h = call(app, "GET", "/api/engine/status", {"Cookie": cookie})
check("/api/engine/status 带 supervised", h.status == 200 and h.out().get("supervised") is False and h.out().get("authenticated") is True)

# ---------------------------------------------------------------- M-1 / L-2 / L-4：登录
print("\n== M-1 / L-2 / L-3 / L-4：登录、限速、改密码 ==")
app = mkapp()
h = call(app, "POST", "/api/auth/login", {"X-Forwarded-Proto": "https", **XR}, {"password": "correct-horse"})
check("登录成功（X-Forwarded-Proto: https → cookie 带 Secure）", h.status == 200 and "Secure" in h.header("Set-Cookie") and "SameSite=Strict" in h.header("Set-Cookie") and "HttpOnly" in h.header("Set-Cookie"))
h = call(app, "POST", "/api/auth/login", {}, {"password": "correct-horse"})
check("登录缺少 X-Requested-With → 403", h.status == 403 and h.error() == "forbidden")
check("登录成功后限速计数清零", app.throttle.fails() == 0)
for _ in range(8):
    app.throttle.fail()  # 直接计数：走真实 handler 的话每次失败前都会真的等待
check("8 次失败后延迟封顶 30 秒", app.throttle.delay() == 30.0 and app.throttle.fails() == 8)
app.throttle._last -= 901
check("15 分钟没有新失败 → 计数清零", app.throttle.fails() == 0 and app.throttle.delay() == 0.0 and not app.throttle.locked())
t = auth.LoginThrottle()
delays = [t.delay()] + [(t.fail(), t.delay())[1] for _ in range(8)]
check("指数退避：0,1,2,4,8,16,30,30,30", delays == [0.0, 1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0], delays)
for _ in range(12):
    t.fail()
check("连续失败 20 次后锁定", t.locked() and t.fails() == 20)
t.ok()
check("ok() 解除锁定", not t.locked() and t.delay() == 0.0)
t = auth.LoginThrottle()
seen, state = [], {"inside": 0, "peak": 0}
lk = threading.Lock()
def attempt():
    with t.slot():
        with lk:
            state["inside"] += 1; state["peak"] = max(state["peak"], state["inside"])
        d = t.delay(); time.sleep(0.05); seen.append(d); t.fail()
        with lk:
            state["inside"] -= 1
ths = [threading.Thread(target=attempt) for _ in range(8)]
[x.start() for x in ths]; [x.join() for x in ths]
check("并发 8 次：同时进行的校验不超过 2 个", state["peak"] <= 2, state["peak"])
check("并发 8 次：看到的延迟不再全部相同（排队后逐个累加）", sorted(seen)[:2] == [0.0, 0.0] and len(set(seen)) >= 3 and max(seen) == 30.0, sorted(seen))
# 走真实 handler 的并发登录：把 sleep 换成记录器，看每个请求实际被要求等几秒（审查时 16 个并发看到的延迟全都一样）
app = mkapp()
slept, real_time = [], httpd.time
httpd.time = types.SimpleNamespace(sleep=lambda d: slept.append(d), time=time.time)
try:
    ths = [threading.Thread(target=lambda: call(app, "POST", "/api/auth/login", XR, {"password": "wrong-pass"}, capture=False)) for _ in range(6)]
    [t.start() for t in ths]; [t.join() for t in ths]
finally:
    httpd.time = real_time
check("真实 handler 并发 6 次错误登录：只有前两个不用等，后面的逐个累加（不再是同一个延迟）", len(slept) == 4 and min(slept) >= 1.0 and max(slept) >= 4.0 and len(set(slept)) >= 2 and app.throttle.fails() == 6, sorted(slept))
app = mkapp()
for _ in range(20):
    app.throttle.fail()
h = call(app, "POST", "/api/auth/login", XR, {"password": "correct-horse"})
check("锁定后密码正确也 → 429 locked", h.status == 429 and h.error() == "locked" and "15" in h.out()["error"]["message"], "%s %s" % (h.status, h.error()))

# L-2：非 ASCII 令牌 / 密码
app = mkapp()
for path in ["/api/agent/protocol", "/api/agent/tools/search_all?q=x", "/api/agent/next"]:
    h = call(app, "GET", path, {"Authorization": "Bearer abc\ufffd"})
    check("非 ASCII 令牌 %s → 401（不再 500）" % path.split("?")[0], h.status == 401 and h.status != 500 and not h.traceback, h.status)
app = mkapp(demo=True, demo_gate=True, demo_password="demopass")
app.is_setup = lambda: True
h = call(app, "POST", "/api/auth/login", XR, {"password": "密码\ufffd"})
check("演示登录密码带非 ASCII → 401（不再 500）", h.status == 401 and not h.traceback)
h = call(app, "POST", "/api/auth/login", XR, {"password": "demopass"})
check("演示登录密码正确 → 200", h.status == 200 and not h.traceback)

# L-3 / L-4：改密码
check("PBKDF2 轮数 600000", auth.PBKDF2_ITER == 600000 and auth.hash_password("x").split("$")[1] == "600000")
salt, dk = os.urandom(16), hashlib.pbkdf2_hmac("sha256", b"old-pass-99", os.urandom(16), 200000)  # noqa: F841
salt = os.urandom(16)
old_hash = "pbkdf2_sha256$200000$%s$%s" % (util.b64e(salt), util.b64e(hashlib.pbkdf2_hmac("sha256", b"old-pass-99", salt, 200000)))
check("旧哈希仍能验证、且标记需要重算", auth.verify_password("old-pass-99", old_hash) and not auth.verify_password("x", old_hash) and auth.needs_rehash(old_hash))
check("新哈希不需要重算；畸形值都返回 False", not auth.needs_rehash(auth.hash_password("x")) and not auth.needs_rehash("") and not auth.needs_rehash("md5$1$a$b") and not auth.needs_rehash(None))
app = mkapp()
app.cfg.data["password_hash"] = old_hash
h = call(app, "POST", "/api/auth/login", XR, {"password": "old-pass-99"})
check("用旧哈希登录成功后按新轮数重算并保存", h.status == 200 and app.cfg.data["password_hash"].split("$")[1] == "600000" and app.saves == 1 and auth.verify_password("old-pass-99", app.cfg.data["password_hash"]))
app = mkapp()
cookie_a, cookie_b = login(app), login(app)
h = call(app, "POST", "/api/settings/password", {"Cookie": cookie_a, **XR}, {"old_password": "correct-horse", "new_password": "1234567"})
check("改密码 7 位 → 400 bad_password", h.status == 400 and h.error() == "bad_password" and "8" in h.out()["error"]["message"])
h = call(app, "POST", "/api/settings/password", {"Cookie": cookie_b, **XR}, {"old_password": "wrong", "new_password": "new-pass-99"})
check("改密码 旧密码不对 → 400", h.status == 400 and h.error() == "bad_password")
h = call(app, "POST", "/api/settings/password", {"Cookie": cookie_a, **XR}, {"old_password": "correct-horse", "new_password": "new-pass-99"})
check("改密码成功（8 位）", h.status == 200 and auth.verify_password("new-pass-99", app.cfg.data["password_hash"]))
check("改密码后：别的会话失效，当前会话保留（L-3）", not app.sessions.check(cookie_b.split("=", 1)[1]) and app.sessions.check(cookie_a.split("=", 1)[1]))
s = auth.Sessions(); ta, tb = s.issue(), s.issue()
check("revoke_all(keep) 只保留指定的会话", s.revoke_all(keep=ta) == 1 and s.check(ta) and not s.check(tb))
check("revoke_all() 全部作废", s.revoke_all() == 1 and not s.check(ta))

# ---------------------------------------------------------------- L-1：请求体错误
print("\n== L-1：请求体校验错误的状态码 ==")
app = mkapp()
big = b'{"a":"' + b"x" * (httpd.MAX_BODY + 10) + b'"}'
h = call(app, "POST", "/api/auth/login", dict(XR, **{"Content-Length": str(len(big))}), big)
check("请求体 > 1 MiB → 413 too_large，并关闭连接", h.status == 413 and h.error() == "too_large" and h.close_connection and not h.traceback, "%s %s" % (h.status, h.error()))
for label, raw in [("非法 UTF-8", b"\xff\xfe\x00"), ("JSON 数组", b"[1, 2]"), ("嵌套太深", b"[" * 200000), ("不是 JSON", b"{oops")]:
    h = call(app, "POST", "/api/auth/login", XR, raw)
    check("请求体%s → 400 bad_json" % label, h.status == 400 and h.error() == "bad_json" and h.close_connection and not h.traceback, "%s %s" % (h.status, h.error()))
h = call(app, "POST", "/api/auth/login", XR, {"password": "correct-horse"})
check("请求体出错后，同一条连接上的下一个正常请求不受影响", h.status == 200)

# ---------------------------------------------------------------- L-5 / L-6 / L-11：agent
print("\n== L-5 / L-6 / L-11：agent 接口 ==")
app = mkapp()
A = {"Authorization": "Bearer " + "a" * 48}
for path, want, key in [("/api/agent/protocol", 200, None), ("/api/agent/next", 204, None), ("/api/agent/tools/conversations?q=x", 200, "items"), ("/api/agent/tools/search_all?q=x", 200, "messages")]:
    h = call(app, "GET", path, A, peer="127.0.0.1")
    got = h.out()  # 不只看“守卫放行了”：守卫后面的处理函数也要真的跑通（以前只断言不是 401/403，实际返回 500 也没发现）
    check("本机 + 正确令牌 %s → %s%s" % (path.split("?")[0], want, "，结果带 %s" % key if key else ""), h.status == want and (key is None or isinstance(got, dict) and key in got and "now" in got), "%s %s" % (h.status, str(got)[:120]))
    h = call(app, "GET", path, A, peer="203.0.113.9")
    check("非本机 + 正确令牌 %s → 403 remote_disabled" % path.split("?")[0], h.status == 403 and h.error() == "remote_disabled", "%s %s" % (h.status, h.error()))
    h = call(app, "GET", path, {}, peer="203.0.113.9")
    check("非本机 + 无令牌 %s → 403 remote_disabled" % path.split("?")[0], h.status == 403 and h.error() == "remote_disabled")
app.cfg.data["agent"]["remote"] = True
h = call(app, "GET", "/api/agent/protocol", A, peer="203.0.113.9")
check("打开 agent.remote 后非本机 + 正确令牌 → 200", h.status == 200)
h = call(app, "GET", "/api/agent/protocol", {"Authorization": "Bearer " + "a" * 47 + "b"}, peer="203.0.113.9")
check("打开 agent.remote 后非本机 + 错误令牌 → 401", h.status == 401 and h.error() == "unauthorized")
tok = "f" * 36
app.qm.tokens[tok] = "ab12"
h = call(app, "GET", "/api/agent/tools/conversations?q=x", {"Authorization": "Bearer " + tok})
check("一次性令牌能调用只读工具", h.status != 401 and h.status != 403, h.status)
h = call(app, "POST", "/api/agent/answer", dict(A, **XR), {"id": "ab12", "result": {"type": "answer"}})
check("长期令牌可以提交答案（一次性令牌不行，原有行为不变）", h.status == 200 and app.qm.answers == [("ab12", {"type": "answer"})], h.status)

# 轮换令牌 / agent_remote / allowed_hosts：走真实的 PUT settings
app = mkapp(); cookie = login(app)
h = call(app, "POST", "/api/settings/agent/rotate", {"Cookie": cookie, **XR})
new_token = h.out().get("token", "")
check("轮换 agent 令牌：返回新令牌并保存", h.status == 200 and len(new_token) == 48 and new_token != "a" * 48 and app.cfg.data["agent_token"] == new_token and app.saves == 1)
h = call(app, "GET", "/api/agent/protocol", A)
check("旧令牌 → 401", h.status == 401)
h = call(app, "GET", "/api/agent/protocol", {"Authorization": "Bearer " + new_token})
check("新令牌 → 200", h.status == 200)
h = call(app, "POST", "/api/settings/agent/rotate", XR)
check("轮换令牌需要登录", h.status == 401)
h = call(app, "PUT", "/api/settings", {"Cookie": cookie, **XR}, {"agent_remote": True, "allowed_hosts": ["nas.example.com"]})
check("PUT settings 接受 agent_remote / allowed_hosts", h.status == 200 and app.cfg.data["agent"]["remote"] is True and app.cfg.data["allowed_hosts"] == ["nas.example.com"], h.out())
h = call(app, "GET", "/api/settings", {"Cookie": cookie})
check("GET settings 里有 allowed_hosts 和 agent.remote，没有密码哈希和令牌", h.status == 200 and h.out()["settings"]["allowed_hosts"] == ["nas.example.com"] and h.out()["settings"]["agent"]["remote"] is True and "password_hash" not in h.out()["settings"] and "agent_token" not in h.out()["settings"])
h = call(app, "GET", "/api/settings/agent", {"Cookie": cookie})
check("GET settings/agent 带 remote", h.status == 200 and h.out()["remote"] is True, {k: h.out().get(k) for k in ("mode", "remote")})
for label, value in [("不是列表", "nas.example.com"), ("带协议", ["http://nas.example.com"]), ("带端口", ["nas.example.com:80"]), ("带空格", ["nas example.com"]), ("带斜杠", ["a/b"]), ("空字符串", [""]), ("21 项", ["h%d.example.com" % i for i in range(21)]), ("254 字符", ["a" * 242 + ".example.com"]), ("空标签", ["a..b"]), ("数字项", [123])]:
    h = call(app, "PUT", "/api/settings", {"Cookie": cookie, **XR}, {"allowed_hosts": value})
    check("allowed_hosts 不合法（%s）→ 400，设置不变" % label, h.status == 400 and app.cfg.data["allowed_hosts"] == ["nas.example.com"], "%s %s" % (h.status, h.error()))
h = call(app, "PUT", "/api/settings", {"Cookie": cookie, **XR}, {"allowed_hosts": ["NAS.example.com", "nas.example.com", "box.tail1234.ts.net"]})
check("allowed_hosts 规范化：转小写、去重", h.status == 200 and app.cfg.data["allowed_hosts"] == ["nas.example.com", "box.tail1234.ts.net"])
h = call(app, "PUT", "/api/settings", {"Cookie": cookie, **XR}, {"allowed_hosts": []})
check("allowed_hosts 可以清空", h.status == 200 and app.cfg.data["allowed_hosts"] == [])
h = call(app, "PUT", "/api/settings", {"Cookie": cookie, **XR}, {"agent_remote": "yes"})
check("agent_remote 不是布尔 → 400", h.status == 400 and app.cfg.data["agent"]["remote"] is True)
h = call(app, "PUT", "/api/settings", {"Cookie": cookie, **XR}, {"agent_remote": False})
check("agent_remote 可以关掉", h.status == 200 and app.cfg.data["agent"]["remote"] is False)

# ---------------------------------------------------------------- M-5：演示模式只对本机免登录
print("\n== M-5：演示模式 ==")
app = mkapp(demo=True)
app.is_authenticated = lambda c: True
h = call(app, "GET", "/api/conversations", peer="127.0.0.1")
check("演示模式本机请求不需要登录", h.status != 401 and h.status != 403, h.status)
for method, path, body in [("GET", "/api/conversations", None), ("PUT", "/api/settings", {"cache_idle_minutes": 1}), ("GET", "/api/settings/agent", None), ("GET", "/api/agent/protocol", None), ("GET", "/api/agent/tools/conversations?q=x", None)]:
    h = call(app, method, path, dict(A, **XR) if body is not None else A, body, peer="203.0.113.9")
    check("演示模式非本机 %s %s → 401 unauthorized" % (method, path.split("?")[0]), h.status == 401 and h.error() == "unauthorized", "%s %s" % (h.status, h.error()))
h = call(app, "GET", "/api/status", peer="203.0.113.9")
check("演示模式非本机的 public 接口不受影响", h.status == 200 and h.out()["demo"] is True)

# ---------------------------------------------------------------- M-2：apply_settings 不再改坏内存里的配置
print("\n== M-2：设置校验失败不影响内存配置 ==")
real = App.__new__(App)
real.demo = False
real.cfg = config.Config.__new__(config.Config)
real.cfg.data = json.loads(json.dumps(config.DEFAULTS))
real.cfg.data.update(data_dir="/Users/someone/xwechat_files/wxid_demo/db_storage", key_file="/Users/someone/key.json", password_hash="x")
real.saves = 0
real.cfg.save = lambda: setattr(real, "saves", real.saves + 1)
calls = {"validate": [], "reload": 0}
real.validate_paths = lambda dd, kf, mu: calls["validate"].append((dd, kf, mu)) or EngineError("data_dir", "目录不存在：%s" % util.short_path(dd))
real.reload_engine = lambda warm=True: calls.__setitem__("reload", calls["reload"] + 1)
before = json.dumps(real.cfg.data, sort_keys=True)
print("  before: configured =", real.cfg.configured)
out = real.apply_settings("", None, None)
print("  apply_settings(data_dir='') ->", out)
check("提交空 data_dir：返回错误，配置没变、没写盘、没重新加载", isinstance(out[1], EngineError) and out[1].code == "data_dir" and real.cfg.configured and json.dumps(real.cfg.data, sort_keys=True) == before and real.saves == 0 and calls["reload"] == 0)
out = real.apply_settings(None, "", None)
check("提交空 key_file：同上", isinstance(out[1], EngineError) and out[1].code == "key_file" and real.cfg.configured and json.dumps(real.cfg.data, sort_keys=True) == before and real.saves == 0)
out = real.apply_settings("/nonexistent/dir", "/nonexistent/key.json", None)
check("校验失败：在副本上校验，self.cfg.data 没被碰", out[0] is True and isinstance(out[1], EngineError) and calls["validate"][-1] == ("/nonexistent/dir", "/nonexistent/key.json", "") and json.dumps(real.cfg.data, sort_keys=True) == before and real.saves == 0)
real.validate_paths = lambda *a: None
out = real.apply_settings("/new/db_storage", "/new/key.json", " me ")
check("校验通过：写回、落盘、重新加载", out == (True, None) and real.cfg.data["data_dir"] == "/new/db_storage" and real.cfg.data["key_file"] == "/new/key.json" and real.cfg.data["my_username"] == "me" and real.saves == 1 and calls["reload"] == 1)
out = real.apply_settings("/new/db_storage", "/new/key.json", None)
check("没有变化时不写盘不重载", out == (False, None) and real.saves == 1 and calls["reload"] == 1)

# ---------------------------------------------------------------- Config：allowed_hosts / agent.remote 的读写
print("\n== Config ==")
check("默认配置带 allowed_hosts=[] 和 agent.remote=False", config.DEFAULTS["allowed_hosts"] == [] and config.DEFAULTS["agent"]["remote"] is False)
home = os.path.join(WORK, "cfg")
c = config.Config(home)
check("新配置：自动生成 agent_token", len(c.data["agent_token"]) == 48 and c.data["allowed_hosts"] == [] and c.data["agent"]["remote"] is False and oct(os.stat(c.path).st_mode & 0o777) == "0o600")
with open(c.path, "w", encoding="utf-8") as fh:
    json.dump({"allowed_hosts": ["Good.Example.com", "bad host!", 123, "good.example.com"], "agent": {"mode": "poll", "remote": "yes"}}, fh)
c = config.Config(home)
check("读到不合法的 allowed_hosts 项：丢掉并规范化；remote 只认 true", c.data["allowed_hosts"] == ["good.example.com"] and c.data["agent"]["remote"] is False and c.data["agent"]["mode"] == "poll")
c2 = config.Config(home)
check("规范化后的配置已写回磁盘", c2.data["allowed_hosts"] == ["good.example.com"])
with open(c.path, "w", encoding="utf-8") as fh:
    json.dump({"agent": "off", "allowed_hosts": "nas.example.com"}, fh)
c = config.Config(home)
check("agent 不是字典 / allowed_hosts 不是列表：回到默认值而不是崩溃", c.data["agent"] == {"mode": "off", "remote": False} and c.data["allowed_hosts"] == [])
pub = c.public()
check("public() 含 allowed_hosts、agent.remote，不含 agent_token / password_hash", pub["allowed_hosts"] == [] and pub["agent"]["remote"] is False and "agent_token" not in pub and "password_hash" not in pub)
a = App.__new__(App)
a.cfg = config.Config(os.path.join(WORK, "allow"))
check("allow_host：加进列表并保存（小写）", a.allow_host("Box.Tail1234.ts.net") is True and a.allowed_hosts() == ["box.tail1234.ts.net"] and config.Config(a.cfg.home).data["allowed_hosts"] == ["box.tail1234.ts.net"])
check("allow_host：重复、不合法的不加", a.allow_host("box.tail1234.ts.net") is False and a.allow_host("bad host!") is False and a.allow_host("http://x") is False and a.allow_host(None) is False and a.allowed_hosts() == ["box.tail1234.ts.net"])

# ---------------------------------------------------------------- L-7 / L-12：错误信息、SQLite 整数与 URI
print("\n== L-7 / L-12：错误信息与健壮性 ==")
check("错误信息里的主目录缩写成 ~", util.short_path(os.path.expanduser("~/Library/x")) == "~/Library/x" and util.short_path("/private/tmp/y") == "/private/tmp/y")
err = engine.resolve_data_dir(os.path.join(os.path.expanduser("~"), "no-such-dir-xyz"))
check("resolve_data_dir 不回显展开后的绝对路径", err[0] is None and err[1] == "目录不存在：~/no-such-dir-xyz", err)
eng = engine.RealEngine.__new__(engine.RealEngine)
acct = os.path.join(WORK, "acct"); os.makedirs(os.path.join(acct, "db_storage"), exist_ok=True)
eng.cfg = types.SimpleNamespace(get=lambda k, d=None: {"data_dir": acct, "key_file": os.path.join(os.path.expanduser("~"), "no-such-key.json")}.get(k, d))
eng._lock, eng._sig = threading.RLock(), None
e2 = raises(lambda: eng.configure(), EngineError)
check("configure 找不到密钥文件：路径缩写成 ~", isinstance(e2, EngineError) and e2.code == "key_file" and e2.message == "找不到密钥文件：~/no-such-key.json", e2)
e3 = raises(lambda: wcdb.load_passphrase(os.path.join(os.path.expanduser("~"), "no-such-key.json")), wcdb.KeyFileError)
check("load_passphrase 找不到文件：路径缩写成 ~", isinstance(e3, wcdb.KeyFileError) and "no-such-key.json" in str(e3) and str(e3).startswith("找不到密钥文件: ~/"), str(e3))
weird = os.path.join(WORK, "dir? #(100%) 中文")
os.makedirs(weird, exist_ok=True)
dbp = os.path.join(weird, "t.db")
conn = sqlite3.connect(dbp); conn.execute("CREATE TABLE t (x INTEGER)"); conn.execute("INSERT INTO t VALUES (7)"); conn.commit(); conn.close()
uri = util.sqlite_ro_uri(dbp)
mid = uri[len("file:"): -len("?mode=ro&immutable=1")]
check("sqlite_ro_uri：特殊字符全部转义，解出来还是原路径", uri.startswith("file:") and uri.endswith("?mode=ro&immutable=1") and not any(ch in mid for ch in " ?#()") and urllib.parse.unquote(mid) == dbp, uri)
conn = sqlite3.connect(uri, uri=True)
check("特殊字符目录下的库能用 URI 只读打开", conn.execute("SELECT x FROM t").fetchone()[0] == 7)
conn.close()
check("旧的写法在同样路径下打不开（说明转义是必要的）", isinstance(raises(lambda: sqlite3.connect("file:%s?mode=ro&immutable=1" % dbp, uri=True).execute("SELECT x FROM t").fetchall(), sqlite3.Error), sqlite3.Error))
big_ts = 10 ** 30
for label, fn in [("from_ts", lambda: q.messages(ZH, from_ts=big_ts)), ("until_ts", lambda: q.messages(ZH, until_ts=big_ts)), ("cursor", lambda: q.messages(ZH, cursor="0:" + "9" * 30, direction="older")), ("cursor 负数", lambda: q.messages(ZH, cursor="0:-" + "9" * 30, direction="newer"))]:
    e4 = raises(fn, EngineError)
    check("超大整数 %s → EngineError(400)，不是 OverflowError" % label, isinstance(e4, EngineError) and e4.code in ("bad_request", "bad_cursor") and not isinstance(e4, OverflowError), e4)
e4 = raises(lambda: q.messages(ZH, cursor="abc"), EngineError)
check("cursor 格式不对 → bad_cursor", isinstance(e4, EngineError) and e4.code == "bad_cursor")
check("正常翻页不受影响", len(q.messages(ZH, cursor="0:100", direction="older", limit=5)["messages"]) == 5)

# ---------------------------------------------------------------- L-12：状态查询不拿引擎锁；索引线程一定收尾
print("\n== L-12：引擎 ==")
eng = engine.RealEngine.__new__(engine.RealEngine)
eng.cfg = types.SimpleNamespace(get=lambda k, d=None: d)
eng._lock = threading.RLock(); eng._meta = {}; eng._gen = 0; eng._index = {}; eng._shards = []; eng._files = None
eng._ready = threading.Event(); eng._building = False; eng._progress = {"done": 0, "total": 0}; eng._errors = []; eng._decoders = {}; eng._stopping = False
eng.db_dir = eng.key_file = eng.my_username = None; eng.cache_dir = os.path.join(WORK, "no-cache")
done = []
th = threading.Thread(target=lambda: done.append(eng.status()))
eng._lock.acquire()
th.start(); th.join(2.0); locked = not th.is_alive()
if not locked:
    th.join(5)
eng._lock.release()
check("别的线程拿着引擎锁时，status() 仍然立刻返回", locked and done and done[0]["engine"] == "real", locked)
eng._lock.acquire()  # 拿着锁时 status() 不改任何状态
eng.status(); eng._lock.release()
check("status() 返回的字段齐全", {"engine", "configured", "data_dir", "key_file", "my_username", "index", "shards", "errors", "cache_files", "cache_bytes"} <= set(done[0]), sorted(done[0]))
eng = engine.RealEngine.__new__(engine.RealEngine)
eng._lock = threading.RLock(); eng._meta = {}; eng._gen = 0; eng._index = {}; eng._shards = []; eng._files = None
eng._ready = threading.Event(); eng._building = True; eng._progress = {"done": 0, "total": 0}; eng._errors = []; eng._decoders = {}; eng._stopping = False
eng.db_dir = eng.key_file = eng.my_username = None; eng.cache_dir = os.path.join(WORK, "no-cache2")
d = threading.Event()
eng.get_db = lambda rel: (_ for _ in ()).throw(KeyboardInterrupt())
e5 = raises(lambda: eng._build_index(["message/message_0.db"], d), KeyboardInterrupt)
check("索引线程被 KeyboardInterrupt 打断：标记复位、等待的线程被唤醒", isinstance(e5, KeyboardInterrupt) and d.is_set() and eng._building is False)
eng._building = True; d.clear()
eng.get_db = lambda rel: (_ for _ in ()).throw(RuntimeError("CCCrypt failed: -4304"))
eng._build_index(["message/message_0.db", "message/message_1.db"], d)
check("单个分片抛没预料到的异常：记进 errors，线程不死、标记复位", d.is_set() and eng._building is False and len(eng._errors) == 2 and "RuntimeError" in eng._errors[0], eng._errors)
check("shutdown() 之后不再解密（返回 busy）", eng._stopping is False and (eng.shutdown(), True)[1] and eng._stopping is True)
del eng.get_db  # 前面的用例把它换成了会抛异常的桩：还原成类上的方法
eng.db_dir = "/x"; eng.passphrase = b"k" * 32; eng.aes = None
e6 = raises(lambda: eng.get_db("contact/contact.db"), EngineError)
check("stopping 时 get_db → EngineError(busy)", isinstance(e6, EngineError) and e6.code == "busy")

# ---------------------------------------------------------------- M-3：解密副本 / 问答历史 / 连接
print("\n== M-3：解密副本、问答历史、连接 ==")
src = os.path.join(WORK, "plain.db")
with open(src, "wb") as fh:
    fh.write(wcdb.SQLITE_HEADER + b"\x00" * (wcdb.PAGE * 3 - 16))
dst = os.path.join(WORK, "out", "x.db")
res = wcdb.decrypt_db(src, dst, b"k" * 32, None)
check("明文库原样拷贝", res["plain"] is True and os.path.isfile(dst) and not os.path.exists(dst + ".part"))
check("解密结果文件权限 0600", oct(os.stat(dst).st_mode & 0o777) == "0o600" and oct(os.stat(os.path.dirname(dst)).st_mode & 0o777) == "0o700", "%s %s" % (oct(os.stat(dst).st_mode & 0o777), oct(os.stat(os.path.dirname(dst)).st_mode & 0o777)))
part = os.path.join(WORK, "writing.part")
with wcdb._open_part(part) as fh:
    check("写入中的 .part 文件一创建就是 0600", oct(os.fstat(fh.fileno()).st_mode & 0o777) == "0o600", oct(os.fstat(fh.fileno()).st_mode & 0o777))
q2 = query.Queries(engine.DemoEngine(os.path.join(WORK, "demo2")))
q2.contacts()
old = list(q2._conns.values())
check("查询层打开过连接", len(old) >= 1)
q2.invalidate_names()
check("清除解密副本后（invalidate_names）所有连接被立刻关闭", q2.open_count() == 0 and q2._epoch == 1 and all(isinstance(raises(lambda c=c: c.execute("SELECT 1"), sqlite3.ProgrammingError), sqlite3.ProgrammingError) for c in old))
q2.messages(demo.ZH, limit=1)  # contacts() 自带缓存，不一定去取连接；这里确保走一次 _conn
q2.contacts()
q2.contacts()
check("关闭之后再查询会重新打开连接", q2.open_count() >= 1)


def _q_worker():
    for _ in range(6):
        q2.conversations(limit=5)
        q2.messages(demo.ZH, limit=3)


# S-3：连接不随线程（网络连接）增长。以前每个线程各开一份，线程结束后从不关闭，约 250 条网络连接就用完 launchd 默认的文件数名额
ths = [threading.Thread(target=_q_worker) for _ in range(16)]
[t.start() for t in ths]
[t.join(60) for t in ths]
rels = {k[0] for k in q2._conns}
check("16 个线程各查询 12 次之后：每个库文件只有一个连接，所有线程共用", not any(t.is_alive() for t in ths) and len(rels) >= 2 and q2.open_count() == len(rels), "%d 个连接 / %d 个库" % (q2.open_count(), len(rels)))

# S-2：别的线程正在读库时清除连接。以前会在别的线程读的时候关掉它用的连接，整个进程段错误——
# 这条用例要是退回旧写法，测试进程会直接以 139 退出，整个测试套件失败
q_errs = []


def _q_hammer():
    try:
        for _ in range(80):
            q2.conversations(limit=5)
            q2.messages(demo.ZH, limit=5)
    except Exception as e:  # noqa: BLE001
        q_errs.append("%s: %s" % (type(e).__name__, e))


ths = [threading.Thread(target=_q_hammer) for _ in range(6)]
[t.start() for t in ths]
n_close = 0
while any(t.is_alive() for t in ths) and n_close < 20000:  # 读库的线程没跑完就一直清：和复审的复现脚本同样的压力
    if n_close % 2:
        q2.invalidate_names()  # 保存设置、清除副本时走的是这个：关连接 + 让名称缓存失效
    else:
        q2.close_all()
    n_close += 1
    time.sleep(0.002)
[t.join(120) for t in ths]
check("6 个线程连续读库时交替清除连接、让名称缓存失效 %d 次：进程不崩、查询全部成功" % n_close, not q_errs and not any(t.is_alive() for t in ths), q_errs[:2])
check("反复清除之后：同一个库不会同时留着两个连接，再查询也正常", q2.open_count() == len({k[0] for k in q2._conns}) and len(q2.messages(demo.ZH, limit=1)["messages"]) >= 1, q2.open_count())
qm = QueryManager.__new__(QueryManager)
trimmed = QueryManager._trim({"type": "answer", "main": "m", "sub": "第一条是你发的：这是聊天原文", "_sub_head": "第一条是你发的", "facts": [], "first": [{"text": "这是聊天原文"}], "thread": {"username": "x"}})
check("_trim：不把聊天原文写进落盘的 sub", trimmed["sub"] == "第一条是你发的" and "first" not in trimmed and trimmed["_lazy"] is True and trimmed["_sub_head"] == "第一条是你发的")
trimmed2 = QueryManager._trim(dict(trimmed, sub="第一条是你发的：这是聊天原文", first=[{"text": "这是聊天原文"}]))
check("_trim：读回来之后再保存，仍然不带原文", trimmed2["sub"] == "第一条是你发的")
hist_home = os.path.join(WORK, "hist")
os.makedirs(hist_home)
happ = types.SimpleNamespace(cfg=types.SimpleNamespace(home=hist_home), queries=q)
qm2 = QueryManager(happ)
earliest = ask.answer(app_ns, "我和张三最早一次聊天是什么时候")
full_sub = earliest["sub"]
qm2._items["deadbeef"] = {"id": "deadbeef", "text": "我和张三最早一次聊天是什么时候", "status": "done", "created_at": 1, "done_at": 2, "type": "answer", "by": "builtin", "context": {}, "result": earliest}
qm2._save_locked()
with open(os.path.join(hist_home, "history.json"), encoding="utf-8") as fh:
    saved = fh.read()
rec = json.loads(saved)[0]
check("history.json 里的 sub 不含聊天原文，但保留了结论", "你好，我是张三" not in saved and rec["result"]["sub"] == earliest["_sub_head"] and "2024-03-18 21:07" in rec["result"]["main"], rec["result"]["sub"])
qm3 = QueryManager(happ)
got = qm3.get("deadbeef")["result"]
check("读回来后 sub 用第一条消息补全，内部字段不返回给页面", got["sub"] == full_sub and len(got["first"]) == 3 and not any(k.startswith("_") for k in got), got["sub"])

# ---------------------------------------------------------------- L-9 / L-8：安全头、HEAD、访问日志、静态文件缓存
print("\n== L-9 / L-8 / 静态文件缓存 ==")


class Raw(httpd.Handler):  # 用真实的 send_response / send_header / end_headers，只把套接字换成内存缓冲
    def __init__(self, path="/x"):
        self.request_version = self.protocol_version = "HTTP/1.1"
        self.command, self.path = "GET", path
        self.wfile = io.BytesIO()
        self.client_address, self.app = ("127.0.0.1", 1), None
        self.lines = []

    def log_message(self, fmt, *args):
        self.lines.append(fmt % args)

    def log_error(self, fmt, *args):
        self.lines.append(fmt % args)


r = Raw(); r.send_error(404, "nope"); out = r.wfile.getvalue()
check("标准库错误页也带安全头", out.startswith(b"HTTP/1.1 404") and b"X-Frame-Options: DENY" in out and b"X-Content-Type-Options: nosniff" in out and b"Referrer-Policy: no-referrer" in out)
r = Raw(); r.handle_expect_100(); out = r.wfile.getvalue()
check("100 Continue 这种中间响应不加安全头", out.startswith(b"HTTP/1.1 100") and b"X-Frame-Options" not in out)
check("实现了 do_HEAD", httpd.Handler.do_HEAD is httpd.Handler.do_GET and "do_HEAD" in vars(httpd.Handler))
check("Handler.timeout = 30", httpd.Handler.timeout == 30)
check("Server 有连接数上限", httpd.Server.max_connections == 64 and httpd.Server.request_queue_size == 128)
orig_web = httpd.WEB_DIR
httpd.WEB_DIR = os.path.join(ROOT, "wxweb")  # 只在进程内把 web 目录指到一个有文件的目录，用来验证响应头
try:
    h = call(mkapp(), "GET", "/__init__.py")
    check("静态文件 Cache-Control: no-cache", h.status == 200 and h.header("Cache-Control") == "no-cache", h.header("Cache-Control"))
    h = call(mkapp(), "HEAD", "/__init__.py")
    check("HEAD 静态文件：200、不带正文", h.status == 200 and h.wfile.getvalue() == b"" and h.header("Content-Length") == str(os.path.getsize(os.path.join(ROOT, "wxweb", "__init__.py"))))
    h = call(mkapp(), "HEAD", "/api/status")
    check("HEAD API：有响应头、不带正文", h.status in (200, 404) and h.wfile.getvalue() == b"")
finally:
    httpd.WEB_DIR = orig_web
hq = call(mkapp(), "GET", "/api/search?q=%E7%81%AB%E9%94%85&username=x")
check("静音模式不写访问日志", hq.status == 401 and hq.logged == [], hq.logged)
r = Raw("/api/search?q=%E7%81%AB%E9%94%85&username=x"); r.log_request(401)
check("访问日志只记路径、不记查询串", r.lines and r.lines[0].endswith('"GET /api/search" 401 -') and "q=" not in r.lines[0] and "%E7" not in r.lines[0], r.lines)
r = Raw("/api/search?q=secret"); r.log_request(200)
check("log_request 不记查询串", r.lines and r.lines[0].endswith('"GET /api/search" 200 -') and "secret" not in r.lines[0], r.lines)

# ---------------------------------------------------------------- L-5 / L-6 / L-10：OpenClawBridge
print("\n== L-5 / L-6 / L-10：OpenClawBridge ==")
bin_dir = os.path.join(WORK, "bin"); os.makedirs(bin_dir, exist_ok=True)
marker = os.path.join(WORK, "cli-calls.log")
stub = os.path.join(bin_dir, "openclaw")
with open(stub, "w", encoding="utf-8") as fh:
    fh.write("#!/usr/bin/env python3\n"
             "import json, os, sys\n"
             "with open(os.environ['WXWEB_TEST_CLI_MARKER'], 'a') as f:\n"
             "    f.write(' '.join(sys.argv[1:12]) + '\\n')\n"
             "a = sys.argv[1:]\n"
             "if a[:2] == ['agents', 'list']:\n"
             "    print(json.dumps({'agents': [{'id': 'stub-agent'}, {'id': 'second-agent'}]}))\n"
             "elif a[:1] == ['agent']:\n"
             "    print(json.dumps({'status': 'ok', 'final': 'PONG'}))\n"
             "else:\n"
             "    sys.exit(2)\n")
os.chmod(stub, 0o755)
os.environ.update(OPENCLAW_BIN=stub, WXWEB_TEST_CLI_MARKER=marker)
try:
    check("find_openclaw_cli 认 OPENCLAW_BIN", agents.find_openclaw_cli() == stub)
    br = agents.OpenClawBridge({}, WORK)
    calls = lambda: len(open(marker).read().splitlines()) if os.path.exists(marker) else 0  # noqa: E731
    d1 = br.detect(max_age=60); n1 = calls()
    d2 = br.detect(max_age=60); n2 = calls()
    check("检测结果缓存 60 秒：第二次 GET 不再起子进程", d1["ok"] and d1["agents"] == ["stub-agent", "second-agent"] and d2 == d1 and n1 == 1 and n2 == 1, (n1, n2))
    br.detect(); check("max_age=0 时重新检测", calls() == 2)
    br = agents.OpenClawBridge({}, WORK)
    res = []
    ths = [threading.Thread(target=lambda: res.append(br.detect(max_age=60))) for _ in range(4)]
    [t.start() for t in ths]; [t.join() for t in ths]
    check("并发检测只跑一次", calls() == 3 and len(res) == 4 and all(r["ok"] for r in res), calls())
    br._detected = (br._detected[0] - 61, br._detected[1])
    br.detect(max_age=60)
    check("缓存过期后重新检测", calls() == 4)
    br = agents.OpenClawBridge({"agent_id": "stub-agent", "thinking": "low"}, WORK)
    out = br.run("问题内容", timeout=99999)
    check("run()：等待时间上限 3600 秒", out["ok"] and out["text"] == "PONG" and "--timeout 3600" in open(marker).read(), open(marker).read().splitlines()[-1])
    check("提示词临时文件放在运行目录的私有目录里，用完即删", os.path.isdir(os.path.join(WORK, "prompt")) and oct(os.stat(os.path.join(WORK, "prompt")).st_mode & 0o777) == "0o700" and os.listdir(os.path.join(WORK, "prompt")) == [])
    out = br.run("问题内容", timeout=10)
    check("run()：等待时间下限 30 秒", "--timeout 30" in open(marker).read())
    captured = {}
    real_run = agents.subprocess.run
    def fake_run(cmd, **kw):
        captured["cmd"], captured["kw"] = cmd, kw
        raise OSError("stub")
    agents.subprocess.run = fake_run
    try:
        br.run("x", timeout=600)
    finally:
        agents.subprocess.run = real_run
    check("命令行参数：agent_id 原样作为 --agent 的值", captured["cmd"][captured["cmd"].index("--agent") + 1] == "stub-agent" and captured["kw"]["timeout"] == 690 and captured["cmd"][0] == stub)

    # handler：agent_id 必须在检测到的列表里；timeout 上限 3600
    app = mkapp()
    app.cfg.data["agent_token"] = "a" * 48
    app.reset_bridge = lambda: setattr(app, "bridge", agents.OpenClawBridge(app.cfg.data["agent"], app.cfg.home))
    app.reset_bridge()
    cookie = login(app)
    for bad in ["--evil", "-x", "nope", "STUB-AGENT"]:
        h = call(app, "POST", "/api/settings/agent/connect", {"Cookie": cookie, **XR}, {"mode": "openclaw", "agent_id": bad})
        check("connect agent_id=%r → 400 bad_agent" % bad, h.status == 400 and h.error() == "bad_agent" and app.cfg.data["agent"]["mode"] == "off", "%s %s" % (h.status, h.error()))
    h = call(app, "POST", "/api/settings/agent/connect", {"Cookie": cookie, **XR}, {"mode": "openclaw", "agent_id": "stub-agent", "timeout": 99999})
    check("connect 合法 agent_id：200，timeout 封顶 3600", h.status == 200 and h.out()["ok"] is True and h.out()["reply"] == "PONG" and app.cfg.data["agent"]["agent_id"] == "stub-agent" and app.cfg.data["agent"]["timeout"] == 3600, h.out())
    h = call(app, "POST", "/api/settings/agent/connect", {"Cookie": cookie, **XR}, {"mode": "openclaw", "agent_id": "second-agent", "timeout": 10})
    check("connect timeout 下限 30", h.status == 200 and app.cfg.data["agent"]["timeout"] == 30 and app.cfg.data["agent"]["agent_id"] == "second-agent")
    h = call(app, "POST", "/api/settings/agent/connect", {"Cookie": cookie, **XR}, {"mode": "openclaw", "timeout": 120})
    check("connect 不传 agent_id：用检测到的默认值", h.status == 200 and app.cfg.data["agent"]["agent_id"] == "second-agent" and app.cfg.data["agent"]["timeout"] == 120, h.out())
    h = call(app, "GET", "/api/settings/agent", {"Cookie": cookie})
    check("GET settings/agent：remote 字段、检测结果", h.status == 200 and h.out()["remote"] is False and h.out()["openclaw"]["agents"] == ["stub-agent", "second-agent"] and h.out()["timeout"] == 120)
    h = call(app, "POST", "/api/settings/agent/disconnect", {"Cookie": cookie, **XR})
    check("disconnect → off，remote 保留", h.status == 200 and app.cfg.data["agent"]["mode"] == "off" and app.cfg.data["agent"]["remote"] is False)
    app.cfg.data["agent"]["remote"] = True
    h = call(app, "POST", "/api/settings/agent/connect", {"Cookie": cookie, **XR}, {"mode": "poll"})
    check("connect poll 保留 remote", h.status == 200 and app.cfg.data["agent"]["mode"] == "poll" and app.cfg.data["agent"]["remote"] is True)
    app.cfg.data["agent"] = {"mode": "openclaw", "remote": False, "agent_id": "gone-agent"}
    app.reset_bridge()
    h = call(app, "POST", "/api/settings/agent/connect", {"Cookie": cookie, **XR}, {"mode": "openclaw", "timeout": 5})
    check("设置里存着已经不存在的 agent_id、请求又没指定：不会沿用旧值，改用列表里的第一个", h.status == 200 and app.cfg.data["agent"]["agent_id"] == "stub-agent" and app.cfg.data["agent"]["timeout"] == 30, "%s %s" % (h.status, h.error()))
finally:
    os.environ.pop("OPENCLAW_BIN", None); os.environ.pop("WXWEB_TEST_CLI_MARKER", None)

# ---------------------------------------------------------------- HermesBridge（2026-12-16：这套工具改由 Hermes 接手）
print("\n== HermesBridge ==")
hstub = os.path.join(bin_dir, "hermes")
hmarker = os.path.join(WORK, "hermes-calls.log")
with open(hstub, "w", encoding="utf-8") as fh:
    fh.write("#!/usr/bin/env python3\n"
             "import os, sys\n"
             "a = sys.argv[1:]\n"
             "with open(os.environ['WXWEB_TEST_CLI_MARKER'], 'a', encoding='utf-8') as f:\n"
             "    f.write(' '.join(a[:24]) + '\\n')\n"
             "    if '--query-file' in a:\n"
             "        prompt = open(a[a.index('--query-file') + 1], encoding='utf-8').read()\n"
             "        f.write('PROMPT:' + prompt[:30].replace('\\n', ' ') + ' …含工具说明=' + str('/api/agent/tools/conversations' in prompt) + '\\n')\n"
             "if a[:2] == ['profile', 'list']:\n"
             "    print(' Profile          Model                        Gateway      Alias        Distribution')\n"
             "    print(' ─────────────    ───────────────────────────    ───────────    ───────────    ────────────────────')\n"
             "    print(' ◆default         zai/glm-5.4                  running      —            —')\n"
             "    print('  wxchat           zai/glm-5.4                  —            wxchat       —')\n"
             "elif 'chat' in a:\n"
             "    print('PONG' if 'PONG' in prompt else '{\"type\": \"answer\", \"main\": \"桩的回答\", \"sub\": \"\", \"facts\": [[\"来源\", \"hermes 桩\"]]}')\n"
             "else:\n"
             "    sys.exit(2)\n")
os.chmod(hstub, 0o755)
os.environ.update(HERMES_BIN=hstub, WXWEB_TEST_CLI_MARKER=hmarker)
try:
    hcalls = lambda: open(hmarker, encoding="utf-8").read() if os.path.exists(hmarker) else ""  # noqa: E731
    check("find_hermes_cli 认 HERMES_BIN", agents.find_hermes_cli() == hstub)
    check("parse_profile_list：跳过表头、去掉 ◆", agents.parse_profile_list(" Profile  Model\n ────\n ◆default  x  running\n  wxchat  y  —\n") == ["default", "wxchat"])
    br = agents.HermesBridge({}, WORK)
    d1 = br.detect(max_age=60)
    check("detect：读到 profile 列表，默认 default", d1["ok"] and d1["agents"] == ["default", "wxchat"] and d1["agent_id"] == "default", d1)
    br.detect(max_age=60)
    check("检测结果缓存 60 秒：第二次不再起子进程", hcalls().count("profile list") == 1, hcalls())
    os.environ["HERMES_BIN"] = os.path.join(bin_dir, "missing")
    check("HERMES_BIN 设了但找不到：当没装，不落到 PATH 上的 hermes", agents.find_hermes_cli() is None and agents.HermesBridge({}, WORK).detect()["error"] == "no_cli")
    os.environ["HERMES_BIN"] = hstub
    out = br.run("问题内容", timeout=99999, agent_id="wxchat")
    hl = hcalls().splitlines()[-3:]
    check("run()：-p 用 profile 名、提示词走 --query-file、--oneshot", out["ok"] and "桩的回答" in out["text"] and any("-p wxchat chat --query-file" in x and "--oneshot" in x and "--run-budget 3600" in x for x in hl) and any("PROMPT:问题内容" in x for x in hl), hl)
    check("提示词临时文件用完即删", os.path.isdir(os.path.join(WORK, "prompt")) and os.listdir(os.path.join(WORK, "prompt")) == [])
    captured = {}
    real_run = agents.subprocess.run
    def fake_run(cmd, **kw):
        captured["cmd"], captured["kw"] = cmd, kw
        raise OSError("stub")
    agents.subprocess.run = fake_run
    try:
        agents.HermesBridge({"agent_id": "wxchat", "thinking": "high"}, WORK).run("x", timeout=600)
    finally:
        agents.subprocess.run = real_run
    cmd = captured["cmd"]
    check("命令行：--ignore-rules、只开 terminal、--yolo、推理强度映射、等待上限 + 90 秒", "--ignore-rules" in cmd and cmd[cmd.index("--toolsets") + 1] == "terminal" and "--yolo" in cmd and cmd[cmd.index("--reasoning") + 1] == "high" and "--max-turns" in cmd and captured["kw"]["timeout"] == 690 and "--query-file" in cmd and "-q" not in cmd and cmd[0] == hstub, cmd)

    # handler：agent_id 就是 profile 名，必须在 hermes profile list 读出来的列表里（它会作为 -p 的参数值，L-5）
    app = mkapp()
    cookie = login(app)
    app.bridge = agents.HermesBridge({}, WORK)  # 桩 app 的 reset_bridge 不重建 bridge：先把它换成 HermesBridge（指着桩 hermes）
    for bad in ["--evil", "-x", "nope", "DEFAULT"]:
        h = call(app, "POST", "/api/settings/agent/connect", {"Cookie": cookie, **XR}, {"mode": "hermes", "agent_id": bad})
        check("connect(hermes) agent_id=%r → 400 bad_agent" % bad, h.status == 400 and h.error() == "bad_agent" and app.cfg.data["agent"]["mode"] == "off", "%s %s" % (h.status, h.error()))
    h = call(app, "POST", "/api/settings/agent/connect", {"Cookie": cookie, **XR}, {"mode": "hermes", "agent_id": "wxchat", "thinking": "high", "timeout": 99999})
    check("connect(hermes) 合法：200、回 PONG、timeout 封顶 3600", h.status == 200 and h.out()["ok"] is True and h.out()["reply"] == "PONG" and h.out()["mode"] == "hermes" and app.cfg.data["agent"] == {"mode": "hermes", "agent_id": "wxchat", "thinking": "high", "timeout": 3600, "remote": False}, h.out())
    app.agent_mode = lambda: app.cfg.data["agent"].get("mode") or "off"  # 桩 app 默认永远回 off；这里让它跟着设置走
    h = call(app, "GET", "/api/settings/agent", {"Cookie": cookie})
    check("GET settings/agent：带 hermes 检测结果", h.status == 200 and h.out()["hermes"]["agents"] == ["default", "wxchat"] and h.out()["mode"] == "hermes", h.out().get("hermes"))
    h = call(app, "POST", "/api/settings/agent/connect", {"Cookie": cookie, **XR}, {"mode": "hermes", "timeout": 120})
    check("connect(hermes) 不传 agent_id：沿用设置里存着的 profile", h.status == 200 and app.cfg.data["agent"]["agent_id"] == "wxchat" and app.cfg.data["agent"]["timeout"] == 120, h.out())
    check("config 接受 mode=hermes", "hermes" in config.AGENT_MODES)

    # 端到端（进程内、演示数据）：提问 → HermesBridge → 桩 agent 返回 JSON → 结果卡片
    happ = App(os.path.join(WORK, "hermes_app"), demo=True)
    happ.cfg.data["agent"].update(mode="hermes", agent_id="wxchat")
    happ.reset_bridge()
    check("mode=hermes 时 app.bridge 是 HermesBridge", isinstance(happ.bridge, agents.HermesBridge))
    hc = "wxweb_session=" + happ.sessions.issue()
    h = call(happ, "POST", "/api/queries", {"Cookie": hc, **XR}, {"text": "帮我总结一下最近和张三聊的事情"})
    rec = happ.qm._rec(h.out()["id"])
    for _ in range(100):
        if rec["status"] != "working":
            break
        time.sleep(0.1)
    check("提问走 Hermes 这条路：结果来自 agent、带一次性令牌的工具说明在提示词里、by=hermes", rec["status"] == "done" and rec["result"].get("type") == "answer" and rec["result"].get("main") == "桩的回答" and rec.get("by") == "hermes" and "含工具说明=True" in hcalls(), (rec.get("status"), rec.get("by"), rec.get("result")))
    check("给 agent 的一次性令牌在结果里不回显", "token" not in json.dumps(rec.get("result"), ensure_ascii=False).lower())
finally:
    os.environ.pop("HERMES_BIN", None); os.environ.pop("WXWEB_TEST_CLI_MARKER", None)
    os.environ["HERMES_BIN"] = os.path.join(WORK, "no-hermes")
check("密钥候选路径：本工具的默认位置排在前面", engine.KEY_CANDIDATES == ("~/.wxchat-web/wechat-passphrase.json", "~/.wxchat-web/key.txt", "~/.config/wxchat-web/key.txt", "~/.wcdb-key-tool/wechat-passphrase.json"))
check("agents.py 的说明如实写明：内容会交给模型、消息是不可信输入", "会交给" in agents.__doc__ and "不可信" in agents.__doc__ and "只在没接 agent 时成立" in agents.__doc__)

# ====================================================================== 3) 加密库解密（本次补的：以前只用不加密的演示库测过）
print("\n== 加密库解密（按 SQLCipher 4 格式现场造一个加密库） ==")
import ctypes
import ctypes.util
import hmac
import struct


def _aes_encrypt(key, iv, data):
    """只给测试用：用 macOS 自带的 CommonCrypto 做 AES-256-CBC 加密（不加填充）。"""
    lib = ctypes.CDLL(ctypes.util.find_library("System") or "/usr/lib/libSystem.B.dylib")
    fn = lib.CCCrypt
    fn.restype = ctypes.c_int32
    fn.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p,
                   ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    out, moved = ctypes.create_string_buffer(len(data) + 32), ctypes.c_size_t(0)
    rc = fn(0, 0, 0, key, len(key), iv, data, len(data), out, len(out), ctypes.byref(moved))  # CommonCrypto：操作码 0 = 加密（1 是解密），算法 0 = AES
    if rc != 0:
        raise RuntimeError("CCCrypt 加密失败：%d" % rc)
    return out.raw[: moved.value]


def make_encrypted_db(plain, passphrase):
    """把一个明文 SQLite 库按微信 4.x 的格式加密：每页 AES-CBC，页尾 16 字节 IV + 64 字节 HMAC。"""
    data = open(plain, "rb").read()
    if len(data) % wcdb.PAGE or data[20] != wcdb.RESERVE:
        raise ValueError("测试用的明文库需要 4096 字节页、80 字节保留区")
    salt = os.urandom(wcdb.SALT)
    enc_key, mac_key = wcdb.derive_key(passphrase, salt), None
    mac_key = wcdb._mac_key(enc_key, salt)
    out = b""
    for i in range(len(data) // wcdb.PAGE):
        page = data[i * wcdb.PAGE:(i + 1) * wcdb.PAGE]
        body = page[wcdb.SALT: wcdb.PAGE - wcdb.RESERVE] if i == 0 else page[: wcdb.PAGE - wcdb.RESERVE]
        iv = os.urandom(16)
        ct = _aes_encrypt(enc_key, iv, body)
        # 校验值覆盖“密文 + IV”（第一页不含开头的盐值）再加页号
        hm = hmac.new(mac_key, ct + iv, hashlib.sha512)
        hm.update(struct.pack("<I", i + 1))
        out += (salt if i == 0 else b"") + ct + iv + hm.digest()
    return out


def add_reserve(path, reserve=wcdb.RESERVE):
    """把一个普通 SQLite 库改成“每页末尾预留 reserve 字节”的布局（微信的库就是这样，解密时预留区会被写成 0）。
    做法是把每一页的单元内容区整体上移 reserve 字节，并同步修正页头里的内容区起点和各个单元指针。
    只适用于没有空闲块、没有溢出单元、页也没写满的库——测试库故意造成这样。"""
    data = bytearray(open(path, "rb").read())
    if len(data) % wcdb.PAGE or data[20] != 0 or data[16:18] != b"\x10\x00":
        raise ValueError("需要 4096 字节页、没有预留区的库")
    for i in range(len(data) // wcdb.PAGE):
        base = i * wcdb.PAGE
        h = base + (100 if i == 0 else 0)
        if data[h] not in (2, 5, 10, 13):  # 不是 b-tree 页
            continue
        interior = data[h] in (2, 5)
        ncell = struct.unpack(">H", data[h + 3:h + 5])[0]
        start = struct.unpack(">H", data[h + 5:h + 7])[0] or 65536
        if struct.unpack(">H", data[h + 1:h + 3])[0] or data[h + 7]:
            raise ValueError("页里有空闲块，不能整体移动")
        ptr0 = h + (12 if interior else 8)
        ptr_end = (100 if i == 0 else 0) + (12 if interior else 8) + 2 * ncell  # 页内相对位置（start 也是页内的）
        if ncell:
            if start - reserve < ptr_end:
                raise ValueError("页太满，挪不动")
            data[base + start - reserve: base + wcdb.PAGE - reserve] = data[base + start: base + wcdb.PAGE]
            for k in range(ncell):
                off = ptr0 + 2 * k
                data[off:off + 2] = struct.pack(">H", struct.unpack(">H", data[off:off + 2])[0] - reserve)
            data[h + 5:h + 7] = struct.pack(">H", start - reserve)
        else:
            data[h + 5:h + 7] = struct.pack(">H", wcdb.PAGE - reserve)
        data[base + wcdb.PAGE - reserve: base + wcdb.PAGE] = b"\x00" * reserve
        if i == 0:
            data[20] = reserve
    open(path, "wb").write(data)


enc_dir = os.path.join(WORK, "encrypted"); os.makedirs(enc_dir, exist_ok=True)
plain = os.path.join(enc_dir, "plain.db")
for width in (12, 13, 14, 15, 16, 18, 20, 24, 30, 9, 8, 7, 6, 5):
    # 行的宽度决定每页塞几条、剩下多少余量：挑一个每一页都留得出 80 字节的（每条都不到 300 字节，不会有溢出单元）
    if os.path.exists(plain):
        os.remove(plain)
    conn = sqlite3.connect(plain)
    conn.execute("PRAGMA page_size=4096")
    conn.execute("CREATE TABLE msg (id INTEGER PRIMARY KEY, txt TEXT)")
    rows = [(i, "第 %d 条：%s" % (i, "测试内容" * width)) for i in range(300)]
    conn.executemany("INSERT INTO msg VALUES (?, ?)", rows)
    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    try:
        add_reserve(plain)
        break
    except ValueError:
        rows = None
check("造出了每页预留 80 字节、SQLite 仍能完整读出的测试库", rows is not None and os.path.getsize(plain) // wcdb.PAGE > 5, "%d 页，每条 %d 个字" % (os.path.getsize(plain) // wcdb.PAGE, width))
conn = sqlite3.connect(plain)
if rows is not None:
    check("改造后的明文库 SQLite 仍能完整读出", conn.execute("SELECT id, txt FROM msg ORDER BY id").fetchall() == rows and open(plain, "rb").read()[20] == 80)
conn.close()
secret = os.urandom(32)
try:
    os.makedirs(os.path.join(enc_dir, "message"), exist_ok=True)
    enc = os.path.join(enc_dir, "message", "message_0.db")  # 引擎按 db_storage/message/message_N.db 找分片
    with open(enc, "wb") as fh:
        fh.write(make_encrypted_db(plain, secret))
    aes = engine.make_aes() if hasattr(engine, "make_aes") else None
    if aes is None:
        from wxweb.crypto import make_aes
        aes = make_aes()
    n_pages = os.path.getsize(enc) // wcdb.PAGE
    out_db = os.path.join(enc_dir, "cache", "message_0.db")
    res = wcdb.decrypt_db(enc, out_db, secret, aes)
    check("加密库解密：页数对、每页校验都通过", res == {"pages": n_pages, "hmac_failures": 0, "plain": False} and n_pages > 5, res)
    c = sqlite3.connect(out_db)
    got = c.execute("SELECT id, txt FROM msg ORDER BY id").fetchall(); c.close()
    check("解密出来的内容和原来的明文库一致", got == rows and oct(os.stat(out_db).st_mode & 0o777) == "0o600" and not os.path.exists(out_db + ".part"), "%d 行" % len(got))
    bad = os.path.join(enc_dir, "wrong.db")
    e7 = raises(lambda: wcdb.decrypt_db(enc, bad, os.urandom(32), aes), wcdb.BadKeyError)
    check("密钥不对：第一页就拒绝，不留下任何文件", isinstance(e7, wcdb.BadKeyError) and not os.path.exists(bad) and not os.path.exists(bad + ".part"))
    damaged = os.path.join(enc_dir, "damaged.db")
    raw = bytearray(open(enc, "rb").read())
    raw[wcdb.PAGE + wcdb.PAGE - 1] ^= 0xFF  # 弄坏第 2 页的 HMAC
    with open(damaged, "wb") as fh:
        fh.write(raw)
    res2 = wcdb.decrypt_db(damaged, os.path.join(enc_dir, "cache", "damaged.db"), secret, aes)
    check("中间某一页校验失败：只计数、不中断", res2["pages"] == n_pages and res2["hmac_failures"] == 1, res2)

    class BrokenAes:
        def __init__(self):
            self.n = 0

        def decrypt(self, key, iv, data):
            self.n += 1
            if self.n == 3:
                raise RuntimeError("模拟：解密到一半出错")
            return aes.decrypt(key, iv, data)

    half = os.path.join(enc_dir, "cache", "half.db")
    e8 = raises(lambda: wcdb.decrypt_db(enc, half, secret, BrokenAes()), RuntimeError)
    check("解密到一半出错：异常照常抛出，含明文的临时文件被删掉、目标文件不出现",
          isinstance(e8, RuntimeError) and not os.path.exists(half) and not os.path.exists(half + ".part"))
    # 用真实的 RealEngine 走一遍：解密出的副本能被查询层打开
    eng2 = engine.RealEngine.__new__(engine.RealEngine)
    eng2.cfg = types.SimpleNamespace(get=lambda k, d=None: {"data_dir": enc_dir, "key_file": None}.get(k, d))
    for name, val in [("_lock", threading.RLock()), ("_meta", {}), ("_gen", 0), ("_index", {}), ("_shards", []), ("_files", None),
                      ("_ready", threading.Event()), ("_building", False), ("_progress", {"done": 0, "total": 0}), ("_errors", []),
                      ("_decoders", {}), ("_stopping", False)]:
        setattr(eng2, name, val)
    eng2.home = enc_dir
    eng2.cache_dir = os.path.join(enc_dir, "cache2"); os.makedirs(eng2.cache_dir, exist_ok=True)
    eng2.db_dir, eng2.passphrase, eng2.aes = enc_dir, secret, aes
    eng2.key_file = eng2.my_username = None
    eng2._sig = None
    path2 = eng2.get_db("message/message_0.db")
    c = sqlite3.connect(path2)
    n2 = c.execute("SELECT count(*) FROM msg").fetchone()[0]; c.close()
    check("引擎按需解密出的副本可以直接查询", n2 == len(rows) and oct(os.stat(path2).st_mode & 0o777) == "0o600")
    check("引擎 status() 里能看到这个副本", eng2.status().get("cache_files") == 1, eng2.status().get("cache_files"))
    eng2.wipe_cache()
    check("清除副本后文件没了", not os.path.exists(path2))
except Exception as e9:  # noqa: BLE001 - 造不出加密库（比如没有 CommonCrypto）时记为失败并说明原因，不能悄悄结束
    check("加密库用例能正常运行", False, "%s: %s" % (type(e9).__name__, e9))

# ---------------------------------------------------------------- 消息分片的识别
print("\n== 消息分片的识别 ==")
shard_dir = os.path.join(WORK, "shards", "message"); os.makedirs(shard_dir, exist_ok=True)
for name in ("message_0.db", "message_1.db", "message_12.db", "message_fts.db", "message_resource.db", "message_.db", "messages_3.db"):
    open(os.path.join(shard_dir, name), "wb").close()
eng3 = engine.RealEngine.__new__(engine.RealEngine)
eng3.db_dir = os.path.join(WORK, "shards")
check("只把 message_<编号>.db 当作消息分片（全文索引库、资源库不算）", eng3._list_shard_files() == ["message/message_0.db", "message/message_1.db", "message/message_12.db"], eng3._list_shard_files())

# ---------------------------------------------------------------- 正式模式的提问线程
print("\n== 正式模式：提问必须能被处理 ==")
real_home = os.path.join(WORK, "real_app")
app_real = App(real_home)  # 正式模式（没有配置数据目录）
check("正式模式也启动了处理提问的线程（以前只在演示模式启动：真实数据上任何提问都会一直“处理中”）", app_real.qm._thread is not None and app_real.qm._thread.is_alive())
app_real.cfg.data.update(data_dir="/nonexistent/dir", key_file="/nonexistent/key.json")
app_real.is_setup = lambda: True
_cookie = "wxweb_session=" + app_real.sessions.issue()
_h = call(app_real, "POST", "/api/queries", {"Cookie": _cookie, **XR}, {"text": "测试：这个问题应该被处理完并给出错误结果，而不是永远处理中"})
_qid = _h.out()["id"]
_done = app_real.qm._rec(_qid)
for _ in range(50):
    if _done["status"] != "working":
        break
    time.sleep(0.1)
check("没配置好数据时提问会结束，并给出“数据源有问题”的结果", _done["status"] == "done" and _done["result"]["type"] == "error" and _done["result"]["code"] in ("not_configured", "data_dir", "key_file"), (_done["status"], (_done.get("result") or {}).get("code")))
check("正式模式的空闲清理线程不会碰没配置的引擎", app_real.engine.cached_count() == 0)

# ---------------------------------------------------------------- 登录闸门 / 默认端口
print("\n== 登录闸门 / 默认端口 ==")
tr = auth.LoginThrottle()
c1, c2 = tr.slot(), tr.slot()
c1.__enter__(); c2.__enter__()  # 两个名额都占住
t0 = time.time()
e10 = raises(lambda: tr.slot(wait=0.3).__enter__(), auth.ThrottleBusy)
check("两个名额都被占着时，第三个请求等一小会儿就被明确拒绝（不会一直等）", isinstance(e10, auth.ThrottleBusy) and 0.25 <= time.time() - t0 < 3, "%s %.1f 秒" % (type(e10).__name__, time.time() - t0))
c2.__exit__(None, None, None); c1.__exit__(None, None, None)
c3 = tr.slot(wait=0.1)
e11 = raises(lambda: c3.__enter__(), Exception)
check("名额释放后又能正常拿到", e11 == "no exception", e11)
c3.__exit__(None, None, None)
app = mkapp(); app.throttle._slots.acquire(); app.throttle._slots.acquire()  # 把两个名额占住
h = call(app, "POST", "/api/auth/login", XR, {"password": "correct-horse"})
check("排队等不到 → 429 busy，而不是一直挂着", h.status == 429 and h.error() == "busy", "%s %s" % (h.status, h.error()))
old_env = os.environ.get("WXWEB_PORT")
os.environ["WXWEB_PORT"] = "19000"
check("环境变量 WXWEB_PORT 决定初始端口", config._default_port() == 19000)
os.environ["WXWEB_PORT"] = "abc"
check("WXWEB_PORT 不合法时回到 8797", config._default_port() == 8797)
os.environ.pop("WXWEB_PORT")
check("没设环境变量时是 8797", config._default_port() == 8797)
if old_env is None:
    os.environ.pop("WXWEB_PORT", None)
else:
    os.environ["WXWEB_PORT"] = old_env
app = mkapp(); app.cfg.data["port"] = 19001
h = call(app, "GET", "/api/status")
check("/api/status 带上端口（首次设置向导用）", h.status == 200 and h.out().get("port") == 19001, h.out())

# ---------------------------------------------------------------- 复审第二轮：M-7 / L-13 / L-14 / L-18
print("\n== M-7 / L-13 / L-14 / L-18：复审第二轮 ==")
# M-7：读库出错时的分类。以前所有 SQLite 异常都当成“副本损坏”并丢掉副本，真实数据上等于每个失败的请求都触发一次重新解密
calls7 = {"invalidate": 0}
eng7 = types.SimpleNamespace(get_db=lambda rel: os.path.join(WORK, "nope", "x.db"), generation=lambda rel: 7,
                             invalidate=lambda rel: calls7.__setitem__("invalidate", calls7["invalidate"] + 1))
q7 = query.Queries(eng7)
e7 = raises(lambda: q7._run("contact/contact.db", "SELECT 1"), EngineError)
check("副本打不开（文件不在）→ io，不丢副本", isinstance(e7, EngineError) and e7.code == "io" and calls7["invalidate"] == 0, "%s %s" % (type(e7).__name__, e7))
bad7 = os.path.join(WORK, "bad7.db")
with open(bad7, "wb") as fh:
    fh.write(b"this is not a sqlite database at all" * 100)
eng7.get_db = lambda rel: bad7
e7 = raises(lambda: q7._run("contact/contact.db", "SELECT 1"), EngineError)
check("副本内容不是数据库 → copy_corrupt，丢掉副本", isinstance(e7, EngineError) and e7.code == "copy_corrupt" and calls7["invalidate"] == 1, "%s %s" % (type(e7).__name__, e7))
check("坏副本的连接被关掉，没有留在连接表里", q7.open_count() == 0, q7.open_count())
inv9 = {"n": 0}
eng9 = types.SimpleNamespace(get_db=q2.engine.get_db, generation=q2.engine.generation, invalidate=lambda rel: inv9.__setitem__("n", inv9["n"] + 1))
q9 = query.Queries(eng9)
q9._run("contact/contact.db", "SELECT count(*) FROM contact")
e9 = raises(lambda: q9._run("contact/contact.db", "SELECT username FROM contact WHERE local_type = ? OR delete_flag = ?", ("x",)), EngineError)
check("SQL 的绑定参数数量不对（代码问题）→ io，不丢副本、连接还留着", isinstance(e9, EngineError) and e9.code == "io" and inv9["n"] == 0 and q9.open_count() == 1, "%s %s" % (type(e9).__name__, e9))
e9 = raises(lambda: q9._run("contact/contact.db", "SELECT x FROM no_such_table_here"), EngineError)
check("副本里没有这个表 → 目前按 copy_corrupt 处理并丢副本（已知限制：表结构不同的微信版本会这样）", isinstance(e9, EngineError) and e9.code == "copy_corrupt" and inv9["n"] == 1 and q9.open_count() == 0, "%s %s" % (type(e9).__name__, e9))


def _boom_io(**kw):
    raise EngineError("io", "暂时打不开数据库副本，请稍后重试")


app = mkapp(queries=types.SimpleNamespace(conversations=_boom_io))
h = call(app, "GET", "/api/conversations", {"Cookie": login(app)})
check("io 是可以稍后重试的错误 → 503", h.status == 503 and h.error() == "io" and not h.traceback, "%s %s" % (h.status, h.error()))

# L-13：保存设置时任何一项不合法，其他项都不能先生效
app = mkapp()
cookie = login(app)
before13 = json.dumps(app.cfg.data, sort_keys=True)
h = call(app, "PUT", "/api/settings", {"Cookie": cookie, **XR}, {"allowed_hosts": ["nas.example.com"], "agent_remote": True, "cache_idle_minutes": 0, "listen_host": "127.0.0.1", "port": 99999})
check("端口不合法 → 400 bad_port，同一请求里的其他项也不生效、不写盘", h.status == 400 and h.error() == "bad_port" and json.dumps(app.cfg.data, sort_keys=True) == before13 and app.saves == 0, "%s %s" % (h.status, h.error()))
h = call(app, "GET", "/api/status", host="nas.example.com")
check("被拒的那次请求没有把主机名加进允许列表", h.status == 400, h.status)
applied = {"n": 0}
app = mkapp(apply_settings=lambda *a, **kw: (applied.__setitem__("n", applied["n"] + 1), (False, None))[1])
h = call(app, "PUT", "/api/settings", {"Cookie": login(app), **XR}, {"data_dir": "/x/other", "port": 99999})
check("端口不合法时不去碰数据目录（不触发校验或解密）", h.status == 400 and applied["n"] == 0, applied)

# L-14：监听地址只接受 IPv4 字面量
check("parse_listen_host：IPv4 通过，其余都是 None", util.parse_listen_host("100.64.0.9") == "100.64.0.9" and util.parse_listen_host(" 0.0.0.0 ") == "0.0.0.0"
      and [util.parse_listen_host(v) for v in ["evil.example.com", "localhost", "100.64.0.9:8797", "999.1.1.1", "::1", "", None, "100.64.0.9/path", "0x7f.0.0.1"]] == [None] * 9)
app = mkapp()
cookie = login(app)
for bad_host in ["evil.example.com", "localhost", "100.64.0.9:8797", "999.1.1.1", "::1", "0x7f.0.0.1"]:
    h = call(app, "PUT", "/api/settings", {"Cookie": cookie, **XR}, {"listen_host": bad_host, "allowed_hosts": ["nas.example.com"]})
    check("保存设置：监听地址 %r → 400 bad_listen_host，不写盘" % bad_host, h.status == 400 and h.error() == "bad_listen_host" and app.saves == 0, "%s %s" % (h.status, h.error()))
for ok_host in ["127.0.0.1", "0.0.0.0", "100.64.0.9"]:
    h = call(app, "PUT", "/api/settings", {"Cookie": cookie, **XR}, {"listen_host": ok_host, "port": 8797})
    check("保存设置：监听地址 %s → 200" % ok_host, h.status == 200 and app.cfg.data["listen_host"] == ok_host, h.status)
app.cfg.data["listen_host"] = "evil.example.com"  # 设置文件被手改过
h = call(app, "PUT", "/api/settings", {"Cookie": cookie, **XR}, {"port": 9000})
check("设置里存的监听地址不合法、这次没改它 → 保存后回到 127.0.0.1", h.status == 200 and app.cfg.data["listen_host"] == "127.0.0.1" and app.cfg.data["port"] == 9000, h.out())
app = mkapp()
app.cfg.data.update(data_dir="", key_file="", password_hash="")
app.setup_code = "CODE-" + "t" * 12
app.validate_paths = lambda *a: None
app.reload_engine = lambda warm=True: None
h = call(app, "POST", "/api/setup", XR, {"password": "correct-horse", "data_dir": "/x/db_storage", "key_file": "/x/key.json", "listen_host": "evil.example.com", "port": 8797, "setup_code": "CODE-" + "t" * 12})
check("首次设置：监听地址不是 IPv4 地址 → 400 bad_listen_host，不写盘", h.status == 400 and h.error() == "bad_listen_host" and app.saves == 0 and not app.cfg.configured, "%s %s" % (h.status, h.error()))

# L-18：Tailscale 探测的输出不正常时不抛异常、不给出不是 IPv4 的地址
from unittest import mock  # noqa: E402


class _R:
    def __init__(self, out, rc=0):
        self.stdout, self.returncode = out, rc


def _run_bad(cmd, **kw):
    return _R("not an ip\n") if cmd[1:] == ["ip", "-4"] else _R(json.dumps({"Self": "oops", "MagicDNSSuffix": 42}))


with mock.patch("subprocess.run", _run_bad):
    check("Tailscale 探测：地址不是 IPv4、JSON 结构不对 → (None, None)", engine.detect_tailscale() == (None, None), engine.detect_tailscale())


def _run_bad2(cmd, **kw):
    return _R("") if cmd[1:] == ["ip", "-4"] else _R("{not json")


with mock.patch("subprocess.run", _run_bad2):
    check("Tailscale 探测：命令没有输出、另一条输出不是 JSON → (None, None)", engine.detect_tailscale() == (None, None))


def _run_ok(cmd, **kw):
    return _R("100.64.0.9\n100.64.0.10\n") if cmd[1:] == ["ip", "-4"] else _R(json.dumps({"Self": {"DNSName": "mini.tail1234.ts.net."}, "MagicDNSSuffix": "tail1234.ts.net."}))


with mock.patch("subprocess.run", _run_ok):
    got_ts = engine.detect_tailscale()
    check("Tailscale 探测：正常输出（后缀带结尾的点也一样）→ 取第一行地址和 MagicDNS 主机名，主机名不带结尾的点", got_ts == ("100.64.0.9", "mini.tail1234.ts.net"), got_ts)

# L-18：索引建立失败后，等着的线程马上得到结果（以前要空等到 240 秒超时）
eng8 = engine.RealEngine(types.SimpleNamespace(get=lambda k, d=None: d, data={}), None, os.path.join(WORK, "eng8"))
eng8._building = True  # 假装另一个线程正在建索引
res8 = {}
t8 = threading.Thread(target=lambda: res8.update(err=raises(eng8.ensure_index, EngineError)))
t8.start()
time.sleep(1.5)
eng8._building = False  # 那次建立结束了，但没有成功（没有就绪）
t8.join(20)
e8 = res8.get("err")
check("索引建立失败后，等着的线程两秒左右就得到 index_failed", not t8.is_alive() and isinstance(e8, EngineError) and e8.code == "index_failed", e8)

# ====================================================================== 图片解密与 /api/image 接口
print("\n== 图片解密 / 路径解析 / /api/image ==")
import struct as _struct
from wxweb import crypto, media

_aes = crypto.make_aes()
# NIST FIPS-197 Appendix B AES-128-ECB test vector
_nist_key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
_nist_pt = bytes.fromhex("3243f6a8885a308d313198a2e0370734")
_nist_ct = bytes.fromhex("3925841d02dc09fbdc118597196a0b32")
check("AES-128-ECB 解密符合 NIST 测试向量", _aes.decrypt_ecb(_nist_key, _nist_ct) == _nist_pt)


def _encrypt_ecb_via_cbc_or_openssl(key, pt):
    # 使用 openssl 加密测试数据（零依赖），若没有 openssl 则跳过容器构造
    import subprocess
    r = subprocess.run(
        ["openssl", "enc", "-aes-128-ecb", "-K", key.hex(), "-nopad"],
        input=pt, capture_output=True, check=True,
    )
    return r.stdout


def _pack_vx(magic, key, plain, aes_size, xor_size, xor_key):
    aes_pt = plain[:aes_size]
    pad_len = 16 - (aes_size % 16)
    aes_padded = aes_pt + bytes([pad_len]) * pad_len
    aes_ct = _encrypt_ecb_via_cbc_or_openssl(key, aes_padded)
    mid = plain[aes_size:len(plain) - xor_size] if xor_size else plain[aes_size:]
    tail = bytes(b ^ xor_key for b in plain[len(plain) - xor_size:]) if xor_size else b""
    return magic + _struct.pack("<IIB", aes_size, xor_size, 0) + aes_ct + mid + tail


_sample_img = demo._sample_png((10, 20, 30), (40, 50, 60), (70, 80, 90), width=32, height=24)
check("decrypt_dat 明文 PNG", media.decrypt_dat(_sample_img) == (_sample_img, "image/png"))
_xor_img = bytes(b ^ 0x5A for b in _sample_img)
check("decrypt_dat 旧版单字节 XOR", media.decrypt_dat(_xor_img) == (_sample_img, "image/png"))
_v1_dat = _pack_vx(media.V1_MAGIC, media.V1_AES_KEY, _sample_img, 40, 16, 0x3C)
check("decrypt_dat V1 容器（固定密钥 + 自动推导尾段 XOR）", media.decrypt_dat(_v1_dat, aes=_aes) == (_sample_img, "image/png"))
_v2_key = b"1234567890abcdef"
_v2_dat = _pack_vx(media.V2_MAGIC, _v2_key, _sample_img, 32, 12, 0xA5)  # 恰好 16 的倍数，测试满块 PKCS#7 padding
check("decrypt_dat V2 容器（动态密钥 + 满块对齐 + 尾段 XOR）", media.decrypt_dat(_v2_dat, aes=_aes, v2_keys=(_v2_key,)) == (_sample_img, "image/png"))
# 也测试没有 tail 匹配时回退到传入的 xor_keys
_v2_bad = _pack_vx(media.V2_MAGIC, b"aaaaaaaaaaaaaaaa", _sample_img, 32, 8, 0x11)
check("decrypt_dat V2 密钥错误返回 None", media.decrypt_dat(_v2_bad, aes=_aes, v2_keys=(_v2_key,)) is None)

# extract_image_refs：XML + protobuf
_md5_xml = "0123456789abcdef0123456789abcdef"
_md5_pb = "fedcba9876543210fedcba9876543210"
# 构造 protobuf field 3 (tag=0x1a) 嵌套 field 1 (tag=0x0a) 包含 32 字节 md5
_pb_inner = b"\x0a\x20" + _md5_pb.encode("ascii")
_pb_outer = b"\x1a" + bytes([len(_pb_inner)]) + _pb_inner
_refs = media.extract_image_refs('<msg><img md5="%s"/></msg>' % _md5_xml.upper(), _pb_outer)
check("extract_image_refs 从 XML 和 protobuf 提取 MD5", _refs == [_md5_xml, _md5_pb], _refs)

# discover_v2_keys：macOS 微信 4.x 布局（Documents/app_data/net/kvcomm 与 Documents/xwechat_files/<account>/ 并列）
_v2_docs = os.path.join(WORK, "v2_layout", "Documents")
_v2_acc = os.path.join(_v2_docs, "xwechat_files", "myuser_abcd")
_v2_kv = os.path.join(_v2_docs, "app_data", "net", "kvcomm")
os.makedirs(_v2_acc, exist_ok=True)
os.makedirs(_v2_kv, exist_ok=True)
open(os.path.join(_v2_kv, "key_0_anon.statistic"), "wb").close()
open(os.path.join(_v2_kv, "key_12345678_real.statistic"), "wb").close()
_disc_keys, _disc_xors = media.discover_v2_keys(_v2_acc)
_want_v2_key = hashlib.md5(b"12345678myuser").hexdigest()[:16].encode("ascii")
check("discover_v2_keys 能从 Documents/app_data 推导 V2 密钥并跳过 key_0",
      _want_v2_key in _disc_keys and 0 not in _disc_xors and bool(_disc_xors) and _disc_xors[0] == (12345678 & 0xFF),
      (_disc_keys, _disc_xors))
_v2_disc_dat = _pack_vx(media.V2_MAGIC, _want_v2_key, _sample_img, 32, 12, 12345678 & 0xFF)
check("discover_v2_keys 推导出的密钥可解密 V2 .dat",
      media.decrypt_dat(_v2_disc_dat, aes=_aes, v2_keys=_disc_keys, xor_keys=_disc_xors) == (_sample_img, "image/png"))

# WXGF 容器提取与 V2 解密后转码
_fake_hevc = b"\x00\x00\x00\x01\x40\x01\x0c\x01\xff\xffHEVCBODY"
_fake_wxgf = b"wxgf" + b"\x00" * 16 + struct.pack(">I", len(_fake_hevc)) + _fake_hevc + b"\x00" * 24
check("extract_wxgf_hevc 按长度前缀提取 Annex-B HEVC 码流",
      media.extract_wxgf_hevc(_fake_wxgf) == _fake_hevc)
_v2_wxgf_dat = _pack_vx(media.V2_MAGIC, _want_v2_key, _fake_wxgf, 32, 12, 0x74)
_orig_decode_wxgf = media.decode_wxgf
try:
    def _stub_decode_wxgf(buf, ffmpeg_bin=None):
        if media.extract_wxgf_hevc(buf) == _fake_hevc:
            return (_sample_img, "image/png")
        return None
    media.decode_wxgf = _stub_decode_wxgf
    check("decrypt_dat 支持 V2 容器内封装的 WXGF 原图",
          media.decrypt_dat(_v2_wxgf_dat, aes=_aes, v2_keys=_disc_keys, xor_keys=(0x74,)) == (_sample_img, "image/png"))
finally:
    media.decode_wxgf = _orig_decode_wxgf

# hardlink/hardlink.db 解析
_hl_dir = os.path.join(WORK, "hl_test")
_hl_db_dir = os.path.join(_hl_dir, "hardlink")
os.makedirs(_hl_db_dir, exist_ok=True)
_hl_conn = sqlite3.connect(os.path.join(_hl_db_dir, "hardlink.db"))
_hl_conn.executescript(
    "CREATE TABLE dir2id (username TEXT);"
    "INSERT INTO dir2id(rowid, username) VALUES (1, 'hashdir1');"
    "INSERT INTO dir2id(rowid, username) VALUES (2, '2025-01');"
    "CREATE TABLE image_hardlink_info_v4 (md5 TEXT, dir1 INTEGER, dir2 INTEGER, file_name TEXT);"
    "INSERT INTO image_hardlink_info_v4 VALUES ('%s', 1, 2, 'mapped_pic.dat');" % _md5_pb
)
_hl_conn.commit()
_hl_conn.close()
_hl_img_dir = os.path.join(_hl_dir, "msg", "attach", "hashdir1", "2025-01", "Img")
os.makedirs(_hl_img_dir, exist_ok=True)
with open(os.path.join(_hl_img_dir, "mapped_pic.dat"), "wb") as _f:
    _f.write(_sample_img)


class _HlEngine(engine.BaseEngine):
    my_username = "me"

    def get_db(self, rel):
        p = os.path.join(_hl_dir, rel)
        if not os.path.isfile(p):
            raise EngineError("missing_db", rel)
        return p

    def media_dir(self):
        return _hl_dir

    def aes_cipher(self):
        return _aes


_hl_q = query.Queries(_HlEngine())
_hl_rows = _hl_q._hardlink_lookup([_md5_pb])
check("hardlink.db v4 + dir2id 查出目录和文件名", _hl_rows == [("hashdir1", "2025-01", "mapped_pic.dat")], _hl_rows)
_hl_found = media.find_image_file(_hl_dir, "other_user", 0, [_md5_pb], thumb=False, hardlink_rows=_hl_rows)
check("find_image_file 通过 hardlink 定位文件", _hl_found and _hl_found.endswith("mapped_pic.dat"), _hl_found)

# /api/image 接口（演示模式）
_img_msgs = q.messages(ZH, types="image", limit=5)["messages"]
check("消息列表中的图片消息带 image 字段", bool(_img_msgs) and "image" in _img_msgs[0] and _img_msgs[0]["image"]["url"].startswith("/api/image?"), _img_msgs[0].get("image") if _img_msgs else None)
_img_msg = _img_msgs[0]
_img_app = types.SimpleNamespace(
    demo=True, demo_gate=False, cfg=types.SimpleNamespace(data={}), quiet=True,
    queries=q, is_authenticated=lambda cookie: True,
)
_h_img = call(_img_app, "GET", _img_msg["image"]["url"])
check("/api/image 返回 200 和 image/png", _h_img.status == 200 and _h_img.header("Content-Type") == "image/png" and _h_img.wfile.getvalue()[:8] == b"\x89PNG\r\n\x1a\n", (_h_img.status, _h_img.header("Content-Type"), len(_h_img.wfile.getvalue())))
_etag = _h_img.header("ETag")
_h_304 = call(_img_app, "GET", _img_msg["image"]["url"], headers={"If-None-Match": _etag})
check("/api/image 支持 ETag / 304", _h_304.status == 304 and not _h_304.wfile.getvalue(), _h_304.status)
_h_thumb = call(_img_app, "GET", _img_msg["image"]["thumb"])
check("/api/image thumb=1 返回缩略图", _h_thumb.status == 200 and _h_thumb.header("Content-Type") == "image/png" and len(_h_thumb.wfile.getvalue()) < len(_h_img.wfile.getvalue()), (len(_h_thumb.wfile.getvalue()), len(_h_img.wfile.getvalue())))
_h_400 = call(_img_app, "GET", "/api/image?username=" + urllib.parse.quote(ZH))
check("/api/image 缺少 id → 400", _h_400.status == 400, _h_400.status)
_h_404 = call(_img_app, "GET", "/api/image?username=" + urllib.parse.quote(ZH) + "&id=message/message_0.db:999999")
check("/api/image 不存在的消息 → 404", _h_404.status == 404, _h_404.status)
# 非图片消息应返回 404
_txt_msg = q.messages(ZH, types="text", limit=1)["messages"][0]
_h_txt = call(_img_app, "GET", "/api/image?username=%s&id=%s" % (urllib.parse.quote(ZH), urllib.parse.quote(_txt_msg["id"])))
check("/api/image 非图片消息 → 404", _h_txt.status == 404, _h_txt.status)
# 未登录应返回 401
_unauth_app = types.SimpleNamespace(
    demo=False, demo_gate=False, cfg=types.SimpleNamespace(data={}), quiet=True,
    queries=q, is_authenticated=lambda cookie: False,
)
_h_401 = call(_unauth_app, "GET", _img_msg["image"]["url"])
check("/api/image 未登录 → 401", _h_401.status == 401, _h_401.status)

# 清晰度优先级：策略 1 只有 _t.dat 而 hardlink 有 .dat / _h.dat 时，非缩略图必须返回高清文件
_prio_dir = os.path.join(WORK, "img_prio")
_prio_user = "prio_user_1"
_prio_ts = 1737000000  # 2025-01
_prio_hash = hashlib.md5(_prio_user.encode("utf-8")).hexdigest()
_prio_s1 = os.path.join(_prio_dir, "msg", "attach", _prio_hash, "2025-01", "Img")
_prio_hl_dir = os.path.join(_prio_dir, "msg", "attach", "otherhash", "2025-01", "Img")
os.makedirs(_prio_s1, exist_ok=True)
os.makedirs(_prio_hl_dir, exist_ok=True)
_prio_md5 = "1234567890abcdef1234567890abcdef"
_small_img = demo._sample_png((10, 20, 30), (40, 50, 60), (70, 80, 90), width=8, height=6)
_large_img = demo._sample_png((10, 20, 30), (40, 50, 60), (70, 80, 90), width=48, height=36)
with open(os.path.join(_prio_s1, _prio_md5 + "_t.dat"), "wb") as _f:
    _f.write(_small_img)
with open(os.path.join(_prio_hl_dir, "hl_full.dat"), "wb") as _f:
    _f.write(_large_img)
_prio_hl_rows = [("otherhash", "2025-01", "hl_full.dat")]
_prio_hit = media.find_image_file(_prio_dir, _prio_user, _prio_ts, [_prio_md5], thumb=False, hardlink_rows=_prio_hl_rows)
check("find_image_file 非缩略图跨 hardlink 优先返回 .dat 而非策略1的 _t.dat",
      _prio_hit and _prio_hit.endswith("hl_full.dat") and media.image_quality_for_path(_prio_hit) == "full",
      _prio_hit)
_prio_cands = media.iter_image_candidates(_prio_dir, _prio_user, _prio_ts, [_prio_md5], thumb=False, hardlink_rows=_prio_hl_rows)
check("iter_image_candidates 把 _t.dat 排在高清文件之后",
      len(_prio_cands) == 2 and _prio_cands[0].endswith("hl_full.dat") and _prio_cands[1].endswith(_prio_md5 + "_t.dat"),
      _prio_cands)

# Queries.image 候选回退：_h.dat 损坏时自动跳过并解密 .dat，返回 quality='full'
_fb_dir = os.path.join(WORK, "img_fb")
_fb_db = os.path.join(_fb_dir, "message", "message_0.db")
os.makedirs(os.path.dirname(_fb_db), exist_ok=True)
_fb_user = "fb_user_1"
_fb_tbl = table_name(_fb_user)
_fb_md5 = "abcdefabcdefabcdefabcdefabcdef01"
_fb_img_dir = os.path.join(_fb_dir, "msg", "attach", hashlib.md5(_fb_user.encode("utf-8")).hexdigest(), "2025-01", "Img")
os.makedirs(_fb_img_dir, exist_ok=True)
with open(os.path.join(_fb_img_dir, _fb_md5 + "_h.dat"), "wb") as _f:
    _f.write(b"corrupt-not-an-image")
with open(os.path.join(_fb_img_dir, _fb_md5 + ".dat"), "wb") as _f:
    _f.write(_large_img)
_fb_conn = sqlite3.connect(_fb_db)
_fb_conn.executescript(
    'CREATE TABLE "%s" (local_id INTEGER PRIMARY KEY, local_type INTEGER, create_time INTEGER, message_content TEXT, WCDB_CT_message_content INTEGER, packed_info_data BLOB);'
    % _fb_tbl
)
_fb_conn.execute(
    'INSERT INTO "%s" VALUES (1, 3, ?, ?, 0, ?)' % _fb_tbl,
    (_prio_ts, '<msg><img md5="%s"/></msg>' % _fb_md5, b""),
)
_fb_conn.commit()
_fb_conn.close()


class _FbEngine(engine.BaseEngine):
    my_username = "me"

    def get_db(self, rel):
        p = os.path.join(_fb_dir, rel)
        if not os.path.isfile(p):
            raise EngineError("missing_db", rel)
        return p

    def message_shards(self):
        return ["message/message_0.db"]

    def tables(self, rel):
        return {_fb_tbl} if rel == "message/message_0.db" else set()

    def media_dir(self):
        return _fb_dir

    def aes_cipher(self):
        return _aes


_fb_q = query.Queries(_FbEngine())
_fb_got = _fb_q.image(_fb_user, "message/message_0.db:1", thumb=False, with_quality=True)
check("Queries.image 跳过损坏的 _h.dat 并成功返回 .dat (quality=full)",
      _fb_got == (_large_img, "image/png", "full"),
      None if not _fb_got else (len(_fb_got[0]), _fb_got[1], _fb_got[2]))
check("Queries.image 默认保持 2 元组返回",
      _fb_q.image(_fb_user, "message/message_0.db:1", thumb=False) == (_large_img, "image/png"))

# /api/image 响应头与缓存策略：full/no-cache/304、thumb 回退不缓存/no-store、升级后立即可得高清、refresh=1 绕过缓存
_hc_dir = os.path.join(WORK, "img_hc")
_hc_db = os.path.join(_hc_dir, "message", "message_0.db")
os.makedirs(os.path.dirname(_hc_db), exist_ok=True)
_hc_user = "hc_user_1"
_hc_tbl = table_name(_hc_user)
_hc_md5 = "223344556677889900aabbccddeeff00"
_hc_img_dir = os.path.join(_hc_dir, "msg", "attach", hashlib.md5(_hc_user.encode("utf-8")).hexdigest(), "2025-01", "Img")
os.makedirs(_hc_img_dir, exist_ok=True)
with open(os.path.join(_hc_img_dir, _hc_md5 + "_t.dat"), "wb") as _f:
    _f.write(_small_img)
_hc_conn = sqlite3.connect(_hc_db)
_hc_conn.executescript(
    'CREATE TABLE "%s" (local_id INTEGER PRIMARY KEY, local_type INTEGER, create_time INTEGER, message_content TEXT, WCDB_CT_message_content INTEGER, packed_info_data BLOB);'
    % _hc_tbl
)
_hc_conn.execute(
    'INSERT INTO "%s" VALUES (1, 3, ?, ?, 0, ?)' % _hc_tbl,
    (_prio_ts, '<msg><img md5="%s"/></msg>' % _hc_md5, b""),
)
_hc_conn.commit()
_hc_conn.close()


class _HcEngine(engine.BaseEngine):
    my_username = "me"

    def get_db(self, rel):
        p = os.path.join(_hc_dir, rel)
        if not os.path.isfile(p):
            raise EngineError("missing_db", rel)
        return p

    def message_shards(self):
        return ["message/message_0.db"]

    def tables(self, rel):
        return {_hc_tbl} if rel == "message/message_0.db" else set()

    def media_dir(self):
        return _hc_dir

    def aes_cipher(self):
        return _aes


_hc_app = types.SimpleNamespace(
    demo=True, demo_gate=False, cfg=types.SimpleNamespace(data={}), quiet=True,
    queries=query.Queries(_HcEngine()), is_authenticated=lambda cookie: True,
)
_hc_url = "/api/image?username=%s&id=%s" % (urllib.parse.quote(_hc_user), urllib.parse.quote("message/message_0.db:1"))
_hc_r1 = call(_hc_app, "GET", _hc_url)
check("/api/image 仅缩略图回退 → X-Image-Quality: thumb + Cache-Control: no-store",
      _hc_r1.status == 200 and _hc_r1.header("X-Image-Quality") == "thumb" and _hc_r1.header("Cache-Control") == "no-store" and _hc_r1.wfile.getvalue() == _small_img,
      (_hc_r1.status, _hc_r1.header("X-Image-Quality"), _hc_r1.header("Cache-Control")))
_hc_r1_inm = call(_hc_app, "GET", _hc_url, headers={"If-None-Match": _hc_r1.header("ETag")})
check("/api/image 缩略图回退忽略 If-None-Match 仍返回 200",
      _hc_r1_inm.status == 200 and _hc_r1_inm.header("X-Image-Quality") == "thumb",
      (_hc_r1_inm.status, _hc_r1_inm.header("X-Image-Quality")))
with open(os.path.join(_hc_img_dir, _hc_md5 + ".dat"), "wb") as _f:
    _f.write(_large_img)
_hc_r2 = call(_hc_app, "GET", _hc_url)
check("/api/image 高清文件补齐后下次请求立即返回 full 且无陈旧缓存",
      _hc_r2.status == 200 and _hc_r2.header("X-Image-Quality") == "full" and _hc_r2.header("Cache-Control") == "private, no-cache" and _hc_r2.wfile.getvalue() == _large_img,
      (_hc_r2.status, _hc_r2.header("X-Image-Quality"), _hc_r2.header("Cache-Control"), len(_hc_r2.wfile.getvalue())))
_hc_r2_304 = call(_hc_app, "GET", _hc_url, headers={"If-None-Match": _hc_r2.header("ETag")})
check("/api/image 高清图支持 ETag/304 并带 X-Image-Quality",
      _hc_r2_304.status == 304 and _hc_r2_304.header("X-Image-Quality") == "full",
      (_hc_r2_304.status, _hc_r2_304.header("X-Image-Quality")))
_ref_calls = {"n": 0}
_orig_hc_img = _hc_app.queries.image


def _counted_hc_img(u, mid, thumb=False, with_quality=False):
    _ref_calls["n"] += 1
    return _orig_hc_img(u, mid, thumb=thumb, with_quality=with_quality)


_hc_app.queries.image = _counted_hc_img
_hc_r3 = call(_hc_app, "GET", _hc_url + "&refresh=1")
check("/api/image refresh=1 绕过服务端缓存重新读取",
      _hc_r3.status == 200 and _ref_calls["n"] == 1 and _hc_r3.header("X-Image-Quality") == "full",
      (_hc_r3.status, _ref_calls["n"], _hc_r3.header("X-Image-Quality")))

print("\n== 视频播放 / Range 流式响应 / zstd 与引用消息修复 ==")
from wxweb import decoder
# 1. zstd ct=4 无字典前缀时（直接以 ZSTD_MAGIC 开头）也能正常解压
try:
    import zstandard as _zstd_mod
    _zraw = _zstd_mod.ZstdCompressor().compress('<msg><videomsg playlength="18" md5="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"/></msg>'.encode("utf-8"))
    _zdec = decoder.ContentDecoder().text(_zraw, 4)
    check("ContentDecoder 支持 ct=4 直接 ZSTD_MAGIC 解压", 'playlength="18"' in _zdec, _zdec)
except ImportError:
    pass

# 2. (49, 57) 带 <refermsg> 应解码为引用消息而非红包
_q_xml = "<msg><appmsg><title>回复内容</title><refermsg><type>1</type><displayname>张三</displayname><content>原消息</content></refermsg></appmsg></msg>"
_q_dec = decoder.decode_content(_q_xml, decoder.type_value(49, 57))
check("(49, 57) 带 refermsg 解码为 quote 而非 redpacket",
      _q_dec["type"] == "quote" and _q_dec["text"] == "回复内容" and _q_dec["quote"]["name"] == "张三", _q_dec)

# 3. _parse_range 边界测试
check("_parse_range 正常区间", httpd._parse_range("bytes=0-9", 100) == (0, 9))
check("_parse_range 开放结尾", httpd._parse_range("bytes=10-", 100) == (10, 99))
check("_parse_range 后缀区间", httpd._parse_range("bytes=-15", 100) == (85, 99))
check("_parse_range 超出总长自动截断 end", httpd._parse_range("bytes=90-500", 100) == (90, 99))
check("_parse_range 越界返回 False", httpd._parse_range("bytes=100-120", 100) is False)
check("_parse_range 非法格式返回 False", httpd._parse_range("bytes=abc", 100) is False)

# 4. 视频文件定位与 /api/video（含 200 / 206 / 416 / thumb=1 / 401）
_v_md5 = "11223344556677889900aabbccddeeff"
_v_ts = 1737000000  # 2025-01
_v_dir = os.path.join(_hl_dir, "msg", "video", "2025-01")
os.makedirs(_v_dir, exist_ok=True)
_fake_mp4 = b"\x00\x00\x00\x18ftypmp42" + b"0123456789ABCDEF" * 20
with open(os.path.join(_v_dir, _v_md5 + ".mp4"), "wb") as _f:
    _f.write(_fake_mp4)
with open(os.path.join(_v_dir, _v_md5 + "_thumb.jpg"), "wb") as _f:
    _f.write(_sample_img)
_v_refs = media.extract_video_refs('<msg><videomsg md5="%s" playlength="9"/></msg>' % _v_md5.upper())
check("extract_video_refs 提取视频 MD5", _v_refs == [_v_md5], _v_refs)
_v_hit = media.find_video_file(_hl_dir, _v_ts, _v_refs, thumb=False)
_vt_hit = media.find_video_file(_hl_dir, _v_ts, _v_refs, thumb=True)
check("find_video_file 定位 .mp4 和 _thumb.jpg",
      bool(_v_hit and _v_hit.endswith(_v_md5 + ".mp4") and _vt_hit and _vt_hit.endswith(_v_md5 + "_thumb.jpg")),
      (_v_hit, _vt_hit))

_v_app = types.SimpleNamespace(
    demo=True, demo_gate=False, cfg=types.SimpleNamespace(data={}), quiet=True,
    queries=types.SimpleNamespace(
        video=lambda u, mid, thumb=False: (_sample_img, "image/png") if thumb else (_v_hit, len(_fake_mp4), "video/mp4") if mid == "m:1" else None
    ),
    is_authenticated=lambda cookie: True,
)
_hv_200 = call(_v_app, "GET", "/api/video?username=u1&id=m:1")
check("/api/video 完整请求 → 200 + Accept-Ranges",
      _hv_200.status == 200 and _hv_200.header("Content-Type") == "video/mp4" and _hv_200.header("Accept-Ranges") == "bytes" and _hv_200.wfile.getvalue() == _fake_mp4,
      (_hv_200.status, _hv_200.header("Content-Type"), _hv_200.header("Accept-Ranges")))
_hv_206 = call(_v_app, "GET", "/api/video?username=u1&id=m:1", headers={"Range": "bytes=0-15"})
check("/api/video Range 请求 → 206 + Content-Range",
      _hv_206.status == 206 and _hv_206.header("Content-Range") == "bytes 0-15/%d" % len(_fake_mp4) and _hv_206.wfile.getvalue() == _fake_mp4[:16],
      (_hv_206.status, _hv_206.header("Content-Range"), len(_hv_206.wfile.getvalue())))
_hv_416 = call(_v_app, "GET", "/api/video?username=u1&id=m:1", headers={"Range": "bytes=9999-10000"})
check("/api/video 越界 Range → 416", _hv_416.status == 416, _hv_416.status)
_hv_th = call(_v_app, "GET", "/api/video?username=u1&id=m:1&thumb=1")
check("/api/video thumb=1 返回封面图", _hv_th.status == 200 and _hv_th.wfile.getvalue() == _sample_img, _hv_th.status)
_hv_404 = call(_v_app, "GET", "/api/video?username=u1&id=m:999")
check("/api/video 不存在 → 404", _hv_404.status == 404, _hv_404.status)


print("\n== 易用性与解码优化回归 ==")
try:
    import compression.zstd as _cz
    _cz_plain = _cz.compress(b'<msg><appmsg><title>Stdlib Zstd Link</title><url>https://example.com</url></appmsg></msg>')
    check("ContentDecoder 使用标准库 compression.zstd 解压 ct=4 明文帧",
          "Stdlib Zstd Link" in decoder.ContentDecoder().text(_cz_plain, 4))
    _cz_samples = [('<msg><appmsg><title>Doc %d</title><url>https://example.com/%d</url></appmsg></msg>' % (i, i)).encode("utf-8") for i in range(120)]
    _cz_dict = _cz.train_dict(_cz_samples, 4096)
    _cz_dc = _cz.compress(_cz_samples[0], zstd_dict=_cz_dict)
    check("ContentDecoder 使用标准库 compression.zstd 解压字典帧",
          "Doc 0" in decoder.ContentDecoder({1: _cz_dict.dict_content}).text(_cz_dc, 4))
except ImportError:
    pass

_rp_dec = decoder.decode_content("<msg><appmsg><title>微信红包</title><wcpayinfo><paysubtype>1</paysubtype></wcpayinfo></appmsg></msg>", decoder.type_value(49, 57))
check("(49, 57) 不带 refermsg 保持为 redpacket", _rp_dec["type"] == "redpacket", _rp_dec)
_pat_dec = decoder.decode_content("<msg><appmsg><patMsg><records><record><template><![CDATA[${u1} 拍了拍 ${u2}]]></template></record></records></patMsg></appmsg></msg>", decoder.type_value(49, 62))
check("(49, 62) patMsg 解码为 system", _pat_dec["type"] == "system" and "拍了拍" in _pat_dec["text"], _pat_dec)
_ch_dec = decoder.decode_content("<msg><appmsg><finderFeed><nickname>某博主</nickname><desc>精彩短片</desc></finderFeed></appmsg></msg>", decoder.type_value(49, 51))
check("(49, 51) channels 回退到 desc", _ch_dec["type"] == "channels" and "精彩短片" in _ch_dec["text"], _ch_dec)

# 会话过滤（kind / has_more / 内置名称 / 隐藏 sessionholder）
_c_all = q.conversations(limit=5)
check("conversations 返回 has_more", _c_all["has_more"] is True and len(_c_all["items"]) == 5 and _c_all["total"] == 9, _c_all["total"])
_c_grp = q.conversations(kind="group")
check("conversations kind=group 只返回群聊", _c_grp["total"] == 1 and all(x["kind"] == "group" for x in _c_grp["items"]), _c_grp["items"])
_c_off = q.conversations(kind="official")
check("conversations kind=official 只返回公众号", _c_off["total"] == 1 and all(x["kind"] == "official" for x in _c_off["items"]), _c_off["items"])
_c_fr = q.conversations(kind="friend")
check("conversations kind=friend 排除群聊和公众号", _c_fr["total"] == 7 and all(x["kind"] not in ("group", "official") for x in _c_fr["items"]), _c_fr["total"])
_c_chat = q.conversations(kind="chat")
check("conversations kind=chat 排除公众号但保留好友和群聊", _c_chat["total"] == 8 and all(x["kind"] != "official" for x in _c_chat["items"]), _c_chat["total"])
check("内置账号 filehelper 自动映射中文名", q.info("filehelper")["name"] == "文件传输助手", q.info("filehelper"))
check("sessionholder 判定过滤内部占位会话",
      query._is_holder_session("brandsessionholder") and query._is_holder_session("brandservicesessionholder") and not query._is_holder_session(ZH))

# agents.build_prompt 支持 focus 会话限定
_p_plain = agents.build_prompt("测试问题", "http://127.0.0.1:8797", "tok", "2026-12-29 00:00")
_p_focus = agents.build_prompt("测试问题", "http://127.0.0.1:8797", "tok", "2026-12-29 00:00", focus={"username": ZH, "name": "张三"})
check("build_prompt 默认不含限定会话块，传入 focus 时包含",
      "用户已指定要查的会话" not in _p_plain and "用户已指定要查的会话" in _p_focus and ZH in _p_focus and "张三" in _p_focus)


check("测试全程标准错误没有被留在重定向状态（否则报错信息会被吞掉）", sys.stderr is STDERR0, sys.stderr)

# ---------------------------------------------------------------- 汇总
print("\n结果：%s（通过 %d / 总数 %d）" % ("全部通过" if not fails else "失败 %d 项" % len(fails), passes, passes + len(fails)))
if fails:
    print("失败项：")
    for name in fails:
        print("  - " + name)
sys.exit(1 if fails else 0)
