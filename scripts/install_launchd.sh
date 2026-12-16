#!/bin/sh
# 把 wxchat-web 装成 macOS 的常驻服务（launchd）：登录后自动启动，退出或崩溃后自动拉起。
#
#   sh scripts/install_launchd.sh              安装并启动
#   sh scripts/install_launchd.sh --uninstall  停止并卸载（运行数据保留）
#   sh scripts/install_launchd.sh --status     查看状态和访问地址
#
# 可以用环境变量调整：
#   PYTHON=/path/to/python3   用哪个 Python（默认 /usr/bin/python3）
#   WXWEB_PORT=8797           端口（只影响第一次运行；之后以网页设置里的为准）
#
# 运行数据（配置、解密缓存、问答历史）和日志都放在 ~/Library/Application Support/wxchat-web 下面，
# 这个目录只有本人能读：首次启动的设置码会打印在日志里，不能放到别的账户也能读的位置。
set -u

REPO=$(cd "$(dirname "$0")/.." && pwd -P)
LABEL=com.wxchat-web
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DATA_DIR="$HOME/Library/Application Support/wxchat-web"
LOG="$DATA_DIR/wxchat-web.log"
PYTHON=${PYTHON:-/usr/bin/python3}
PORT=${WXWEB_PORT:-8797}
DOMAIN="gui/$(id -u)"

say() { printf '%s\n' "$*"; }
die() { printf '错误：%s\n' "$*" >&2; exit 1; }

running_port() {
  # 服务实际监听的端口：以运行数据里的配置为准，没有就用默认值
  "$PYTHON" - "$DATA_DIR/config.json" "$PORT" <<'PY' 2>/dev/null
import json, os, sys
try:
    print(json.load(open(sys.argv[1])).get("port") or sys.argv[2])
except Exception:
    print(sys.argv[2])
PY
}

show_status() {
  PID=$(launchctl print "$DOMAIN/$LABEL" 2>/dev/null | awk '/pid = /{print $3; exit}')
  if [ -n "${PID:-}" ]; then
    say "服务正在运行（进程 ${PID}）。"
    P=$(running_port)
    ST=$(curl -s -m 3 "http://127.0.0.1:$P/api/status" 2>/dev/null)
    if printf '%s' "$ST" | grep -qE '"setup": *true'; then
      say "本机地址：http://127.0.0.1:$P/"
    elif printf '%s' "$ST" | grep -qE '"setup": *false'; then
      say "本机地址：http://127.0.0.1:$P/"
      # 设置码只在“以 设置码： 开头”的那一行；下一行的说明文字里也有这几个字
      CODE_LINE=$(grep -E '^设置码[：:]' "$LOG" 2>/dev/null | tail -n 1)
      if [ -n "$CODE_LINE" ]; then
        say "还没有完成首次设置。$CODE_LINE"
      else
        say "还没有完成首次设置。这一轮启动的输出里没有设置码这一行，重新启动一次服务再看。"
      fi
    else
      say "端口 $P 暂时没有响应（可能正在启动，或者监听地址不是本机）。"
    fi
  else
    say "服务没有在运行。"
  fi
  [ -f "$LOG" ] && say "日志：$LOG"
  say "运行数据（配置、缓存、问答历史）：$DATA_DIR"
}

case "${1:-}" in
  --status)
    show_status
    exit 0
    ;;
  --uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || launchctl unload "$PLIST" 2>/dev/null || true
    rm -f "$PLIST"
    say "已停止并卸载。运行数据保留在：$DATA_DIR"
    say "确定不再需要的话，可以手动删除它。"
    exit 0
    ;;
  "")
    ;;
  *)
    die "不认识的参数：$1（可用：--status、--uninstall）"
    ;;
esac

[ -x "$PYTHON" ] || die "找不到 Python：${PYTHON}（可以用 PYTHON=/路径/python3 指定，需要 3.9 或更新版本）"
"$PYTHON" - <<'PY' || die "需要 Python 3.9 或更新版本"
import sys
sys.exit(0 if sys.version_info >= (3, 9) else 1)
PY
[ -f "$REPO/server.py" ] || die "没有找到 server.py，请在本项目目录里运行这个脚本"
( cd "$REPO" && "$PYTHON" -c "import wxweb" ) || die "程序文件不完整，无法导入 wxweb"

mkdir -p "$HOME/Library/LaunchAgents" "$DATA_DIR"
chmod 700 "$DATA_DIR"
# 以前的老版本把日志放在 ~/Library/Logs 下（同机别的账户可读，里面有设置码）：挪进只有本人能读的运行数据目录
OLD_LOG="$HOME/Library/Logs/wxchat-web.log"
if [ -f "$OLD_LOG" ]; then
  if [ -f "$LOG" ]; then
    mv "$OLD_LOG" "$DATA_DIR/wxchat-web.old.log" && say "旧位置的日志已移到：$DATA_DIR/wxchat-web.old.log"
    chmod 600 "$DATA_DIR/wxchat-web.old.log" 2>/dev/null
  else
    mv "$OLD_LOG" "$LOG" && say "旧位置的日志已移到：$LOG"
  fi
fi
[ -f "$LOG" ] && chmod 600 "$LOG"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON</string>
    <string>$REPO/server.py</string>
    <string>--quiet</string>
  </array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>WXWEB_HOME</key><string>$DATA_DIR</string>
    <key>WXWEB_SUPERVISED</key><string>1</string>
    <key>WXWEB_PORT</key><string>$PORT</string>
    <key>PATH</key><string>/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$HOME/.local/bin:$HOME/.openclaw/bin</string>
    <key>LANG</key><string>zh_CN.UTF-8</string>
  </dict>
  <key>KeepAlive</key><true/>
  <key>RunAtLoad</key><true/>
  <key>ThrottleInterval</key><integer>5</integer>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
EOF
chmod 600 "$PLIST"

launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || launchctl unload "$PLIST" 2>/dev/null || true
sleep 1
if ! launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null; then
  launchctl load "$PLIST" || die "启动服务失败，可以用 launchctl print $DOMAIN/$LABEL 查看原因"
fi

say "已安装并启动常驻服务。"
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
  P=$(running_port)
  curl -s -m 2 -o /dev/null "http://127.0.0.1:$P/api/status" && break
  sleep 1
done
show_status
say ""
say "第一次使用：在这台电脑的浏览器里打开上面的本机地址，按提示完成设置。"
say "要在手机或别的电脑上看：设置里把“允许从哪里打开”改成 Tailscale，服务会自动重启。"
