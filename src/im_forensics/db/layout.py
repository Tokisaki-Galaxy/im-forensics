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

    def __post_init__(self) -> None:
        if self.page_size <= 0:
            raise ValueError("page_size 必须为正")
        if self.iv_size + self.mac_size > self.reserve_size:
            raise ValueError("IV 与 MAC 长度之和不能超过保留区")
        if self.mac_size <= 0:
            raise ValueError("mac_size 必须为正")
        if self.salt_size <= 0:
            raise ValueError("salt_size 必须为正")
        if not self.raw_key and self.kdf_iterations <= 0:
            raise ValueError("非直接密钥模式必须指定 KDF 迭代次数")

    @property
    def mac_offset(self) -> int:
        """MAC 在页内的起始偏移。"""
        return self.page_size - self.reserve_size + self.iv_size

    def lock_page(self) -> int:
        """SQLite 预留的锁字节页页号（1 基）。

        SQLite 页管理器拒绝读写这一页。若数据库的页号范围覆盖它，说明
        该库的页编号基准与当前 SQLite 不同，读取会在这一页上失败。
        """
        return PENDING_BYTE // self.page_size + 1

    def crosses_lock_page(self, page_count: int) -> bool:
        """页号范围是否覆盖 SQLite 的锁字节页。"""
        return page_count >= self.lock_page()


WECHAT_LAYOUT = PageLayout()

QQNT_LAYOUT = PageLayout(
    header_size=1024,
    reserve_size=48,
    mac_size=20,
    mac_algorithm="sha1",
    kdf_iterations=0,
    raw_key=True,
)
