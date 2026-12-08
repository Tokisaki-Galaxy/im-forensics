# -*- coding: utf-8 -*-
"""在线数据库读取层的异常类型。"""

from __future__ import annotations


class DatabaseError(RuntimeError):
    """在线数据库访问失败的基类。"""


class CipherError(DatabaseError):
    """解密过程中的错误。"""


class WrongKeyError(CipherError):
    """密钥与数据库不匹配（Page 1 校验失败）。"""

    def __init__(self, path: object):
        super().__init__(f"密钥校验失败，无法解开数据库: {path}")
        self.path = path


class PageAuthError(CipherError):
    """单页 HMAC 校验失败，通常意味着并发写入造成的撕裂读。"""

    def __init__(self, page_number: int):
        super().__init__(f"第 {page_number} 页校验失败")
        self.page_number = page_number
