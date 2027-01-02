# -*- coding: utf-8 -*-
"""HTTP 接口：静态页面 + JSON API。只用 Python 标准库。

访问控制分三层：
- public：无需登录（状态查询、首次设置、登录）。首次设置还必须带终端上打印的设置码
- user：  网页登录后（Cookie 会话）；改写类请求还必须带 X-Requested-With 请求头，防止跨站请求
- agent： 给 AI agent 用的接口，用 Bearer 令牌（长期令牌，或每个问题单独下发的一次性令牌）；默认只接受本机的连接

所有请求都先校验 Host 头（只接受 IP、localhost 和设置里允许的主机名），用来挡 DNS rebinding。
"""
import collections
import hashlib
import hmac
import ipaddress
import json
import os
import re
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import VERSION
from .config import parse_allowed_hosts
from .errors import EngineError
from .util import now_ts, parse_listen_host, rand_token, ts_to_str

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
MAX_BODY = 1 << 20
MIN_PASSWORD = 8  # 访问密码最短位数
COOKIE = "wxweb_session"
RETRY_LATER = ("not_ready", "index_failed", "busy", "copy_corrupt", "io")
MIME = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp", ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8", ".txt": "text/plain; charset=utf-8", ".woff2": "font/woff2", ".md": "text/plain; charset=utf-8",
}
CSP = ("default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
ROUTES = []
_AVATARS = {}
_IMAGES = collections.OrderedDict()
_IMAGES_LOCK = threading.Lock()
_IMAGES_BYTES = 0
_IMAGES_MAX = 64
_IMAGES_MAX_BYTES = 32 * 1024 * 1024
_SETUP_LOCK = threading.Lock()  # 把“判断是否已设置 → 校验 → 写盘”整段串起来，并发的两个首次设置请求不能都通过判断（S-1）


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def route(method, pattern, guard="user"):
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn, guard))
        return fn
    return deco


def _int(v, default=None):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _is_loopback(ip):
    """请求是不是从本机发来的。"""
    try:
        addr = ipaddress.ip_address(str(ip))
    except ValueError:
        return False
    mapped = getattr(addr, "ipv4_mapped", None)  # ::ffff:127.0.0.1 这种写法
    addr = mapped or addr
    return addr.is_loopback


def _host_of(value):
    """从 Host 头里取出主机名（小写、去掉端口）。"""
    v = str(value or "").strip().lower()
    if v.startswith("["):  # [::1]:8797
        end = v.find("]")
        return v[1:end] if end > 0 else ""
    if v.count(":") == 1:  # 名字:端口 / IPv4:端口
        return v.split(":", 1)[0]
    return v  # 没带端口；或者没加方括号的 IPv6


def _is_ip(host):
    try:
        return ipaddress.ip_address(host) is not None
    except ValueError:
        return False


def _allowed_hosts(app):
    hosts = app.cfg.data.get("allowed_hosts") if app.cfg is not None else None
    return [h for h in hosts if isinstance(h, str)] if isinstance(hosts, (list, tuple)) else []


def _require_setup_code(h):
    """首次设置接口的门槛（S-1）：请求体里必须带启动时打印在本机终端的设置码。
    排在其他所有校验前面：没有设置码的人连“路径存不存在”都不能试。"""
    want = str(getattr(h.app, "setup_code", None) or "")
    code = str(h.body.get("setup_code") or "")
    if not want or not code or not hmac.compare_digest(want.encode("utf-8"), code.encode("utf-8")):
        raise ApiError(403, "bad_setup_code", "设置码不对。设置码在启动服务的终端里（一行“设置码：…”），每次启动都会变。")


