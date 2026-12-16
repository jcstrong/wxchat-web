# -*- coding: utf-8 -*-
"""接口测试：自己启动两个服务（演示模式、演示模式的首次设置流程），用真实的 HTTP 请求把接口走一遍。

    python3 tests/test_http.py

不读真实的微信数据和密钥文件；运行数据放在 /tmp/wxweb_http_ 开头的临时目录里，结束时删除。
"""
import http.cookiejar
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True
os.environ["HERMES_BIN"] = "/nonexistent/hermes"  # 接口测试起的是真实服务：别让它去检测这台机器上真的 hermes（HERMES_BIN 设了就只认它）
PY = sys.executable
ZH, GROUP, XRW = "wxid_zhang001", "88888888@chatroom", "fetch"

procs, dirs = [], []
fails, passes = [], 0


def check(name, cond, extra=""):
    global passes
    if cond:
        passes += 1
    else:
        fails.append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ((" ｜ " + str(extra)) if extra else ""))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Client:
    """带独立 Cookie 的一组请求。"""

    def __init__(self, port):
        self.base = "http://127.0.0.1:%d" % port
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, body=None, headers=None, raw=False, timeout=60):
        h = {"X-Requested-With": XRW}
        h.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            r = self.opener.open(req, timeout=timeout)
            out, status, head = r.read(), r.status, dict(r.headers)
        except urllib.error.HTTPError as e:
            out, status, head = e.read(), e.code, dict(e.headers)
        if raw:
            return status, out, head
        try:
            return status, json.loads(out or b"{}"), head
        except ValueError:
            return status, out, head

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, {} if body is None else body, **kw)

    def put(self, path, body=None, **kw):
        return self.call("PUT", path, {} if body is None else body, **kw)


def start(args, need_code=False, nofile=None):
    """启动一个服务并等它就绪；need_code 时把启动输出里的设置码读出来。
    nofile：给服务进程设“最多同时打开多少个文件”的上限，用来模拟 launchd 给用户服务的默认值 256。"""
    port = free_port()
    home = tempfile.mkdtemp(prefix="wxweb_http_", dir="/tmp")
    dirs.append(home)
    cmd = [PY, "-B", "server.py", "--listen", "127.0.0.1", "--port", str(port), "--home", home, "--quiet"] + args
    if nofile:
        cmd = ["/bin/sh", "-c", 'ulimit -n %d; exec "$0" "$@"' % nofile] + cmd
    p = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    procs.append(p)
    lines, code = [], []
    stop = threading.Event()

    def read():
        for line in p.stdout:
            lines.append(line)
            m = re.search(r"设置码[：:]\s*(\S+)", line)
            if m:
                code.append(m.group(1))
        stop.set()

    threading.Thread(target=read, daemon=True).start()
    c = Client(port)
    for _ in range(80):
        if p.poll() is not None:
            break
        try:
            if c.get("/api/status", timeout=2)[0] == 200 and (not need_code or code):
                return c, p, (code[0] if code else "")
        except Exception:
            pass
        time.sleep(0.25)
    print("服务没能启动。输出：\n" + "".join(lines)[-1500:])
    raise SystemExit(1)


def stop_all():
    for p in procs:
        if p.poll() is None:
            p.terminate()
    for p in procs:
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
    for d in dirs:
        shutil.rmtree(d, True)


def q(path):
    return urllib.parse.quote(path, safe="/?=&%")


def ask(c, text, context=None):
    s, d, _ = c.post("/api/queries", {"text": text, "context": context or {}})
    assert s == 202, (s, d)
    for _ in range(200):
        s, d, _ = c.get("/api/queries/%s?wait=20" % d["id"])
        if s != 200 or d.get("status") != "working":
            break
    return d


