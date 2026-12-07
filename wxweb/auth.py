# -*- coding: utf-8 -*-
"""访问密码与登录会话。"""
import hashlib
import hmac
import os
import contextlib
import threading
import time

from .util import b64d, b64e, rand_token

PBKDF2_ITER = 600000  # OWASP 对 PBKDF2-HMAC-SHA256 的建议值；旧哈希按它自己记录的轮数验证，登录成功后顺带重算
SESSION_TTL = 7 * 86400


def hash_password(password, salt=None):
    salt = salt or os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITER)
    return "pbkdf2_sha256$%d$%s$%s" % (PBKDF2_ITER, b64e(salt), b64e(dk))


def verify_password(password, stored):
    try:
        alg, iters, salt, digest = stored.split("$")
        if alg != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), b64d(salt), int(iters))
        return hmac.compare_digest(b64e(dk), digest)
    except (ValueError, TypeError):
        return False


def needs_rehash(stored):
    """存储的哈希是用较少的轮数算的：登录成功后应该按现在的参数重算一遍。"""
    try:
        alg, iters, _, _ = str(stored or "").split("$")
        return alg == "pbkdf2_sha256" and int(iters) < PBKDF2_ITER
    except (ValueError, TypeError):
        return False


class Sessions:
    """内存里的登录会话：token → 过期时间。重启服务后需要重新登录。"""

    def __init__(self, ttl=SESSION_TTL):
        self.ttl = ttl
        self._d = {}
        self._lock = threading.Lock()

    def issue(self):
        token = rand_token(32)
        with self._lock:
            self._cleanup_locked()
            self._d[token] = time.time() + self.ttl
        return token

    def check(self, token):
        if not token:
            return False
        with self._lock:
            exp = self._d.get(token)
            if not exp:
                return False
            if exp < time.time():
                self._d.pop(token, None)
                return False
            self._d[token] = time.time() + self.ttl
            return True

    def revoke(self, token):
        with self._lock:
            self._d.pop(token, None)

    def revoke_all(self, keep=None):
        """让全部会话失效（改密码后用，把偷到 cookie 的那一方踢掉）；keep 是要保留的令牌。"""
        with self._lock:
            left = {keep: self._d[keep]} if keep and keep in self._d else {}
            n = len(self._d) - len(left)
            self._d = left
        return n

    def _cleanup_locked(self):
        now = time.time()
        for t in [t for t, exp in self._d.items() if exp < now]:
            self._d.pop(t, None)


class ThrottleBusy(RuntimeError):
    """等不到登录校验的名额：排队的请求太多。"""


class LoginThrottle:
    """登录失败限速。

    - 同时进行的密码校验最多 2 个（slot()），多出来的请求排队，所以并发请求不能各自读到同一个延迟再一起算；
    - 失败越多等得越久（指数退避，封顶 30 秒）；
    - 失败计数 15 分钟内没有新的失败就清零；连续失败 20 次后锁定。
    """

    MAX_FAILS = 20  # 连续失败这么多次后锁定
    WINDOW = 900  # 失败计数多久没有新增就清零（秒），也是锁定解除要等的时间

    def __init__(self):
        self._fails, self._last = 0, 0.0
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(2)  # 同时最多 2 个密码校验

    @contextlib.contextmanager
    def slot(self, wait=10):
        """用法：with throttle.slot(): ... —— 先占名额再读延迟，并发请求只能排队。
        排队最多等 wait 秒：等不到就抛 ThrottleBusy，由调用方回 429，不让等着的线程越积越多。"""
        if not self._slots.acquire(timeout=wait):
            raise ThrottleBusy("登录请求太多")
        try:
            yield
        finally:
            self._slots.release()

    def fails(self):
        with self._lock:
            return 0 if self._fails and time.time() - self._last > self.WINDOW else self._fails

    def locked(self):
        return self.fails() >= self.MAX_FAILS

    def fail(self):
        with self._lock:
            self._fails += 1
            self._last = time.time()
            return self._fails

    def ok(self):
        with self._lock:
            self._fails, self._last = 0, 0.0

    def delay(self):
        """下一次尝试前要等几秒：第 1 次失败后 1 秒，之后翻倍，封顶 30 秒。"""
        n = self.fails()
        return 0.0 if not n else min(30.0, 0.5 * (2 ** min(n, 6)))
