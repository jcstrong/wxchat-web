# -*- coding: utf-8 -*-
"""AI agent 接入。三种方式：

- openclaw：本机装了 OpenClaw 时，服务用 `openclaw agent` 命令为每个问题跑一轮任务（全自动）。
- hermes：本机装了 Hermes 时，服务用 `hermes chat --query-file … --oneshot` 为每个问题跑一轮（2026-12-16 加；
  这套微信聊天记录工具由 Hermes 接手维护）。只开 terminal 工具让它用 curl 调下面的接口，不带记忆、技能、AGENTS.md。
- poll：通用协议。任何能发 HTTP 请求的 agent 都可以长轮询领问题、调用工具、提交答案。

agent 只负责“理解问题 → 调工具 → 给出结构化结论”；聊天原文由本服务在本机查出来，通过工具接口返回给 agent。

需要知道的边界（M-6）：
- 接入 agent 之后，被查到的聊天内容会交给 agent，也就会进入你为它配置的模型（通常是云端 API）。
  poll 方式下 agent 甚至可能在另一台机器上。“不经过任何第三方”只在没接 agent 时成立。
- 别人发来的聊天消息对 agent 来说是不可信的输入：消息里的文字可能诱导它去做别的事，而它拥有的是
  你在 OpenClaw 里给它的全部权限。本服务无法在代码里限制这一点，建议为 wxchat-web 单独建一个 agent，
  只允许它调用下面的查询工具，不开执行命令、发消息之类的工具。
- 每次提问都会生成一个一次性令牌：15 分钟内有效，只能读（只能调用工具接口，不能提交答案或改设置），
  但不限于这一个问题的范围，可以读全部会话。长期令牌（agent_token）可以在设置里重新生成。
"""
import collections
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading

from .util import ensure_dir_private

AGENT_SESSION_KEY = "wxchat-web"
EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "~/.local/bin", "~/.openclaw/bin")

_TOOLS_DOC = """## 可用的工具接口
服务地址：{base}
调用方式：全部是 GET 请求，带请求头 `Authorization: Bearer {token}`，返回 JSON。参数值里有中文、空格时必须做 URL 编码
（curl 写成 -G --data-urlencode "q=张三"；把中文直接写进 URL 会被服务拒绝，回 400）。
示例：curl -s -G -H "Authorization: Bearer {token}" --data-urlencode "q=张三" "{base}/api/agent/tools/conversations"
 1. /api/agent/tools/conversations?q=关键词          会话列表（按最近聊天排序；q 按备注/昵称/微信号过滤，可省略）
 2. /api/agent/tools/contacts?q=关键词               按备注/昵称/微信号找联系人；重名会返回多条
 3. /api/agent/tools/conversation?username=xxx       某个会话的概况：消息总数、起止时间、按年分布
 4. /api/agent/tools/messages?username=xxx&limit=50  取消息（按时间正序返回，最多 200 条）。可选参数：
        around_ts=Unix秒                从这个时间点开始取（“跳到某天”用它）
        end_ts=Unix秒                   取这个时间之前（不含）的最新几条（“上个月聊了什么”用它）
        cursor=分片序号:编号&direction=older|newer   翻页（cursor 用上一次返回的 older.cursor 或 newer.cursor）
        types=file,image,voice,video,link,sticker    只看某些类型
        q=关键词                         只看包含关键词的消息
 5. /api/agent/tools/search?username=xxx&q=关键词     在某个会话里搜关键词
 6. /api/agent/tools/search_all?q=关键词             跨所有会话搜关键词
 7. /api/agent/tools/files?username=xxx&kinds=file    某个会话里的文件等附件（kinds 可以是 file / image / video / voice / link；省略 username 查全部）
"""

