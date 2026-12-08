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


class LockPageBoundaryError(DatabaseError):
    """数据库页号范围覆盖 SQLite 锁字节页，无法用标准 SQLite 寻址。"""

    def __init__(self, path: object, lock_page: int, page_count: int):
        super().__init__(
            f"{path} 共 {page_count} 页，跨过了 SQLite 保留的锁字节页 {lock_page}，"
            "该页在当前 SQLite 构建下不可寻址。这是客户端私有头造成的页编号偏移，"
            "不代表数据损坏。"
        )
        self.path = path
        self.lock_page = lock_page
        self.page_count = page_count
