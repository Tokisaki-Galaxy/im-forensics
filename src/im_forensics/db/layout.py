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
    def ciphertext_size(self) -> int:
        """非 Page 1 页中参与加密的字节数。"""
        return self.page_size - self.reserve_size

    @property
    def mac_offset(self) -> int:
        """MAC 在页内的起始偏移。"""
        return self.page_size - self.reserve_size + self.iv_size

    @property
    def wal_page_size(self) -> int:
        return self.page_size

    def ciphertext_size_for(self, page_number: int) -> int:
        """指定页中参与加密的字节数（Page 1 少了 salt）。"""
        if page_number == 1:
            return self.ciphertext_size - self.salt_size
        return self.ciphertext_size


WECHAT_LAYOUT = PageLayout()

QQNT_LAYOUT = PageLayout(
    header_size=1024,
    reserve_size=48,
    mac_size=20,
    mac_algorithm="sha1",
    kdf_iterations=0,
    raw_key=True,
)