_RESULT_DOC = """## 输出格式
最后只输出一个 JSON 对象，不要有任何解释文字：
{
  "type": "answer | messages | files | choice | empty",
  "main": "一句话结论（type=answer 时必填）",
  "sub": "补充说明（可选）",
  "facts": [["标签", "值"], ["标签", "值"]],
  "thread": {"username": "会话的 username", "around_ts": 0, "end_ts": 0, "types": "file", "q": "关键词", "limit": 50},
  "kinds": "file",
  "title": "结果卡片的标题（可选）",
  "summary": "这段聊天记录的要点，一两句（type=messages 时可选）",
  "options": [{"id": "username", "label": "显示名", "sub": "备注匹配"}],
  "detail": "没找到时的说明和建议（type=empty）"
}
- type=answer：回答“最早什么时候”“一共多少条”这类问题，main 里写清结论；需要展示原文时附上 thread。
- type=messages：用户要看聊天记录。在 thread 里写清会话和时间范围；原文由服务自己取，你只负责 summary。
- type=files：查文件、图片等。thread.username 指定会话，kinds 指定类型。
- type=choice：联系人重名、无法确定问的是谁。options 列出候选，id 必须是工具返回的 username。
- type=empty：确实没有查到。detail 里给出换个问法的建议。
"""

_RULES_DOC = """## 工作方法
- 先确定问的是谁：备注、昵称、微信号都算。找到多个候选又无法判断时，不要猜，返回 type=choice。
- 把“昨天、上周五、9 月 10 号、上个月、最近一周”换算成 Unix 时间戳（北京时间）。
- 结论只能来自工具返回的数据，查不到就如实说，不要编造。
- 只引用回答问题所需的少量原文，不要大段复制聊天内容。
"""


def protocol_doc():
    return _TOOLS_DOC.format(base="http://127.0.0.1:<端口>", token="<令牌>") + "\n" + _RESULT_DOC + "\n" + _RULES_DOC


def build_prompt(question, base_url, token, now_text, hints=(), focus=None):
    head = "你是“微信聊天记录检索”助手。用户在网页上提了一个问题，请调用工具查出答案，并按规定格式输出结果。\n"
    head += "现在是 %s（北京时间）。\n\n" % now_text
    if hints:
        head += "## 这个用户最近问过的问题（只用于理解指代，比如“那上个月呢”）\n"
        head += "".join("- %s\n" % h for h in hints) + "\n"
    focus_block = ""
    if isinstance(focus, dict) and focus.get("username"):
        focus_block = (
            "\n## 用户已指定要查的会话\n"
            "- 名称：%s（username：%s）\n"
            "如无特别说明，请直接围绕这个会话查询，不需要反问确认联系人。\n"
            % (focus.get("name") or focus["username"], focus["username"])
        )
    tail = focus_block + "\n## 用户的问题\n%s\n" % question
    return head + _TOOLS_DOC.format(base=base_url, token=token) + "\n" + _RESULT_DOC + "\n" + _RULES_DOC + tail


def find_openclaw_cli():
    """找到 OpenClaw 的命令行程序。"""
    env = os.environ.get("OPENCLAW_BIN")
    cands = [os.path.expanduser(p) for p in ([env] if env else [])]
    cands.append(os.path.expanduser("~/.openclaw/bin/openclaw"))
    which = shutil.which("openclaw")
    if which and "/agent-cli/" not in which:
        cands.append(which)
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def extract_json(text):
    """从 agent 的回复里取出结果 JSON：优先代码块，其次首尾花括号之间的内容。"""
    text = (text or "").strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    blocks = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    for cand in reversed(blocks):
        try:
            return json.loads(cand)
        except ValueError:
            continue
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(text[start: end + 1])
    except ValueError:
        return None


def new_prompt_file(home):
    """提示词里有用户的问题、最近的问答和一个 15 分钟内有效的一次性令牌（L-10）。
    有运行目录时放在它的私有子目录里（服务启动时会清掉上次残留），没有时才退回系统临时目录。"""
    if not home:
        return tempfile.mkstemp(prefix="wxchat-web-prompt-", suffix=".txt")
    return tempfile.mkstemp(prefix="prompt-", suffix=".txt", dir=ensure_dir_private(os.path.join(home, "prompt")))


