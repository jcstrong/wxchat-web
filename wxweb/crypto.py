# -*- coding: utf-8 -*-
"""AES-256-CBC 解密。优先用 macOS 自带的 CommonCrypto（零依赖），
其次用已安装的 cryptography 或 pycryptodome（方便非 macOS 环境）。"""
import ctypes
import ctypes.util
import sys

_ALG_AES = 0
_OP_DECRYPT = 1


class _CommonCrypto:
    def __init__(self):
        lib = ctypes.CDLL(ctypes.util.find_library("System") or "/usr/lib/libSystem.B.dylib")
        fn = lib.CCCrypt
        fn.restype = ctypes.c_int32
        fn.argtypes = [
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        self._fn = fn

    def decrypt(self, key, iv, data):
        out = ctypes.create_string_buffer(len(data) + 32)
        moved = ctypes.c_size_t(0)
        rc = self._fn(
            _OP_DECRYPT, _ALG_AES, 0,
            key, len(key),
            iv,
            data, len(data),
            out, len(out),
            ctypes.byref(moved),
        )
        if rc != 0:
            raise RuntimeError("CCCrypt failed: %d" % rc)
        return out.raw[: moved.value]

    def decrypt_ecb(self, key, data):
        out = ctypes.create_string_buffer(len(data) + 32)
        moved = ctypes.c_size_t(0)
        rc = self._fn(
            _OP_DECRYPT, _ALG_AES, 2,  # kCCOptionECBMode
            key, len(key),
            None,
            data, len(data),
            out, len(out),
            ctypes.byref(moved),
        )
        if rc != 0:
            raise RuntimeError("CCCrypt failed: %d" % rc)
        return out.raw[: moved.value]


class _Cryptography:
    def __init__(self):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        self._Cipher, self._algorithms, self._modes = Cipher, algorithms, modes

    def decrypt(self, key, iv, data):
        dec = self._Cipher(self._algorithms.AES(key), self._modes.CBC(iv)).decryptor()
        return dec.update(data) + dec.finalize()

    def decrypt_ecb(self, key, data):
        dec = self._Cipher(self._algorithms.AES(key), self._modes.ECB()).decryptor()
        return dec.update(data) + dec.finalize()


class _PyCryptodome:
    def __init__(self):
        from Crypto.Cipher import AES

        self._AES = AES

    def decrypt(self, key, iv, data):
        return self._AES.new(key, self._AES.MODE_CBC, iv).decrypt(data)

    def decrypt_ecb(self, key, data):
        return self._AES.new(key, self._AES.MODE_ECB).decrypt(data)


def make_aes():
    """返回一个带 decrypt(key, iv, data) 方法的对象。"""
    if sys.platform == "darwin":
        try:
            return _CommonCrypto()
        except Exception:
            pass
    for cls in (_Cryptography, _PyCryptodome):
        try:
            return cls()
        except Exception:
            continue
    raise RuntimeError("找不到可用的 AES 实现：macOS 自带 CommonCrypto，或请安装 cryptography：python3 -m pip install --user cryptography")
