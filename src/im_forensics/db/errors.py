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
    """数据范围覆盖 SQLite 保留的锁字节页，该页及其后可寻址的部分不可用。

    SQLite 把文件 1GiB 偏移（4096 字节页下第 262145 页）留给锁字节，页
    管理器拒绝对这一页读写。库一旦长大到覆盖这个偏移：

    - 微信库没有私有头，页号与文件偏移对齐，越界只影响锁字节页及其后
      需要多级页映射的内容。
    - QQ NT 在文件前面额外有 1024 字节私有头，客户端自己用不影响，但
      交给标准 SQLite 时整库尺寸已经越界，无法完整寻址。

    锁字节页之前的页仍可正常读取，上面两种情况都不代表数据损坏。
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
