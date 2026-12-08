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


class LockBytePageExclusion(DatabaseError):
    """数据范围跨过 SQLite 锁字节页，越界页无法寻址。

    SQLite 把文件 1GiB 偏移（4096 字节页下第 262145 页）留给锁字节，
    页管理器拒绝对它读或写，这一页之后的内容需要二级页映射表，而 SQLite
    把该位置的表清零。两种情况会撞上：

    - 微信的 WAL 把库撑过 1GiB，越界页读出来是零页或错页。
    - QQ NT 的 1024 字节私有头让页号整体偏移一页，库足够大时真实数据页
      落在锁字节位上，SQLite 在它之前就判定为损坏。

    两种情况下锁字节页之前的页都能正常读取，之后的页不可用。
    """

    def __init__(self, path: object, lock_page: int, first_blocked: int, reason: str):
        super().__init__(
            f"{path}：{reason}。SQLite 保留的锁字节页是第 {lock_page} 页，"
            f"第 {first_blocked} 页起无法寻址；之前的页仍可正常读取，"
            "这不代表数据损坏。"
        )
        self.path = path
        self.lock_page = lock_page
        self.first_blocked = first_blocked
