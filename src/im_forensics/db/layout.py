# -*- coding: utf-8 -*-
"""SQLCipher 物理页布局描述。

两个客户端共用同一套 AES-256-CBC 逐页加密结构，差别只在参数：

============  ==========  =========  =========  =======  =========
客户端        私有头      保留区      MAC 算法    MAC 长   KDF
============  ==========  =========  =========  =======  =========
微信 4.x      0           80         SHA-512    64       256000 轮
QQ NT         1024        48         SHA-1      20       直接给密钥
============  ==========  =========  =========  =======  =========

每页结构（非 Page 1）::

    [密文 page_size - reserve][IV 16][MAC][保留区剩余字节]

Page 1 在密文前额外有 16 字节 salt；解密后需要补回 SQLite 标准文件头。
"""

from __future__ import annotations

from dataclasses import dataclass

SQLITE_HEADER = b"SQLite format 3\x00"

#: SQLite 锁字节所在偏移，页号由此推导（见 :meth:`PageLayout.lock_page`）。
PENDING_BYTE = 0x40000000


@dataclass(frozen=True)
class PageLayout:
    """一页物理布局的完整描述。"""

    page_size: int = 4096
    header_size: int = 0
    salt_size: int = 16
    iv_size: int = 16
    reserve_size: int = 80
    mac_size: int = 64
    mac_algorithm: str = "sha512"
    kdf_iterations: int = 256_000
    raw_key: bool = False
    #: 锁字节所在偏移。只在测试里改小，让边界用例不必造 1GiB 文件。
    pending_byte: int = PENDING_BYTE

    def __post_init__(self) -> None:
        if self.page_size <= 0:
            raise ValueError("page_size 必须为正")
        if self.iv_size + self.mac_size > self.reserve_size:
            raise ValueError("IV 与 MAC 长度之和不能超过保留区")
        if self.mac_size <= 0:
            raise ValueError("mac_size 必须为正")
        if self.salt_size <= 0:
            raise ValueError("salt_size 必须为正")
        if self.pending_byte <= 0:
            raise ValueError("pending_byte 必须为正")
        if not self.raw_key and self.kdf_iterations <= 0:
            raise ValueError("非直接密钥模式必须指定 KDF 迭代次数")

    @property
    def mac_offset(self) -> int:
        """MAC 在页内的起始偏移。"""
        return self.page_size - self.reserve_size + self.iv_size

    @property
    def lock_page(self) -> int:
        """SQLite 逻辑页号中的锁字节页（1 基）。

        SQLite 把文件 1GiB 偏移留给锁字节，核心永远不读写这一页。注意这里
        算的是**逻辑页号**：VFS 交给 SQLite 的视图已经剥掉 ``header_size``，
        所以私有头不参与换算，第 262145 个逻辑页的起点正好是 1GiB。
        """
        return self.pending_byte // self.page_size + 1

    def blocked_from(self, page_count: int) -> int | None:
        """页数是否包含锁字节页；包含时返回该页号，否则 ``None``。

        这只用于提示风险，不代表整库不可用。锁字节页之外的数据照常可读，
        受影响的只有需要全库遍历的操作，例如 ``PRAGMA integrity_check``
        与 ``dbstat``。
        """
        if page_count < self.lock_page:
            return None
        return self.lock_page


WECHAT_LAYOUT = PageLayout()

QQNT_LAYOUT = PageLayout(
    header_size=1024,
    reserve_size=48,
    mac_size=20,
    mac_algorithm="sha1",
    kdf_iterations=0,
    raw_key=True,
)