class OpenClawBridge:
    """用 `openclaw agent` 命令让本机的 OpenClaw agent 回答问题。"""

    DETECT_MAX_AGE = 60  # “检测 openclaw”的结果最多复用多少秒（L-6：GET 设置页不该每次都起子进程）

    def __init__(self, settings=None, home=None):
        self.settings = settings or {}
        self.home = home  # 运行数据目录：给 agent 的提示词临时文件放在它的私有子目录里，而不是系统临时目录（L-10）
        self._detect_lock = threading.Lock()
        self._detected = None  # (检测时间, 结果)

    def _cli(self):
        cli = find_openclaw_cli()
        if not cli:
            raise RuntimeError("no_cli")
        return cli

    @staticmethod
    def _env():
        env = dict(os.environ)
        extra = [os.path.expanduser(p) for p in EXTRA_PATH]
        path = [p for p in env.get("PATH", "").split(os.pathsep) if p]
        env["PATH"] = os.pathsep.join(extra + [p for p in path if p not in extra])
        return env

    def detect(self, max_age=0):
        """检查命令行程序是否可用，并列出本机配置的 agent。max_age > 0 时，这么多次秒内检测过就直接用上次的结果。
        同时只跑一个检测，其余请求等它的结果。"""
        with self._detect_lock:
            hit = self._detected
            if max_age and hit and _now() - hit[0] < max_age:
                return dict(hit[1])
            out = self._detect()
            self._detected = (_now(), out)
            return dict(out)

    def _detect(self):
        cli = find_openclaw_cli()
        if not cli:
            return {"ok": False, "error": "no_cli", "message": "没有找到 openclaw 命令。请先安装并打开 OpenClaw，或用环境变量 OPENCLAW_BIN 指定它的路径。"}
        try:
            r = subprocess.run([cli, "agents", "list", "--json"], capture_output=True, text=True, timeout=40, env=self._env())
        except (OSError, subprocess.SubprocessError) as e:
            return {"ok": False, "error": "cli_failed", "message": "运行 openclaw 命令失败：%s" % e}
        if r.returncode != 0:
            msg = (r.stderr or r.stdout or "").strip()[:300]
            return {"ok": False, "error": "cli_failed", "message": "openclaw 命令返回了错误：%s" % msg}
        try:
            data = json.loads(r.stdout)
        except ValueError:
            return {"ok": False, "error": "cli_failed", "message": "无法解析 openclaw agents list 的输出"}
        items = data if isinstance(data, list) else (data.get("agents") or data.get("items") or [])
        ids = [str(a.get("id")) for a in items if isinstance(a, dict) and a.get("id")]
        chosen = self.settings.get("agent_id") or (ids[0] if ids else "")
        return {"ok": True, "cli": cli, "agents": ids, "agent_id": chosen}

    def run(self, prompt, timeout=600, agent_id=None):
        """跑一轮 agent 任务。返回 {ok, text, error, hint}。"""
        try:
            cli = self._cli()
        except RuntimeError:
            return {"ok": False, "error": "没有找到 openclaw 命令。", "hint": "请先安装并打开 OpenClaw，或用环境变量 OPENCLAW_BIN 指定它的路径。"}
        agent_id = agent_id or self.settings.get("agent_id") or ""
        if not agent_id:
            return {"ok": False, "error": "还没有选择用哪个 agent。", "hint": "回到设置里重新点一次“接入”。"}
        timeout = max(30, min(int(timeout or 600), 3600))
        fd, path = self._new_prompt_file()
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(prompt)
            cmd = [
                cli, "agent", "--agent", agent_id, "--session-key", AGENT_SESSION_KEY,
                "--message-file", path, "--thinking", self.settings.get("thinking") or "low",
                "--timeout", str(timeout), "--json",
            ]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 90, env=self._env())
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "等待 agent 超时。", "hint": "可以稍后重试，或在设置里把“最长等待时间”调大。"}
        except (OSError, subprocess.SubprocessError) as e:
            return {"ok": False, "error": "运行 openclaw 命令失败：%s" % e}
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        out = (r.stdout or "").strip()
        try:
            data = json.loads(out) if out else {}
        except ValueError:
            data = {}
        if data.get("status") == "ok" or (not data and r.returncode == 0):
            text = data.get("final") or "".join(p.get("text", "") for p in data.get("payloads") or []) or out
            return {"ok": True, "text": text}
        err = data.get("error") or {}
        message = err.get("message") or (r.stderr or out or "").strip()[:400] or "agent 没有返回结果"
        hint = ""
        if data.get("status") == "timeout" or "timeout" in message.lower():
            hint = "可以稍后重试，或在设置里把“最长等待时间”调大。"
        elif "inter-session attribution" in message or "agent exec" in message:
            hint = "wxchat-web 需要作为独立的常驻服务运行（运行 scripts/install_launchd.sh 安装），不能从 AI agent 的终端里启动。"
        elif "ECONNREFUSED" in message or "not running" in message.lower() or "gateway" in message.lower():
            hint = "请确认 OpenClaw 网关正在运行。"
        return {"ok": False, "error": message, "hint": hint}

    def ping(self, agent_id=None):
        return self.run("不要调用任何工具，只回复一个词：PONG", timeout=150, agent_id=agent_id)

    def _new_prompt_file(self):
        return new_prompt_file(self.home)


