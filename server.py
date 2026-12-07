#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""启动 wxchat-web。

    python3 server.py                    正常模式：首次打开网页完成设置（数据目录、密钥、访问密码）
    python3 server.py --demo             演示模式：虚构数据，不用配置、不用登录
    python3 server.py --port 9000        指定端口；--listen 指定监听地址（默认 127.0.0.1）

只依赖 Python 3.9 或更新版本的标准库。可选：python3 -m pip install --user zstandard
（装了才能读出文件名、链接标题这类被压缩存储的内容）。
"""
import argparse
import atexit
import ipaddress
import os
import signal
import socket
import sys
import threading
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from wxweb import VERSION, engine, httpd  # noqa: E402
from wxweb.app import App  # noqa: E402
from wxweb.util import parse_listen_host  # noqa: E402


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # 只是用来选出默认出口网卡，不会真的发包
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def main():
    ap = argparse.ArgumentParser(description="wxchat-web：自托管的微信聊天记录网页检索")
    ap.add_argument("--demo", action="store_true", help="演示模式：用虚构数据运行，不需要配置和登录")
    ap.add_argument("--demo-first-run", action="store_true", help="演示模式，但走一遍“首次设置 → 登录”的流程（开发测试用）")
    ap.add_argument("--listen", "--host", dest="host", help="只在这次启动里临时改监听地址（默认取设置里的 listen_host，初始为 127.0.0.1）")
    ap.add_argument("--port", type=int, help="只在这次启动里临时改端口（默认取设置里的 port，初始为 8797）")
    ap.add_argument("--home", help="运行数据目录（放配置、缓存、历史），默认是项目下的 data/")
    ap.add_argument("--open", action="store_true", help="启动后用浏览器打开")
    ap.add_argument("--quiet", action="store_true", help="少打印访问日志")
    args = ap.parse_args()

    try:
        app = App(home=args.home, demo=args.demo or args.demo_first_run, demo_gate=args.demo_first_run)
    except Exception as e:  # 启动阶段就出错（比如没有可用的 AES 实现）
        print("启动失败：%s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 1
    app.quiet = args.quiet
    # 设置文件里的监听地址只认 IPv4 字面量；被手改成别的值时回到只监听本机，免得作为常驻服务时反复启动失败（L-14）
    host = args.host or parse_listen_host(app.cfg.data.get("listen_host")) or "127.0.0.1"
    port = args.port or int(app.cfg.data.get("port") or 8797)
    app.bind(host, port)  # 命令行参数只是这次启动的临时覆盖，不写进设置
    try:
        server = _create(app, host, port)
    except OSError as e:
        print("无法监听 %s:%s —— %s" % (host, port, e), file=sys.stderr)
        print("换一个端口试试：python3 server.py --port 9000", file=sys.stderr)
        return 1

    url = "http://%s:%s" % (host if host not in ("", "0.0.0.0", "::") else "127.0.0.1", port)
    print("wxchat-web %s" % VERSION)
    if args.demo or args.demo_first_run:
        print("演示模式：数据全部是虚构的。")
    if not app.is_setup():
        print("第一次使用：用浏览器打开下面的地址，按提示填写数据目录、密钥文件并设置访问密码。")
        if app.setup_code:
            # 这一行是给页面里“设置码”输入框用的：只在这里出现、只存内存、每次启动都不一样
            print("设置码：%s" % app.setup_code)
            print("（完成首次设置需要输入上面“设置码：”后面的那一串；别把它告诉别人。）")
    else:
        err = app.start_error
        if err:
            print("注意：数据目录或密钥有问题（%s）。登录后可在“设置”里修正。" % err.message)
    print("已启动：%s" % url)
    ip = lan_ip()
    loopback = host in ("127.0.0.1", "::1", "localhost")
    if host in ("", "0.0.0.0", "::"):
        if ip:
            print("局域网：  http://%s:%s" % (ip, port))
    if not loopback:
        ts_ip, ts_host = engine.detect_tailscale()
        if ts_ip:
            print("Tailscale: http://%s:%s" % (ts_host or ts_ip, port))
        # Host 头只放行 IP、localhost 和允许列表里的主机名：用 MagicDNS 名访问的话，把它加进允许列表
        if ts_host and app.allow_host(ts_host):
            print("已把 Tailscale 主机名加进允许访问的主机名（设置里的 allowed_hosts）。")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            # 直接用主机名（而不是 IP）监听时，不先放行它，页面本身就打不开、也就没法去设置里加
            if app.allow_host(host):
                print("已把监听用的主机名加进允许访问的主机名（设置里的 allowed_hosts）。")
        if args.demo and not args.demo_first_run:
            print("注意：演示模式不需要登录。非本机的请求会被拒绝（401），但这个端口本身网络上仍连得上，演示完请按 Ctrl+C 停止。")
        if not app.is_setup():
            print("提醒：还没完成首次设置。现在完成设置需要终端里的设置码，所以网络上的人抢不走；设置完仍建议在“设置”里把监听范围缩小到 Tailscale 或本机。")
    print("按 Ctrl+C 停止。")
    sys.stdout.flush()
    if args.open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()

    # SIGTERM / Ctrl+C / 关掉终端窗口（SIGHUP）都走正常退出，退出时清掉解密副本（M-3）
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, stop)
    if not app.demo:
        atexit.register(app.engine.wipe_cache)  # 兜底：不经上面 finally 的正常退出路径也清一次
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        try:
            server.server_close()
        except OSError:
            pass
        if not args.demo:
            app.engine.wipe_cache()  # 退出时清掉解密副本
        print("已停止。")
    return 0


def _create(app, host, port):
    return httpd.serve(app, host, port)


if __name__ == "__main__":
    sys.exit(main())