# ==================================================================== 处理请求
class Handler(BaseHTTPRequestHandler):
    server_version = "wxchat-web/" + VERSION
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30  # 空闲的连接、慢慢发的请求：30 秒后断开（M-4）
    app = None
    body = None

    def log_message(self, fmt, *args):  # noqa: A003 - 覆盖父类签名
        if self.app is not None and self.app.quiet:
            return
        sys.stderr.write("%s [%s] %s\n" % (self.client_address[0], self.log_date_time_string(), fmt % args))

    def log_error(self, fmt, *args):
        if self.app is None or not self.app.quiet:
            sys.stderr.write("%s [%s] %s\n" % (self.client_address[0], self.log_date_time_string(), fmt % args))

    def log_request(self, code="-", size="-"):
        """访问日志只记路径，不记查询串（L-8）：q= 后面是用户搜过的关键词，落到日志文件里就是明文。
        请求行本身没解析成功时（400 Bad request）还没有 path 属性：那种情况只记状态码，不能让日志把错误响应也搞挂。"""
        if self.app is not None and self.app.quiet:
            return
        self.log_message('"%s %s" %s %s', getattr(self, "command", "-"), urlsplit(getattr(self, "path", "") or "").path, code, size)

    def do_GET(self):
        self._handle("GET")

    do_HEAD = do_GET  # 代码里一直按“可能是 HEAD”处理，但以前没实现，实际返回 501（L-9）

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

    def _handle(self, method):
        try:
            self._route(method)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            # 对方断开了，或者读/写超时：没有可回复的对象，关掉连接就好
            self.close_connection = True
        except Exception:
            import traceback

            traceback.print_exc()
            try:
                self._json({"error": {"code": "internal", "message": "服务器内部错误"}}, 500)
            except OSError:
                pass

    def _route(self, method):
        self.body = None
        if not self._check_host():
            return
        parts = urlsplit(self.path)
        path = unquote(parts.path)
        if method in ("GET", "HEAD") and not path.startswith("/api/"):
            return self._static(path)
        params = {k: v[-1] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        for m, rx, fn, guard in ROUTES:
            if m != method:
                continue
            match = rx.match(path)
            if not match:
                continue
            if not self._guard(guard, method):
                return
            if method in ("POST", "PUT"):
                try:
                    self.body = self._read_json()
                except ApiError as e:
                    # 请求体太大 / 不是合法 JSON：直接回 4xx，而不是掉进兜底的 500（L-1）。
                    # 请求体没读完，剩下的字节会被当成下一个请求，所以这条连接不能再用
                    self.close_connection = True
                    self._json({"error": {"code": e.code, "message": e.message}}, e.status)
                    return
            try:
                fn(self, match, params)
            except ApiError as e:
                self._json({"error": {"code": e.code, "message": e.message}}, e.status)
            except EngineError as e:
                status = 404 if e.code == "not_found" else (503 if e.code in RETRY_LATER else 400)
                self._json({"error": {"code": e.code, "message": e.message}}, status)
            return
        self._json({"error": {"code": "not_found", "message": "接口不存在"}}, 404)

    def _check_host(self):
        """Host 头只接受 IP 字面量、localhost 和设置里允许的主机名（S-1）。
        恶意网页把自己的域名解析到 127.0.0.1（DNS rebinding）之后，带来的 Host 是它自己的域名，在这里被拒。"""
        host = _host_of(self.headers.get("Host"))
        if host and (host == "localhost" or _is_ip(host) or host in _allowed_hosts(self.app)):
            return True
        self._json({"error": {"code": "bad_host", "message": "不接受这个 Host。请用 IP 或 localhost 访问；要用主机名访问，先在设置里把它加进 allowed_hosts。"}}, 400)
        return False

    # ---------------------------------------------------------------- 响应工具
    def send_response(self, code, message=None):
        super().send_response(code, message)
        self._security()  # 所有响应（包括标准库生成的 400/501 错误页）都带安全头（L-9）

    def _security(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")

    def _json(self, obj, status=200, headers=None):
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD" and status != 204:
            self.wfile.write(body)

    def _read_json(self):
        length = _int(self.headers.get("Content-Length"), 0)
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ApiError(413, "too_large", "请求内容太大")
        raw = self.rfile.read(length)
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):  # RecursionError：嵌套得太深的 JSON
            raise ApiError(400, "bad_json", "请求内容不是合法的 JSON")
        if not isinstance(obj, dict):
            raise ApiError(400, "bad_json", "请求内容需要是 JSON 对象")
        return obj

    def _bearer(self):
        auth = self.headers.get("Authorization") or ""
        given = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        # 请求头按 latin-1 解码，可能带非 ASCII 字符；hmac.compare_digest 比较这种字符串会抛 TypeError（L-2）
        return given if given.isascii() else ""

    def _cookie(self, name):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return ""

    def _https(self):
        return (self.headers.get("X-Forwarded-Proto") or self.headers.get("X-Forwarded-Protocol") or "").lower() == "https"

    def _set_session(self):
        token = self.app.sessions.issue()
        cookie = "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d" % (COOKIE, token, 7 * 86400)
        if self._https():
            cookie += "; Secure"
        return {"Set-Cookie": cookie}

    def _authenticated(self):
        return self.app.is_authenticated(self._cookie(COOKIE))

    def _guard(self, kind, method):
        app = self.app
        if kind == "public":
            pass
        elif app.demo and not app.demo_gate and not _is_loopback(self.client_address[0]):
            # 演示模式不用登录，所以只对本机开放（M-5）：非本机的请求即使带着有效的令牌也不行
            self._json({"error": {"code": "unauthorized", "message": "演示模式只接受本机访问"}}, 401)
            return False
        elif kind in ("agent", "tools") and not _is_loopback(self.client_address[0]) and not (app.cfg.data.get("agent") or {}).get("remote"):
            # agent 接口只靠长期令牌，默认只让本机的 agent 调用（L-11）；要远程轮询得在设置里明确打开 agent.remote
            self._json({"error": {"code": "remote_disabled", "message": "agent 接口只接受本机的连接。需要远程 agent 时，请在设置里打开 agent_remote。"}}, 403)
            return False
        elif kind == "agent":
            expected = str(app.cfg.data.get("agent_token") or "")
            given = self._bearer()
            if not expected or not given or not hmac.compare_digest(expected, given):
                self._json({"error": {"code": "unauthorized", "message": "令牌无效"}}, 401)
                return False
        elif kind == "tools":
            # 一次性令牌（某个问题专用，15 分钟内有效，只能读）或长期令牌都可以
            given = self._bearer()
            if not app.qm.check_token(given):
                expected = str(app.cfg.data.get("agent_token") or "")
                if not expected or not given or not hmac.compare_digest(expected, given):
                    self._json({"error": {"code": "unauthorized", "message": "令牌无效或已过期"}}, 401)
                    return False
        elif not self._authenticated():
            self._json({"error": {"code": "unauthorized", "message": "请先登录"}}, 401)
            return False
        if method in ("POST", "PUT", "DELETE"):
            if (self.headers.get("X-Requested-With") or "").lower() not in ("fetch", "xmlhttprequest"):
                self._json({"error": {"code": "forbidden", "message": "缺少必要的请求头"}}, 403)
                return False
        return True

    def _static(self, path):
        base = os.path.realpath(WEB_DIR)
        rel = "index.html" if path == "/" else path.lstrip("/")
        full = os.path.realpath(os.path.join(base, rel))
        if (not full.startswith(base + os.sep) or not os.path.isfile(full)) and not os.path.splitext(rel)[1]:
            full = os.path.join(base, "index.html")  # 单页应用的路由都回首页
        if not full.startswith(base + os.sep) or not os.path.isfile(full):
            return self._json({"error": {"code": "not_found", "message": "页面不存在"}}, 404)
        try:
            with open(full, "rb") as f:
                data = f.read()
        except OSError:
            return self._json({"error": {"code": "not_found", "message": "页面不存在"}}, 404)
        is_html = full.endswith(".html")
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(os.path.splitext(full)[1].lower(), "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")  # 开发时脚本经常改：每次都向服务器确认，别让浏览器用旧文件
        if is_html:
            self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)


