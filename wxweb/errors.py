# -*- coding: utf-8 -*-
"""统一的错误类型：code 给程序判断，message 给人看。"""


class EngineError(Exception):
    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code
