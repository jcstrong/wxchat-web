# -*- coding: utf-8 -*-
"""配置读写。配置保存在运行目录的 config.json 里（权限 0600，不进版本库）。"""
import copy
import os
import re
import time

from .util import atomic_write_json, now_ts, rand_token, read_json



def _default_port():
    """初始端口：没有配置文件时用它。可以用环境变量 WXWEB_PORT 指定（装成常驻服务时用）。"""
    try:
        port = int(os.environ.get("WXWEB_PORT") or 0)
    except ValueError:
        port = 0
    return port if 1024 <= port <= 65535 else 8797


DEFAULT_PORT = _default_port()

DEFAULTS = {
    "data_dir": "",  # 微信数据目录：xwechat_files/<账号> 或其下的 db_storage
    "key_file": "",  # 密钥文件：wechat-passphrase.json 或含 64 位十六进制的文本
    "listen_host": "127.0.0.1",
    "port": DEFAULT_PORT,
    "password_hash": "",
    "agent_token": "",  # agent 调用工具接口、提交答案时用的令牌
    "agent": {"mode": "off", "remote": False},  # off | openclaw | hermes | poll；remote：是否允许非本机的 agent 调用
    "allowed_hosts": [],  # Host 头里额外允许的主机名（如 Tailscale 的 MagicDNS 名）；IP 和 localhost 总是允许
    "cache_idle_minutes": 30,  # 解密副本闲置多久后自动清除
    "my_username": "",  # 自己的微信内部 id，留空则按账号目录名推断
    "created_at": 0,
    "updated_at": 0,
}

AGENT_MODES = ("off", "openclaw", "hermes", "poll")
MAX_ALLOWED_HOSTS = 20  # allowed_hosts 最多几项
MAX_HOST_LEN = 253  # 每个主机名最长多少字符
_HOST_RE = re.compile(r"^[A-Za-z0-9.-]+$")


def default_home():
    """运行数据目录：默认是项目下的 data/，可用环境变量 WXWEB_HOME 覆盖。"""
    env = os.environ.get("WXWEB_HOME")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def _merge(base, extra):
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def check_host_name(name):
    """检查一个要允许访问的主机名（不含协议和端口）。合法时返回小写形式，否则抛 ValueError。"""
    if not isinstance(name, str):
        raise ValueError("主机名需要是字符串")
    name = name.strip().lower()
    if not name:
        raise ValueError("主机名不能为空")
    if len(name) > MAX_HOST_LEN:
        raise ValueError("主机名最长 %d 个字符" % MAX_HOST_LEN)
    if not _HOST_RE.match(name) or ".." in name or name.startswith((".", "-")) or name.endswith((".", "-")):
        raise ValueError("主机名只能包含字母、数字、点和连字符，不含协议和端口")
    return name


def parse_allowed_hosts(value):
    """PUT /api/settings 传来的 allowed_hosts：必须是字符串列表。返回规范化后的列表，不合法时抛 ValueError。"""
    if not isinstance(value, list):
        raise ValueError("allowed_hosts 需要是主机名的列表")
    if len(value) > MAX_ALLOWED_HOSTS:
        raise ValueError("allowed_hosts 最多 %d 项" % MAX_ALLOWED_HOSTS)
    out = []
    for item in value:
        name = check_host_name(item)
        if name not in out:
            out.append(name)
    return out


class Config:
    def __init__(self, home=None):
        self.home = os.path.abspath(os.path.expanduser(home or default_home()))
        os.makedirs(self.home, exist_ok=True)
        try:
            os.chmod(self.home, 0o700)
        except OSError:
            pass
        self.path = os.path.join(self.home, "config.json")
        self.data = copy.deepcopy(DEFAULTS)
        loaded = read_json(self.path, {})
        self.data = _merge(self.data, loaded if isinstance(loaded, dict) else {})
        changed = False
        if not isinstance(self.data["agent"], dict):
            self.data["agent"] = dict(DEFAULTS["agent"])
        if not self.data.get("agent_token"):
            self.data["agent_token"] = rand_token(24)
            changed = True
        if self.data["agent"].get("mode") not in AGENT_MODES:
            self.data["agent"]["mode"] = "off"
            changed = True
        # “允许远程 agent”只有明确写 true 才算打开
        self.data["agent"]["remote"] = self.data["agent"].get("remote") is True
        hosts = self.data.get("allowed_hosts")
        clean = []
        for item in hosts if isinstance(hosts, list) else []:
            try:
                name = check_host_name(item)
            except ValueError:
                continue
            if name not in clean and len(clean) < MAX_ALLOWED_HOSTS:
                clean.append(name)
        self.data["allowed_hosts"] = clean
        if isinstance(hosts, list) and clean != hosts:
            changed = True  # 配置文件里有不合法的项：丢掉并写回
        if changed:
            self.save()

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value

    @property
    def configured(self):
        return bool(self.data.get("data_dir") and self.data.get("key_file") and self.data.get("password_hash"))

    def save(self):
        self.data["updated_at"] = now_ts()
        if not self.data.get("created_at"):
            self.data["created_at"] = self.data["updated_at"]
        atomic_write_json(self.path, self.data, 0o600)

    def public(self):
        """给接口用的视图：不含密码哈希和 agent 令牌。"""
        pub = {k: copy.deepcopy(v) for k, v in self.data.items() if k not in ("password_hash", "agent_token")}
        pub["configured"] = self.configured
        return pub