def _ts(v):
    return _int(v)


def _now():
    return {"ts": now_ts(), "time": ts_to_str(now_ts())}


# ==================================================================== 公开接口
@route("GET", r"/api/status", "public")
def h_status(h, m, p):
    app = h.app
    h._json({
        "version": VERSION, "demo": app.demo, "setup": app.is_setup(),
        "agent_mode": app.agent_mode(), "authenticated": h._authenticated(),
        "supervised": bool(getattr(app, "supervised", False)),  # 由服务管理器拉起：改了监听地址后会自己退出再被拉起
        "port": _int(getattr(app, "port", None) or app.cfg.data.get("port"), 8797),  # 首次设置向导里端口一栏的默认值（这次实际监听的端口）
        "setup_code_required": not app.is_setup(),  # 还没完成首次设置：设置接口需要终端上打印的设置码
    })


@route("POST", r"/api/setup/detect", "public")
def h_setup_detect(h, m, p):
    """首次设置时用：在本机常见位置找微信数据目录和密钥文件。要先带对设置码（S-1）。"""
    from . import engine

    app = h.app
    _require_setup_code(h)
    if app.is_setup():
        raise ApiError(403, "already_setup", "已经完成过设置")
    ip, host = engine.detect_tailscale()
    if host:
        app.allow_host(host)  # 以后用这个 MagicDNS 名访问时，要能通过 Host 校验
    h._json({"data_dirs": engine.detect_data_dirs(), "key_files": engine.detect_key_files(), "tailscale": {"ip": ip, "host": host}})


def _listen_target(app, body):
    """这次要监听的地址和端口：不合法直接 400。
    地址只接受 IPv4 字面量（L-14）。调用方把它排在所有校验的最前面，校验没过之前不改任何设置（L-13）。"""
    given = str(body.get("listen_host") or "").strip()
    host = given or str(app.cfg.data.get("listen_host") or "").strip() or "127.0.0.1"
    if parse_listen_host(host) is None:
        if given:
            raise ApiError(400, "bad_listen_host", "监听地址需要是一个 IPv4 地址（例如 127.0.0.1）")
        host = "127.0.0.1"  # 设置文件里存的地址不合法（被手改过）：回到只监听本机
    port = _int(body.get("port"), _int(app.cfg.data.get("port"))) or 8797
    if not 1024 <= port <= 65535:
        raise ApiError(400, "bad_port", "端口需要在 1024 到 65535 之间")
    return host, port


@route("POST", r"/api/setup", "public")
def h_setup(h, m, p):
    """首次设置：数据目录、密钥文件、访问密码、监听地址。要先带对设置码（S-1）。"""
    app = h.app
    _require_setup_code(h)
    if app.is_setup():
        raise ApiError(403, "already_setup", "已经完成过设置，请登录后在“设置”里修改")
    body = h.body
    password = str(body.get("password") or "")
    if len(password) < MIN_PASSWORD:
        raise ApiError(400, "bad_password", "访问密码至少 %d 位" % MIN_PASSWORD)
    data_dir = str(body.get("data_dir") or "").strip()
    key_file = str(body.get("key_file") or "").strip()
    my_username = str(body.get("my_username") or "").strip()
    host, port = _listen_target(app, body)
    bound = h.server.server_address
    restart = host != bound[0] or port != bound[1]
    with _SETUP_LOCK:
        # 锁内再判断一次：并发的两个请求里，只有一个能走到写盘，后到的那个在这里被拒
        if app.is_setup():
            raise ApiError(403, "already_setup", "已经完成过设置，请登录后在“设置”里修改")
        if app.demo_gate:
            # 演示：只检查有没有填，不真的去读微信数据。后面的流程（是否需要重启）和真实路径一样，方便测试
            if not data_dir or not key_file:
                raise ApiError(400, "data_dir", "请填写数据目录和密钥文件（演示模式下随便填一个路径即可）")
            app.demo_password = password
        else:
            err = app.validate_paths(data_dir, key_file, my_username)
            if err:
                raise ApiError(400, err.code, err.message)
            # 所有校验都过了才改配置：任何一步失败，内存和磁盘上的配置都原封不动（M-2）
            app.cfg.data.update(
                data_dir=data_dir, key_file=key_file, my_username=my_username,
                listen_host=host, port=port, password_hash=auth_hash(password),
            )
            app.cfg.save()
        app.setup_code = None  # 设置完成后设置码作废
    # 监听地址变了：由服务管理器拉起的进程清掉解密副本后自己退出、再被拉起；否则维持现状，只告诉页面需要重启
    supervised_restart = restart and app.supervised
    if not app.demo_gate:
        app.reload_engine(warm=not supervised_restart)  # 马上要退出的话，就不必再开始解密建索引
    if supervised_restart:
        app.engine.shutdown()  # os._exit 不执行 finally：先把解密副本清掉
        app.schedule_restart()
    h._json({"ok": True, "restart_required": restart}, headers=h._set_session())