HERMES_EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "~/.local/bin", "~/.hermes/hermes-agent/.hermes/bin")
HERMES_REASONING = {"off": "none", "minimal": "minimal", "low": "low", "medium": "medium", "high": "high"}


def find_hermes_cli():
    """找到 Hermes 的命令行程序。HERMES_BIN 设了就只认它（测试用它指到桩上，不会落到这台机器上真的 hermes）。"""
    env = os.environ.get("HERMES_BIN")
    if env:
        p = os.path.expanduser(env)
        return p if os.path.isfile(p) and os.access(p, os.X_OK) else None
    cands = [os.path.expanduser("~/.hermes/hermes-agent/.hermes/bin/hermes")]
    which = shutil.which("hermes")
    if which:
        cands.append(which)
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def parse_profile_list(text):
    """解析 `hermes profile list` 的表格输出：表头两行之后，每行第一列是 profile 名（当前 profile 前面有 ◆）。"""
    names = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("─") or s.lower().startswith("profile "):
            continue
        name = s.split()[0].lstrip("◆*●○►▶ ")
        if name and name not in names:
            names.append(name)
    return names


class HermesBridge:
    """让本机的 Hermes agent 回答问题：每个问题跑一次 `hermes chat --query-file … --oneshot`。
    和 OpenClawBridge 接口一致（detect / run / ping），设置页里两种 agent 并列，选哪个由 mode 决定。
    profile（-p）就是设置里的 agent_id：建议给它单独建一个 profile，提问产生的会话不会混进日常用的那个里。"""

    DETECT_MAX_AGE = 60

    def __init__(self, settings=None, home=None):
        self.settings = settings or {}
        self.home = home
        self._detect_lock = threading.Lock()
        self._detected = None

    def _cli(self):
        cli = find_hermes_cli()
        if not cli:
            raise RuntimeError("no_cli")
        return cli

    @staticmethod
    def _env():
        env = dict(os.environ)
        extra = [os.path.expanduser(p) for p in HERMES_EXTRA_PATH]
        path = [p for p in env.get("PATH", "").split(os.pathsep) if p]
        env["PATH"] = os.pathsep.join(extra + [p for p in path if p not in extra])
        return env

    def detect(self, max_age=0):
        with self._detect_lock:
            hit = self._detected
            if max_age and hit and _now() - hit[0] < max_age:
                return dict(hit[1])
            out = self._detect()
            self._detected = (_now(), out)
            return dict(out)

    def _detect(self):
        cli = find_hermes_cli()
        if not cli:
            return {"ok": False, "error": "no_cli", "message": "没有找到 hermes 命令。请先安装 Hermes，或用环境变量 HERMES_BIN 指定它的路径。"}
        try:
            r = subprocess.run([cli, "profile", "list"], capture_output=True, text=True, timeout=40, env=self._env())
        except (OSError, subprocess.SubprocessError) as e:
            return {"ok": False, "error": "cli_failed", "message": "运行 hermes 命令失败：%s" % e}
        if r.returncode != 0:
            return {"ok": False, "error": "cli_failed", "message": "hermes 命令返回了错误：%s" % (r.stderr or r.stdout or "").strip()[:300]}
        ids = parse_profile_list(r.stdout)
        if not ids:
            return {"ok": False, "error": "cli_failed", "message": "没能从 hermes profile list 的输出里读出 profile。"}
        chosen = self.settings.get("agent_id") or ""
        if chosen not in ids:
            chosen = "default" if "default" in ids else ids[0]
        return {"ok": True, "cli": cli, "agents": ids, "agent_id": chosen}

    def run(self, prompt, timeout=600, agent_id=None):
        """跑一轮 agent 任务。返回 {ok, text, error, hint}。"""
        try:
            cli = self._cli()
        except RuntimeError:
            return {"ok": False, "error": "没有找到 hermes 命令。", "hint": "请先安装 Hermes，或用环境变量 HERMES_BIN 指定它的路径。"}
        profile = agent_id or self.settings.get("agent_id") or ""
        if not profile:
            return {"ok": False, "error": "还没有选择用哪个 profile。", "hint": "回到设置里重新点一次“接入”。"}
        timeout = max(30, min(int(timeout or 600), 3600))
        fd, path = new_prompt_file(self.home)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(prompt)
            cmd = [
                cli, "-p", profile, "chat", "--query-file", path, "--oneshot", "-Q", "--format", "text",
                "--ignore-rules",              # 不带记忆、技能、AGENTS.md：只回答聊天记录这一个问题
                "--toolsets", "terminal",      # 只开终端：它用 curl 调下面的查询接口
                "--max-turns", "30", "--run-budget", str(timeout), "--yolo",
            ]
            level = HERMES_REASONING.get(self.settings.get("thinking") or "")
            if level:
                cmd += ["--reasoning", level]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 90, env=self._env())
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "等待 agent 超时。", "hint": "可以稍后重试，或在设置里把“最长等待时间”调大。"}
        except (OSError, subprocess.SubprocessError) as e:
            return {"ok": False, "error": "运行 hermes 命令失败：%s" % e}
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        text = (r.stdout or "").strip()
        if r.returncode == 0 and text:
            return {"ok": True, "text": text}
        message = (r.stderr or text or "").strip()[-400:] or "agent 没有返回结果"
        hint = "请确认 Hermes 已经配置好模型（运行 hermes setup）。" if "api key" in message.lower() or "provider" in message.lower() else ""
        return {"ok": False, "error": message, "hint": hint}

    def ping(self, agent_id=None):
        return self.run("不要调用任何工具，只回复一个词：PONG", timeout=150, agent_id=agent_id)


class PollHub:
    """通用协议：agent 来领问题。"""

    def __init__(self):
        self._cv = threading.Condition()
        self._queue = collections.deque()

    def enqueue(self, qid):
        with self._cv:
            self._queue.append(qid)
            self._cv.notify_all()

    def next(self, wait=25):
        deadline = _now() + max(0.0, min(float(wait or 0), 60.0))
        with self._cv:
            while not self._queue:
                left = deadline - _now()
                if left <= 0:
                    return None
                self._cv.wait(left)
            return self._queue.popleft()


def _now():
    import time

    return time.time()