try:
    # ================================================================ 演示模式（不用登录）
    c, p, _ = start(["--demo"])
    port = int(c.base.rsplit(":", 1)[1])
    print("== 演示模式：%s ==" % c.base)

    s, d, hd = c.get("/api/status")
    check("状态接口", s == 200 and d["setup"] and d["demo"] and d["authenticated"] and d["agent_mode"] == "off" and d["port"] == port and "setup_code_required" in d, d.get("agent_mode"))

    print("== 页面与静态文件 ==")
    s, body, hd = c.get("/", raw=True)
    check("首页", s == 200 and b"<!doctype html>" in body and "Content-Security-Policy" in hd and "frame-ancestors 'none'" in hd["Content-Security-Policy"])
    check("首页不引用任何外部脚本、样式或内联脚本", b"<script type=\"module\" src=\"/js/app.js\">" in body and not re.search(rb"<script(?![^>]*\bsrc=)", body) and b"onload=" not in body and b"onclick=" not in body)
    for path in ["/app.css", "/js/app.js", "/js/settings.js", "/favicon.svg"]:
        s, body, hd = c.get(path, raw=True)
        check("静态文件 %s" % path, s == 200 and hd.get("Cache-Control") == "no-cache" and ("text/javascript" in hd.get("Content-Type", "")) == path.endswith(".js"), "%s %s" % (s, hd.get("Content-Type", "")[:30]))
    for bad in ["/../server.py", "/js/../../server.py", "/%2e%2e/wxweb/config.py", "/data/config.json", "/server.py", "/wxweb/app.py"]:
        s, body, _ = c.get(bad, raw=True)
        check("越界路径 %s 读不到文件" % bad, s == 404 or (s == 200 and body.startswith(b"<!doctype html>")), s)
    s, body, _ = c.get("/.git/config", raw=True)
    check("没有扩展名的路径回的是首页，不是那个文件", s == 200 and body.startswith(b"<!doctype html>") and b"repositoryformatversion" not in body)
    s, d, _ = c.get("/api/no-such-endpoint")
    check("不存在的接口 → 404", s == 404 and d["error"]["code"] == "not_found")
    s, d, _ = c.get("/api/conversations", headers={"Host": "evil.example.com:1234"})
    check("Host 不在允许范围 → 400 bad_host", s == 400 and d["error"]["code"] == "bad_host", s)
    s, d, _ = c.get("/api/conversations", headers={"Host": "localhost:%d" % port})
    check("Host 是 localhost → 放行", s == 200)

    print("== 会话、翻页、搜索 ==")
    s, d, _ = c.get("/api/conversations")
    names = [x["name"] for x in d["items"]]
    check("会话列表", s == 200 and d["total"] == 9, names[:4])
    s, d, _ = c.get("/api/conversations?q=" + q("张"))
    check("会话列表按关键词过滤", s == 200 and len(d["items"]) == 1)
    s, d, _ = c.get("/api/conversations/" + q(GROUP))
    check("会话概况（群聊）", s == 200 and d["is_group"] and d["stats"]["count"] == 10 and "now" in d)
    s, d, _ = c.get("/api/messages?username=%s&limit=5" % ZH)
    check("最新一页", s == 200 and len(d["messages"]) == 5 and not d["newer"]["has_more"] and d["older"]["has_more"] and d["messages"][-1]["time"].startswith("2026-11-29"), d["messages"][-1]["time"])
    cur = d["older"]["cursor"]
    s, d, _ = c.get("/api/messages?username=%s&limit=5&cursor=%s&direction=older" % (ZH, q(cur)))
    check("加载更早的消息", s == 200 and len(d["messages"]) == 5 and d["older"]["has_more"])
    cur = d["newer"]["cursor"]
    s, d, _ = c.get("/api/messages?username=%s&limit=5&cursor=%s&direction=newer" % (ZH, q(cur)))
    check("加载后续的消息", s == 200 and len(d["messages"]) == 5)
    s, d, _ = c.get("/api/messages?username=%s" % q("nobody_here"))
    check("没有消息的会话 → 空页", s == 200 and d["messages"] == [] and not d["older"]["has_more"])
    s, d, _ = c.get("/api/messages")
    check("缺少 username → 400", s == 400 and d["error"]["code"] == "bad_request")
    s, d, _ = c.get("/api/messages?username=%s&cursor=abc&direction=older" % ZH)
    check("游标格式不对 → 400 bad_cursor", s == 400 and d["error"]["code"] == "bad_cursor")
    s, d, _ = c.get("/api/messages?username=%s&limit=200&types=file" % ZH)
    check("类型筛选", s == 200 and len(d["messages"]) == 1 and d["messages"][0]["file"]["name"] == "Q4预算表.xlsx")
    s, d, _ = c.get("/api/messages/search?username=%s&q=%s" % (ZH, q("预算")))
    check("会话内搜索", s == 200 and len(d["messages"]) == 34, len(d["messages"]))
    s, d, _ = c.get("/api/search?q=" + q("火锅"))
    check("全局搜索", s == 200 and d["messages"][0]["conversation"]["name"] == "王五")
    s, d, _ = c.get("/api/files")
    check("文件列表", s == 200 and d["files"] and d["files"][0]["file"]["name"])
    s, d, _ = c.get("/api/files?kinds=image,video&limit=5")
    check("图片视频列表", s == 200 and len(d["files"]) == 5)
    s, d, _ = c.get("/api/contacts?q=" + q("小李"))
    check("联系人搜索", s == 200 and len(d["contacts"]) == 3)
    s, body, hd = c.get("/api/avatar/" + ZH, raw=True)
    check("头像", s == 200 and hd.get("Content-Type") == "image/png" and body[:4] == b"\x89PNG", "%d 字节" % len(body))
    s, body, hd = c.get("/api/avatar/" + ZH, raw=True, headers={"If-None-Match": hd.get("ETag", "")})
    check("头像没变 → 304", s == 304)
    s, d, _ = c.get("/api/avatar/nobody_here")
    check("没有头像 → 404", s == 404)

    print("== 问答 ==")
    c.post("/api/queries/clear")
    r = ask(c, "我和张三最早一次聊天是什么时候")
    res = r["result"]
    check("问答：最早聊天", r["status"] == "done" and res["type"] == "answer" and "2024-03-18 21:07" in res["main"] and res["by"] == "builtin" and "elapsed" in res)
    check("问答结果里不带内部字段", not any(k.startswith("_") for k in res))
    s, pg, _ = c.get("/api/queries/%s/messages?direction=newer" % r["id"])
    check("问答结果里往后翻（接口）：结果没有游标时，从它的起点取一页", s == 200 and len(pg["messages"]) == 50 and pg["messages"][0]["id"] == res["first"][0]["id"])
    thread = res["thread"]
    s, pg, _ = c.get("/api/messages?" + urllib.parse.urlencode({"username": thread["username"], "around_ts": 0, "limit": 5}))
    check("问答结果对应的会话能按起点取消息", s == 200 and pg["messages"][0]["time"].startswith("2024-03-18 21:07"))
    r = ask(c, "查 2026-09-10 和张三的聊天记录")
    res = r["result"]
    check("问答：某天记录", res["type"] == "messages" and res["count"] == 10 and all(m["date"] == "2026-09-10" for m in res["messages"]))
    s, pg, _ = c.get("/api/queries/%s/messages?direction=older" % r["id"])
    check("问答结果里往前翻（接口）：不越出那一天的范围", s == 200 and pg["messages"] == [])
    check("某天的记录带了范围，游标仍然可用", res["older"]["cursor"] and res["newer"]["cursor"] and res["thread"]["from_ts"] and res["thread"]["until_ts"])
    s, pg, _ = c.get("/api/messages?username=%s&cursor=%s&direction=newer&limit=50" % (ZH, q(res["newer"]["cursor"])))
    check("不带范围、直接用游标往后翻：能越过那一天（网页上“加载后续的消息”的做法）", s == 200 and len(pg["messages"]) == 35 and pg["messages"][0]["date"] == "2026-09-11", "%d 条，%s → %s" % (len(pg["messages"]), pg["messages"][0]["date"], pg["messages"][-1]["date"]))
    r = ask(c, "查 2026-12-04 产品讨论组的聊天记录")  # 写明日期：演示数据是固定日期，写“上周五”会随日历失效
    check("问答：群聊某天记录", r["result"]["type"] == "messages" and r["result"]["contact"]["is_group"] and r["result"]["count"] == 8)
    r = ask(c, "小李上周发我的文件")
    res = r["result"]
    check("问答：重名时让你选", res["type"] == "choice" and len(res["options"]) == 3)
    s, d, _ = c.post("/api/queries/%s/choose" % r["id"], {"id": "not-an-option"})
    check("选了不在候选里的 → 400", s == 400)
    s, d, _ = c.post("/api/queries/%s/choose" % r["id"], {"id": "wxid_liming01"})
    check("选一个联系人 → 202，产生新的问题", s == 202 and d["status"] == "working" and d["context"]["parent"] == r["id"])
    for _ in range(100):
        s, full, _ = c.get("/api/queries/" + d["id"])
        if full["status"] != "working":
            break
        time.sleep(0.1)
    check("选完给出文件", full["result"]["type"] == "files" and [f["file"]["name"] for f in full["result"]["files"]] == ["评审会议纪要.docx", "设计稿_1210.zip", "需求清单_v2.xlsx", "Q3复盘.pdf"])
    r = ask(c, "帮我总结上周和老板聊了什么")
    check("问答：复杂问题 → 提示接入 agent", r["result"]["type"] == "need_agent")
    r = ask(c, "帮助")
    check("问答：帮助", r["result"]["type"] == "answer" and r["result"].get("clickable") is True)
    r = ask(c, "张三提到报销的消息")
    check("问答：没有匹配", r["result"]["type"] == "messages" and r["result"]["count"] == 0)
    s, d, _ = c.get("/api/queries")
    check("问答历史", s == 200 and [x["type"] for x in d["queries"]] == ["messages", "answer", "need_agent", "files", "choice", "messages", "messages", "answer"], [x["type"] for x in d["queries"]])
    first = d["queries"][0]["id"]
    s, d, _ = c.call("DELETE", "/api/queries/" + first)
    s, d, _ = c.get("/api/queries")
    check("删除一条历史", len(d["queries"]) == 7)
    s, d, _ = c.get("/api/queries/deadbeef")
    check("不存在的问题 → 404 not_found", s == 404 and d["error"]["code"] == "not_found", "%s %s" % (s, d))
    s, d, _ = c.post("/api/queries", {"text": "   "})
    check("空问题 → 400", s == 400)

    print("== 防跨站、令牌 ==")
    s, d, _ = c.call("POST", "/api/queries/clear", {}, headers={"X-Requested-With": ""})
    check("缺少防跨站请求头 → 403", s == 403 and d["error"]["code"] == "forbidden")
    s, d, _ = c.call("PUT", "/api/settings", {"cache_idle_minutes": 30}, headers={"X-Requested-With": ""})
    check("PUT 也需要请求头", s == 403)
    s, d, _ = c.get("/api/settings")
    token = d["agent_token"]
    check("设置接口", s == 200 and len(token) == 48 and "password_hash" not in d["settings"] and d["settings"]["allowed_hosts"] == [] and d["settings"]["agent"]["remote"] is False)
    s, d, _ = c.get("/api/agent/tools/search_all?q=x", headers={"Authorization": "Bearer wrong"})
    check("错误令牌 → 401", s == 401)
    s, d, _ = c.get("/api/agent/tools/no_such_tool", headers={"Authorization": "Bearer " + token})
    check("未知工具 → 404", s == 404)
    s, d, _ = c.get("/api/agent/tools/conversations", headers={"Authorization": "Bearer " + token})
    check("agent 工具：会话列表", s == 200 and d["total"] == 9 and "now" in d)
    s, d, _ = c.get("/api/agent/tools/messages?username=%s&limit=3" % ZH, headers={"Authorization": "Bearer " + token})
    check("agent 工具：取消息", s == 200 and len(d["messages"]) == 3)
    s, body, hd = c.get("/api/agent/protocol", raw=True, headers={"Authorization": "Bearer " + token})
    check("agent 协议说明", s == 200 and b"/api/agent/tools/" in body and "text/plain" in hd.get("Content-Type", ""), "%d 字节" % len(body))
    s, d, hd = c.get("/api/agent/next?wait=0", headers={"Authorization": "Bearer " + token})
    check("轮询模式：没有待处理问题 → 204", s == 204)
    s, d, _ = c.post("/api/settings/agent/rotate")
    new_token = d.get("token") if isinstance(d, dict) else ""
    check("重新生成令牌", s == 200 and len(new_token) == 48 and new_token != token)
    s, d, _ = c.get("/api/agent/tools/conversations", headers={"Authorization": "Bearer " + token})
    check("旧令牌立即失效", s == 401)
    s, d, _ = c.get("/api/agent/tools/conversations", headers={"Authorization": "Bearer " + new_token})
    check("新令牌可用", s == 200)
    s, d, _ = c.get("/api/settings/agent")
    check("agent 设置", s == 200 and d["mode"] == "off" and d["remote"] is False and "openclaw" in d and "hermes" in d and d["hermes"]["ok"] is False and d["poll"]["url"].endswith("/api/agent/next"))
    s, d, _ = c.put("/api/settings", {"allowed_hosts": "nas.example.com"})
    check("allowed_hosts 不是列表 → 400", s == 400)
    s, d, _ = c.put("/api/settings", {"allowed_hosts": ["nas.example.com"], "agent_remote": True})
    check("保存允许的主机名和远程 agent 开关", s == 200 and d["ok"] and not d["restart_required"])
    s, d, _ = c.get("/api/conversations", headers={"Host": "nas.example.com:%d" % port})
    check("允许的主机名可以通过 Host 校验", s == 200)
    s, d, _ = c.get("/api/agent/protocol", headers={"Host": "nas.example.com:%d" % port})
    check("没带令牌仍然不行", s == 401)
    s, d, _ = c.get("/api/engine/status")
    check("数据源状态", s == 200 and d["engine"]["engine"] == "demo" and d["engine"]["index"]["ready"] and "supervised" in d)

    # ================================================================ 首次设置 → 登录（演示数据）
    c2, p2, code = start(["--demo-first-run"], need_code=True)
    print("\n== 首次设置流程：%s ==" % c2.base)
    s, d, _ = c2.get("/api/status")
    check("未设置：状态接口可用、需要设置码", s == 200 and d["setup"] is False and d["setup_code_required"] is True and d["authenticated"] is False)
    s, d, _ = c2.get("/api/conversations")
    check("未登录读数据 → 401", s == 401)
    s, d, _ = c2.post("/api/setup/detect")
    check("自动检测不带设置码 → 403", s == 403 and d["error"]["code"] == "bad_setup_code")
    s, d, _ = c2.post("/api/setup/detect", {"setup_code": "wrong"})
    check("设置码不对 → 403", s == 403)
    s, d, _ = c2.post("/api/setup/detect", {"setup_code": code})
    check("设置码正确：自动检测可用", s == 200 and "tailscale" in d)
    s, d, _ = c2.post("/api/auth/login", {"password": "whatever-123"})
    check("未设置时不能登录 → 403 not_setup", s == 403 and d["error"]["code"] == "not_setup")
    s, d, _ = c2.post("/api/setup", {"data_dir": "/demo/data", "key_file": "/demo/key.json", "password": "short"})
    check("设置不带设置码 → 403", s == 403)
    s, d, _ = c2.post("/api/setup", {"setup_code": code, "data_dir": "/demo/data", "key_file": "/demo/key.json", "password": "1234567"})
    check("密码 7 位 → 400", s == 400 and d["error"]["code"] == "bad_password")
    s, d, _ = c2.post("/api/setup", {"setup_code": code, "data_dir": "", "key_file": "", "password": "demo-pass-9"})
    check("路径为空 → 400", s == 400)
    s, d, _ = c2.post("/api/setup", {"setup_code": code, "data_dir": "/demo/data", "key_file": "/demo/key.json", "password": "demo-pass-9", "listen_host": "127.0.0.1", "port": int(c2.base.rsplit(":", 1)[1])})
    check("完成设置 → 200 并自动登录", s == 200 and d["ok"] and d["restart_required"] is False, d)
    s, d, _ = c2.get("/api/conversations")
    check("设置后能读数据", s == 200 and d["total"] == 9)
    s, d, _ = c2.get("/api/status")
    check("设置后：不再需要设置码", d["setup"] is True and d["setup_code_required"] is False and d["authenticated"] is True)
    s, d, _ = c2.post("/api/setup", {"setup_code": code, "data_dir": "/x", "key_file": "/y", "password": "attacker-pass"})
    check("设置完成后旧设置码不能再用 → 403，密码没被换", s == 403 and d["error"]["code"] in ("already_setup", "bad_setup_code"))
    c2.post("/api/auth/logout")
    check("密码仍然是完成设置时那一个", c2.post("/api/auth/login", {"password": "demo-pass-9"})[0] == 200)
    s, d, _ = c2.post("/api/auth/logout")
    check("退出登录", s == 200)
    s, d, _ = c2.get("/api/conversations")
    check("退出后读数据 → 401", s == 401)
    s, d, _ = c2.post("/api/auth/login", {"password": "attacker-pass"})
    check("别的密码登不进（没被上面的请求换掉）", s == 401)
    t0 = time.time()
    for i in range(3):
        c2.post("/api/auth/login", {"password": "wrong-pass-%d" % i})
    s, d, _ = c2.post("/api/auth/login", {"password": "demo-pass-9"})
    check("连续输错后，正确的密码也要先等一会儿（限速）", s == 200 and time.time() - t0 >= 6, "%.1f 秒" % (time.time() - t0))
    check("退出后再登录能读数据", c2.get("/api/conversations")[0] == 200)
    s, body, hd = c2.get("/", raw=True)
    check("设置完成后首页照常可取", s == 200 and b"<!doctype html>" in body)

    print("\n== 复审第二轮：数据库连接不随网络连接数增长（服务进程的文件数上限设为 256）==")
    c4, p4, _ = start(["--demo"], nofile=256)
    port4 = int(c4.base.rsplit(":", 1)[1])
    codes4, first_err = {}, None
    t0 = time.time()
    for i in range(400):  # urllib 每个请求用一条新的网络连接：以前每条连接都会留下一个永不关闭的数据库连接，250 条左右就用完名额
        s, d, _ = c4.get("/api/conversations?limit=3", timeout=20)
        codes4[s] = codes4.get(s, 0) + 1
        if s != 200 and first_err is None:
            first_err = "第 %d 个请求：%s" % (i + 1, (d.get("error") or {}).get("code") if isinstance(d, dict) else d)
    check("文件数上限 256 时，连续 400 条各自新建连接的请求全部成功", codes4.get(200) == 400, "%s ｜ %.1f 秒 ｜ %s" % (codes4, time.time() - t0, first_err))
    check("服务进程没有崩溃、还能继续响应", p4.poll() is None and c4.get("/api/status")[0] == 200)
    s, d, _ = c4.put("/api/settings", {"listen_host": "evil.example.com"})
    check("保存设置：监听地址不是 IPv4 地址 → 400 bad_listen_host", s == 400 and d["error"]["code"] == "bad_listen_host", (s, d))
    s, d, _ = c4.put("/api/settings", {"listen_host": "100.64.0.9", "port": port4})
    check("保存设置：IPv4 地址可以保存；地址变了会要求重启", s == 200 and d.get("restart_required") is True, (s, d))

    print("\n结果：%s（通过 %d / 总数 %d）" % ("全部通过" if not fails else "失败 %d 项" % len(fails), passes, passes + len(fails)))
finally:
    stop_all()
if fails:
    print("失败项：")
    for name in fails:
        print("  - " + name)
left = [d for d in dirs if os.path.isdir(d)]
if left:
    print("临时目录没有清理干净：%s" % left)
sys.exit(1 if fails or left else 0)