@route("POST", r"/api/auth/login", "public")
def h_login(h, m, p):
    from .auth import ThrottleBusy

    app = h.app
    if not app.is_setup():
        raise ApiError(403, "not_setup", "请先打开网页完成初始设置")
    stored = ""
    try:
        with app.throttle.slot():
            # 先占名额再读延迟：并发请求只能排队，不会各自读到同一个延迟后一起算（M-1）
            if app.throttle.locked():
                raise ApiError(429, "locked", "尝试次数太多，请 %d 分钟后再试" % (app.throttle.WINDOW // 60))
            delay = app.throttle.delay()
            if delay:
                time.sleep(delay)
            password = str(h.body.get("password") or "")
            if app.demo_gate:
                # 按 bytes 比较：带非 ASCII 字符的密码不会让 compare_digest 抛异常（L-2）
                ok = bool(app.demo_password) and hmac.compare_digest(app.demo_password.encode("utf-8"), password.encode("utf-8"))
            else:
                stored = app.cfg.data.get("password_hash") or ""
                ok = auth_verify(password, stored)
            if not ok:
                app.throttle.fail()
                raise ApiError(401, "bad_password", "密码不对")
            app.throttle.ok()
    except ThrottleBusy:
        # 排队的登录请求太多：明确拒绝，不让等着的线程越积越多
        raise ApiError(429, "busy", "登录的请求太多，请稍后再试")
    if not app.demo_gate and auth_needs_rehash(stored):
        # 旧哈希用的轮数比现在少：登录成功后顺便按新参数重算（L-4）
        app.cfg.data["password_hash"] = auth_hash(password)
        app.cfg.save()
    h._json({"ok": True}, headers=h._set_session())


@route("POST", r"/api/auth/logout", "user")
def h_logout(h, m, p):
    h.app.sessions.revoke(h._cookie(COOKIE))
    h._json({"ok": True}, headers={"Set-Cookie": "%s=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0" % COOKIE})


@route("GET", r"/api/me", "user")
def h_me(h, m, p):
    h._json({"authenticated": True, "demo": h.app.demo})


def auth_hash(password):
    from . import auth

    return auth.hash_password(password)


def auth_verify(password, stored):
    from . import auth

    return auth.verify_password(password, stored)


def auth_needs_rehash(stored):
    from . import auth

    return auth.needs_rehash(stored)


# ==================================================================== 设置
@route("GET", r"/api/settings", "user")
def h_settings_get(h, m, p):
    app = h.app
    h._json({
        "settings": app.cfg.public(),
        "agent_token": app.cfg.data.get("agent_token") or "",
        "defaults": {"port": 8797},
    })


@route("PUT", r"/api/settings", "user")
def h_settings_put(h, m, p):
    app = h.app
    body = h.body
    # 先校验、后修改：任何一项不合法，内存和磁盘上的设置都原封不动（L-13）
    if "allowed_hosts" in body:
        try:
            hosts = parse_allowed_hosts(body.get("allowed_hosts"))
        except ValueError as e:
            raise ApiError(400, "bad_host", str(e))
    if "agent_remote" in body and not isinstance(body.get("agent_remote"), bool):
        raise ApiError(400, "bad_request", "agent_remote 需要是 true 或 false")
    restart = False
    if "listen_host" in body or "port" in body:
        host, port = _listen_target(app, body)
        bound = h.server.server_address
        restart = host != bound[0] or port != bound[1]
    if not app.demo:
        changed, err = app.apply_settings(body.get("data_dir"), body.get("key_file"), body.get("my_username"))
        if err:
            raise ApiError(400, err.code, err.message)
    if "cache_idle_minutes" in body:
        app.cfg.data["cache_idle_minutes"] = max(0, _int(body.get("cache_idle_minutes"), 30) or 0)
    if "allowed_hosts" in body:
        app.cfg.data["allowed_hosts"] = hosts  # 允许用哪些主机名访问（Host 头校验，S-1）
    if "agent_remote" in body:
        app.cfg.data["agent"] = dict(app.cfg.data.get("agent") or {}, remote=body["agent_remote"])  # 是否允许非本机的 agent 调用（L-11）
    if "listen_host" in body or "port" in body:
        app.cfg.data["listen_host"], app.cfg.data["port"] = host, port
    app.cfg.save()
    if restart:
        app.schedule_restart()
    h._json({"ok": True, "restart_required": restart})


@route("POST", r"/api/settings/password", "user")
def h_password(h, m, p):
    app = h.app
    if app.demo:
        raise ApiError(400, "demo", "演示模式没有密码")
    if not auth_verify(str(h.body.get("old_password") or ""), app.cfg.data.get("password_hash") or ""):
        raise ApiError(400, "bad_password", "现在的密码不对")
    new = str(h.body.get("new_password") or "")
    if len(new) < MIN_PASSWORD:
        raise ApiError(400, "bad_password", "新密码至少 %d 位" % MIN_PASSWORD)
    app.cfg.data["password_hash"] = auth_hash(new)
    app.cfg.save()
    # 改了密码就把别的会话全部作废（比如 cookie 已经被偷走的那一个），只保留当前这一个（L-3）
    app.sessions.revoke_all(keep=h._cookie(COOKIE))
    h._json({"ok": True})


@route("POST", r"/api/settings/detect", "user")
def h_detect(h, m, p):
    from . import engine

    ip, host = engine.detect_tailscale()
    if host:
        h.app.allow_host(host)
    h._json({"data_dirs": engine.detect_data_dirs(), "key_files": engine.detect_key_files(), "tailscale": {"ip": ip, "host": host}})


@route("GET", r"/api/engine/status", "user")
def h_engine_status(h, m, p):
    h._json(dict(h.app.status(), authenticated=True, supervised=bool(getattr(h.app, "supervised", False))))


@route("POST", r"/api/engine/reload", "user")
def h_engine_reload(h, m, p):
    err = h.app.reload_engine()
    h._json({"ok": err is None, "error": err.message if err else "", "engine": h.app.engine.status()})


# ==================================================================== AI agent 接入
@route("GET", r"/api/settings/agent", "user")
def h_agent_get(h, m, p):
    from . import agents

    app = h.app
    s = app.cfg.data["agent"]
    out = {
        "mode": app.agent_mode(), "session_key": agents.AGENT_SESSION_KEY, "protocol": agents.protocol_doc(),
        "agent_id": s.get("agent_id") or "", "thinking": s.get("thinking") or "low", "timeout": _int(s.get("timeout"), 600),
        "poll": {"url": app.base_url() + "/api/agent/next", "token": app.cfg.data.get("agent_token") or ""},
        "remote": s.get("remote") is True,  # 是否允许非本机的 agent 调用
        "openclaw": app.bridge_for("openclaw").detect(max_age=60),  # 检测结果缓存 60 秒，GET 设置页不该每次起子进程（L-6）
        "hermes": app.bridge_for("hermes").detect(max_age=60),
    }
    h._json(out)


@route("POST", r"/api/settings/agent/connect", "user")
def h_agent_connect(h, m, p):
    """“让 agent 接入”：mode = openclaw | hermes（本机 agent，自动）| poll（通用协议）| off（断开）。"""
    app = h.app
    body = h.body
    mode = str(body.get("mode") or "")
    s = dict(app.cfg.data["agent"])
    if mode == "off":
        s["mode"] = "off"
    elif mode == "poll":
        s["mode"] = "poll"
    elif mode == "hermes":
        bridge = app.bridge_for("hermes")  # 显式的用户操作：重新检测，拿到最新的 profile 列表
        detected = bridge.detect()
        if not detected.get("ok"):
            h._json({"ok": False, "mode": "hermes", "error": detected.get("message"), "agents": []})
            return
        ids = [str(a) for a in detected.get("agents") or []]
        if not ids:
            raise ApiError(400, "bad_agent", "没有检测到可用的 profile")
        # agent_id 就是 profile 名，只能是从 hermes profile list 里读出来的：它会作为 -p 的参数值传给命令行，不能随便写（L-5）
        default = detected.get("agent_id")
        saved = s.get("agent_id")
        agent_id = str(body.get("agent_id") or (saved if saved in ids else "") or (default if default in ids else ids[0]))
        if agent_id not in ids:
            raise ApiError(400, "bad_agent", "agent_id 不在可用列表里")
        s.update({
            "mode": "hermes", "agent_id": agent_id,
            "thinking": str(body.get("thinking") or s.get("thinking") or "low"),
            "timeout": max(30, min(_int(body.get("timeout"), _int(s.get("timeout"))) or 600, 3600)),  # 等待时间上限 1 小时
        })
        if s["thinking"] not in ("off", "minimal", "low", "medium", "high"):
            s["thinking"] = "low"
        app.cfg.data["agent"] = s
        app.reset_bridge()
        app.cfg.save()
        ping = app.bridge_for("hermes").ping(s["agent_id"])
        h._json({
            "ok": bool(ping.get("ok")), "mode": "hermes", "agent_id": s["agent_id"], "agents": detected.get("agents") or [],
            "reply": (ping.get("text") or "").strip()[:40] if ping.get("ok") else "",
            "error": ping.get("error") or "", "hint": ping.get("hint") or "",
        })
        return
    elif mode == "openclaw":
        detected = app.bridge_for("openclaw").detect()  # 显式的用户操作：重新检测，拿到最新的 agent 列表
        if not detected.get("ok"):
            h._json({"ok": False, "mode": "openclaw", "error": detected.get("message"), "agents": []})
            return
        ids = [str(a) for a in detected.get("agents") or []]
        if not ids:
            raise ApiError(400, "bad_agent", "没有检测到可用的 agent")
        # agent_id 只能是检测到的列表里的：它会作为 --agent 的参数值传给命令行，不能随便写（L-5）
        default = detected.get("agent_id")
        saved = s.get("agent_id")
        agent_id = str(body.get("agent_id") or (saved if saved in ids else "") or (default if default in ids else ids[0]))
        if agent_id not in ids:
            raise ApiError(400, "bad_agent", "agent_id 不在可用列表里")
        s.update({
            "mode": "openclaw", "agent_id": agent_id,
            "thinking": str(body.get("thinking") or s.get("thinking") or "low"),
            "timeout": max(30, min(_int(body.get("timeout"), _int(s.get("timeout"))) or 600, 3600)),  # 等待时间上限 1 小时
        })
        if s["thinking"] not in ("off", "minimal", "low", "medium", "high"):
            s["thinking"] = "low"
        app.cfg.data["agent"] = s
        app.reset_bridge()
        app.cfg.save()
        ping = app.bridge_for("openclaw").ping(s["agent_id"])
        h._json({
            "ok": bool(ping.get("ok")), "mode": "openclaw", "agent_id": s["agent_id"], "agents": detected.get("agents") or [],
            "reply": (ping.get("text") or "").strip()[:40] if ping.get("ok") else "",
            "error": ping.get("error") or "", "hint": ping.get("hint") or "",
        })
        return
    else:
        raise ApiError(400, "bad_mode", "不认识的接入方式")
    app.cfg.data["agent"] = s
    app.reset_bridge()
    app.cfg.save()
    h._json({"ok": True, "mode": s["mode"]})


@route("POST", r"/api/settings/agent/disconnect", "user")
def h_agent_disconnect(h, m, p):
    app = h.app
    app.cfg.data["agent"] = dict(app.cfg.data["agent"], mode="off")
    app.reset_bridge()
    app.cfg.save()
    h._json({"ok": True, "mode": "off"})


@route("POST", r"/api/settings/agent/rotate", "user")
def h_agent_rotate(h, m, p):
    """重新生成 agent 的长期令牌，旧令牌立刻失效（L-11）。"""
    app = h.app
    app.cfg.data["agent_token"] = rand_token(24)
    app.cfg.save()
    h._json({"token": app.cfg.data["agent_token"]})


# ==================================================================== 聊天数据
@route("GET", r"/api/conversations", "user")
def h_conversations(h, m, p):
    h._json(h.app.queries.conversations(q=p.get("q"), limit=_int(p.get("limit"), 100), offset=_int(p.get("offset"), 0), kind=p.get("kind") or None))


@route("GET", r"/api/conversations/(.+)", "user")
def h_conversation(h, m, p):
    h._json(dict(h.app.queries.conversation_info(m.group(1)), now=_now()))


@route("GET", r"/api/messages", "user")
def h_messages(h, m, p):
    username = p.get("username") or ""
    if not username:
        raise ApiError(400, "bad_request", "缺少 username")
    h._json(h.app.queries.messages(
        username, cursor=p.get("cursor") or None, direction=p.get("direction") or "latest",
        limit=_int(p.get("limit"), 50), types=p.get("types") or None, q=p.get("q") or None,
        around_ts=_ts(p.get("around_ts")), from_ts=_ts(p.get("from_ts")), until_ts=_ts(p.get("until_ts")) if _ts(p.get("until_ts")) is not None else _ts(p.get("end_ts")),
    ))


@route("GET", r"/api/messages/search", "user")
def h_messages_search(h, m, p):
    if not p.get("username") or not p.get("q"):
        raise ApiError(400, "bad_request", "需要 username 和 q")
    limit = _int(p.get("limit"), 50)
    h._json({"messages": h.app.queries.search_messages(p.get("username"), p.get("q"), limit), "limit": limit})


@route("GET", r"/api/search", "user")
def h_search(h, m, p):
    if not p.get("q"):
        raise ApiError(400, "bad_request", "缺少关键词 q")
    limit = _int(p.get("limit"), 100)
    h._json({"messages": h.app.queries.search_all(p.get("q"), limit), "limit": limit})


@route("GET", r"/api/files", "user")
def h_files(h, m, p):
    limit = _int(p.get("limit"), 100)
    h._json({"files": h.app.queries.files(p.get("username") or None, p.get("kinds") or "file", limit), "limit": limit})


@route("GET", r"/api/contacts", "user")
def h_contacts(h, m, p):
    h._json({"contacts": h.app.queries.contact_search(p.get("q") or "", _int(p.get("limit"), 20))})


@route("GET", r"/api/avatar/(.+)", "user")
def h_avatar(h, m, p):
    username = m.group(1)
    hit = _AVATARS.get(username)
    if not hit or time.time() - hit[3] > 3600:
        got = h.app.queries.avatar(username)
        if not got:
            raise ApiError(404, "not_found", "没有头像")
        hit = (got[0], got[1], hashlib.md5(got[0]).hexdigest(), time.time())
        if len(_AVATARS) > 5000:
            _AVATARS.clear()
        _AVATARS[username] = hit
    if (h.headers.get("If-None-Match") or "").strip("\"") == hit[2]:
        h.send_response(304)
        h.send_header("ETag", '"%s"' % hit[2])
        h.send_header("Cache-Control", "private, max-age=86400")
        h.end_headers()
        return
    h.send_response(200)
    h.send_header("Content-Type", hit[1])
    h.send_header("Content-Length", str(len(hit[0])))
    h.send_header("Cache-Control", "private, max-age=86400")
    h.send_header("ETag", '"%s"' % hit[2])
    h.end_headers()
    if h.command != "HEAD":
        h.wfile.write(hit[0])


def _cache_image(key, entry):
    global _IMAGES_BYTES
    size = len(entry[0])
    if size > _IMAGES_MAX_BYTES:
        return
    with _IMAGES_LOCK:
        old = _IMAGES.pop(key, None)
        if old:
            _IMAGES_BYTES -= len(old[0])
        while _IMAGES and (len(_IMAGES) >= _IMAGES_MAX or _IMAGES_BYTES + size > _IMAGES_MAX_BYTES):
            _, ev = _IMAGES.popitem(last=False)
            _IMAGES_BYTES -= len(ev[0])
        _IMAGES[key] = entry
        _IMAGES_BYTES += size


@route("GET", r"/api/image", "user")
def h_image(h, m, p):
    global _IMAGES_BYTES
    username = p.get("username") or ""
    msg_id = p.get("id") or ""
    if not username or not msg_id:
        raise ApiError(400, "bad_request", "缺少 username 或 id")
    thumb = str(p.get("thumb") or "").lower() in ("1", "true")
    refresh = str(p.get("refresh") or "").lower() in ("1", "true")
    key = (username, msg_id, thumb)
    hit = None
    if not refresh:
        with _IMAGES_LOCK:
            hit = _IMAGES.get(key)
            if hit:
                _IMAGES.move_to_end(key)
    if not hit or time.time() - hit[3] > 3600:
        got = h.app.queries.image(username, msg_id, thumb=thumb, with_quality=True)
        if not got:
            raise ApiError(404, "not_found", "没有找到图片")
        if len(got) >= 3:
            data, mime, quality = got[0], got[1], got[2] or ("thumb" if thumb else "full")
        else:
            data, mime = got[0], got[1]
            quality = "thumb" if thumb else "full"
        hit = (data, mime, hashlib.md5(data).hexdigest(), time.time(), quality)
        is_thumb_fallback = (not thumb) and (quality == "thumb")
        if is_thumb_fallback:
            with _IMAGES_LOCK:
                old = _IMAGES.pop(key, None)
                if old:
                    _IMAGES_BYTES -= len(old[0])
        else:
            _cache_image(key, hit)
    quality = hit[4] if len(hit) >= 5 else ("thumb" if thumb else "full")
    is_thumb_fallback = (not thumb) and (quality == "thumb")
    if is_thumb_fallback:
        cache_ctrl = "no-store"
    elif thumb:
        cache_ctrl = "private, max-age=86400"
    else:
        cache_ctrl = "private, no-cache"
    if not is_thumb_fallback and (h.headers.get("If-None-Match") or "").strip("\"") == hit[2]:
        h.send_response(304)
        h.send_header("ETag", '"%s"' % hit[2])
        h.send_header("Cache-Control", cache_ctrl)
        h.send_header("X-Image-Quality", quality)
        h.end_headers()
        return
    h.send_response(200)
    h.send_header("Content-Type", hit[1])
    h.send_header("Content-Length", str(len(hit[0])))
    h.send_header("Cache-Control", cache_ctrl)
    h.send_header("X-Image-Quality", quality)
    h.send_header("ETag", '"%s"' % hit[2])
    h.end_headers()
    if h.command != "HEAD":
        h.wfile.write(hit[0])


def _parse_range(header, total):
    """解析单个 HTTP Range 头（bytes=start-end / bytes=start- / bytes=-suffix）。
    返回 (start, end) 闭区间；头不存在返回 None；非法或越界返回 False。
    """
    if not header:
        return None
    s = header.strip()
    if not s.lower().startswith("bytes="):
        return False
    spec = s[6:].strip()
    if "," in spec or "-" not in spec:
        return False
    a, b = spec.split("-", 1)
    a, b = a.strip(), b.strip()
    try:
        if not a and not b:
            return False
        if not a:
            suf = int(b)
            if suf <= 0:
                return False
            start = max(0, total - suf)
            end = total - 1
        elif not b:
            start = int(a)
            end = total - 1
        else:
            start, end = int(a), int(b)
    except ValueError:
        return False
    if start < 0 or end < start or start >= total:
        return False
    return start, min(end, total - 1)


@route("GET", r"/api/video", "user")
def h_video(h, m, p):
    username = p.get("username") or ""
    msg_id = p.get("id") or ""
    if not username or not msg_id:
        raise ApiError(400, "bad_request", "缺少 username 或 id")
    thumb = str(p.get("thumb") or "").lower() in ("1", "true")
    if thumb:
        key = ("vthumb", username, msg_id)
        with _IMAGES_LOCK:
            hit = _IMAGES.get(key)
            if hit:
                _IMAGES.move_to_end(key)
        if not hit or time.time() - hit[3] > 3600:
            got = h.app.queries.video(username, msg_id, thumb=True)
            if not got:
                raise ApiError(404, "not_found", "没有找到视频封面")
            hit = (got[0], got[1], hashlib.md5(got[0]).hexdigest(), time.time())
            _cache_image(key, hit)
        if (h.headers.get("If-None-Match") or "").strip('"') == hit[2]:
            h.send_response(304)
            h.send_header("ETag", '"%s"' % hit[2])
            h.send_header("Cache-Control", "private, max-age=86400")
            h.end_headers()
            return
        h.send_response(200)
        h.send_header("Content-Type", hit[1])
        h.send_header("Content-Length", str(len(hit[0])))
        h.send_header("Cache-Control", "private, max-age=86400")
        h.send_header("ETag", '"%s"' % hit[2])
        h.end_headers()
        if h.command != "HEAD":
            h.wfile.write(hit[0])
        return

    got = h.app.queries.video(username, msg_id, thumb=False)
    if not got:
        raise ApiError(404, "not_found", "没有找到视频文件")
    path, total, mime = got
    try:
        st = os.stat(path)
        etag = hashlib.md5(("%s:%d:%d" % (path, st.st_size, int(st.st_mtime))).encode("utf-8")).hexdigest()
    except OSError:
        raise ApiError(404, "not_found", "没有找到视频文件")

    rng_hdr = h.headers.get("Range")
    rng = _parse_range(rng_hdr, total)
    if rng is False:
        h.send_response(416)
        h.send_header("Content-Range", "bytes */%d" % total)
        h.send_header("Accept-Ranges", "bytes")
        h.end_headers()
        return

    if rng is None and (h.headers.get("If-None-Match") or "").strip('"') == etag:
        h.send_response(304)
        h.send_header("ETag", '"%s"' % etag)
        h.send_header("Cache-Control", "private, max-age=86400")
        h.end_headers()
        return

    if rng is None:
        start, end = 0, total - 1
        h.send_response(200)
    else:
        start, end = rng
        h.send_response(206)
        h.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))

    length = end - start + 1
    h.send_header("Content-Type", mime)
    h.send_header("Content-Length", str(length))
    h.send_header("Accept-Ranges", "bytes")
    h.send_header("Cache-Control", "private, max-age=86400")
    h.send_header("ETag", '"%s"' % etag)
    h.end_headers()
    if h.command == "HEAD":
        return
    try:
        with open(path, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                h.wfile.write(chunk)
                left -= len(chunk)
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass


# ==================================================================== 提问
@route("GET", r"/api/queries", "user")
def h_queries(h, m, p):
    h._json({"queries": h.app.qm.listing(_int(p.get("limit"), 50))})


@route("POST", r"/api/queries", "user")
def h_query_new(h, m, p):
    context = h.body.get("context")
    if not isinstance(context, dict):
        context = {}
    context = {k: str(v)[:200] for k, v in context.items() if k in ("username", "parent")}
    h._json(h.app.qm.submit(str(h.body.get("text") or ""), context), status=202)


@route("POST", r"/api/queries/clear", "user")
def h_queries_clear(h, m, p):
    h.app.qm.clear()
    h._json({"ok": True})


@route("GET", r"/api/queries/([0-9a-f]+)", "user")
def h_query_get(h, m, p):
    """查结果。status 还是 working 且带了 wait 参数时，最多等 wait 秒再返回。"""
    app = h.app
    qid = m.group(1)
    deadline = time.time() + max(0.0, min(_ts(p.get("wait")) or 0, 60))
    while True:
        rec = app.qm.get(qid)
        if rec["status"] != "working" or time.time() >= deadline:
            break
        time.sleep(0.5)
    h._json(rec)


@route("GET", r"/api/queries/([0-9a-f]+)/messages", "user")
def h_query_page(h, m, p):
    h._json(h.app.qm.page(m.group(1), p.get("cursor") or None, p.get("direction") or "latest", _int(p.get("limit"), 50)))


@route("POST", r"/api/queries/([0-9a-f]+)/choose", "user")
def h_query_choose(h, m, p):
    h._json(h.app.qm.choose(m.group(1), str(h.body.get("id") or h.body.get("choice") or "")), status=202)


@route("DELETE", r"/api/queries/([0-9a-f]+)", "user")
def h_query_delete(h, m, p):
    h.app.qm.remove(m.group(1))
    h._json({"ok": True})


# ==================================================================== 给 agent 用的接口
@route("GET", r"/api/agent/protocol", "agent")
def h_agent_protocol(h, m, p):
    from . import agents

    text = agents.protocol_doc()
    h.send_response(200)
    body = text.encode("utf-8")
    h.send_header("Content-Type", "text/plain; charset=utf-8")
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Cache-Control", "no-store")
    h.end_headers()
    if h.command != "HEAD":
        h.wfile.write(body)


@route("GET", r"/api/agent/next", "agent")
def h_agent_next(h, m, p):
    """轮询模式的 agent 用：长轮询领一个待处理的问题。"""
    rec = h.app.qm.next_pending(max(0.0, min(_ts(p.get("wait")) or 25, 60)))
    if not rec:
        h.send_response(204)
        h.send_header("Content-Length", "0")
        h.end_headers()
        return
    token = h.app.qm.issue_token(rec["id"])
    rec["token"] = token
    rec["prompt"] = _poll_prompt(h.app, rec, token)
    h._json(rec)


def _poll_prompt(app, rec, token):
    from . import agents

    focus_u = (rec.get("context") or {}).get("username")
    focus = app.queries.info(focus_u) if focus_u else None
    return agents.build_prompt(rec["text"], app.base_url(), token, ts_to_str(now_ts(), "%Y-%m-%d %H:%M（星期%a）"), app.qm.hints(exclude=rec["id"]), focus=focus)


@route("POST", r"/api/agent/answer", "agent")
def h_agent_answer(h, m, p):
    result = h.body.get("result")
    if not isinstance(result, dict):
        raise ApiError(400, "bad_request", "result 需要是 JSON 对象")
    h.app.qm.submit_agent_answer(str(h.body.get("id") or ""), result)
    h._json({"ok": True})


TOOLS = ("conversations", "contacts", "conversation", "messages", "search", "search_all", "files")


@route("GET", r"/api/agent/tools/([a-z_]+)", "tools")
def h_agent_tool(h, m, p):
    """agent 的查询工具。参数与给网页用的接口一致。"""
    name = m.group(1)
    if name not in TOOLS:
        raise ApiError(404, "not_found", "没有这个工具：%s" % name)
    q = h.app.queries
    username = p.get("username") or ""
    limit = _int(p.get("limit"), 50)
    if name == "conversations":
        out = q.conversations(q=p.get("q"), limit=min(max(limit, 1), 200), offset=_int(p.get("offset"), 0))
    elif name == "contacts":
        out = {"contacts": q.contact_search(p.get("q") or "", 20)}
    elif name == "conversation":
        if not username:
            raise ApiError(400, "bad_request", "缺少 username")
        out = q.conversation_info(username)
    elif name == "messages":
        if not username:
            raise ApiError(400, "bad_request", "缺少 username")
        until = _ts(p.get("until_ts"))
        out = q.messages(
            username, cursor=p.get("cursor") or None, direction=p.get("direction") or "latest", limit=limit,
            types=p.get("types") or None, q=p.get("q") or None, around_ts=_ts(p.get("around_ts")),
            from_ts=_ts(p.get("from_ts")), until_ts=until if until is not None else _ts(p.get("end_ts")),
        )
    elif name == "search":
        if not username or not p.get("q"):
            raise ApiError(400, "bad_request", "需要 username 和 q")
        out = {"messages": q.search_messages(username, p.get("q"), limit)}
    elif name == "search_all":
        if not p.get("q"):
            raise ApiError(400, "bad_request", "缺少 q")
        out = {"messages": q.search_all(p.get("q"), limit)}
    else:
        out = {"files": q.files(username or None, p.get("kinds") or "file", limit)}
    if isinstance(out, dict) and name != "conversation":
        out.setdefault("now", _now())
    h._json(out)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128
    max_connections = 64  # 同时处理的连接数上限：超出的连接直接断开，不再起线程（M-4）

    def __init__(self, *args, **kwargs):
        self._n, self._n_lock = 0, threading.Lock()  # 正在处理的连接数
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        with self._n_lock:
            if self._n >= self.max_connections:
                self.shutdown_request(request)  # 超出上限：直接断开，不起线程
                return
            self._n += 1
        try:
            super().process_request(request, client_address)
        except Exception:
            with self._n_lock:
                self._n -= 1
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._n_lock:
                self._n -= 1


def serve(app, host, port):
    """创建服务（不启动）。失败抛 OSError。"""
    Handler.app = app
    return Server((host, int(port)), Handler)
