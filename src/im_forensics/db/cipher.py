# -*- coding: utf-8 -*-
"""SQLCipher 页解密与密钥派生。

密钥流程（微信 4.x）::

    passphrase --PBKDF2-SHA512(256000, salt)--> enc_key(32)
    enc_key   --PBKDF2-SHA512(2, salt ^ 0x3a)--> mac_key(32)

QQ NT 直接在内存中拿到 enc_key，因此只需要第二步。
"""

from __future__ import annotations

import hashlib
import hmac
import struct
import threading
from concurrent.futures import ThreadPoolExecutor

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .errors import PageAuthError
from .layout import SQLITE_HEADER, PageLayout

_MAC_ALGORITHMS = {"sha1": hashlib.sha1, "sha256": hashlib.sha256, "sha512": hashlib.sha512}


class PageCipher:
    """单个密钥对应的页解密器，按 salt 缓存派生结果。"""

    def __init__(self, layout: PageLayout, secret: bytes | str):
        if isinstance(secret, str):
            secret = bytes.fromhex(secret)
        if layout.raw_key:
            if len(secret) != 32:
                raise ValueError("直接密钥模式要求 32 字节密钥")
        elif not secret:
            raise ValueError("passphrase 不能为空")
        if layout.mac_algorithm not in _MAC_ALGORITHMS:
            raise ValueError(f"不支持的 MAC 算法: {layout.mac_algorithm}")

        self._layout = layout
        self._secret = bytes(secret)
        self._mac_algorithm = _MAC_ALGORITHMS[layout.mac_algorithm]
        self._keys: dict[bytes, tuple[bytes, bytes]] = {}
        self._lock = threading.Lock()

    @property
    def layout(self) -> PageLayout:
        return self._layout

    # ------------------------------------------------------------------
    # 密钥派生
    # ------------------------------------------------------------------
    def _derive(self, salt: bytes) -> tuple[bytes, bytes]:
        layout = self._layout
        if layout.raw_key:
            enc_key = self._secret
        else:
            enc_key = hashlib.pbkdf2_hmac(
                "sha512", self._secret, salt, layout.kdf_iterations, 32
            )
        mac_salt = bytes(byte ^ 0x3A for byte in salt)
        mac_key = hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, 32)
        return enc_key, mac_key

    def keys(self, salt: bytes) -> tuple[bytes, bytes]:
        """返回 (enc_key, mac_key)，同一 salt 只派生一次。"""
        with self._lock:
            cached = self._keys.get(salt)
        if cached is not None:
            return cached
        derived = self._derive(salt)
        with self._lock:
            self._keys[salt] = derived
        return derived

    def warm(self, salts: list[bytes], workers: int = 6) -> None:
        """并行派生多个数据库的密钥。

        每个数据库 salt 不同，PBKDF2 结果无法复用；批量预热可以把
        ``0.5s × 分卷数`` 的串行开销压到一次 0.5s 左右。
        """
        pending = []
        seen = set()
        with self._lock:
            for salt in salts:
                if salt in seen or salt in self._keys:
                    continue
                seen.add(salt)
                pending.append(salt)
        if not pending:
            return
        if len(pending) == 1:
            self.keys(pending[0])
            return
        with ThreadPoolExecutor(max_workers=min(workers, len(pending))) as pool:
            list(pool.map(self.keys, pending))

    # ------------------------------------------------------------------
    # 页解密
    # ------------------------------------------------------------------
    def _mac_matches(
        self, raw: bytes, page_number: int, salt: bytes, skip: int
    ) -> bool:
        layout = self._layout
        _, mac_key = self.keys(salt)
        covered = raw[skip : layout.page_size - layout.reserve_size + layout.iv_size]
        digest = hmac.new(
            mac_key, covered + struct.pack("<I", page_number), self._mac_algorithm
        ).digest()
        stored = raw[layout.mac_offset : layout.mac_offset + layout.mac_size]
        return hmac.compare_digest(digest[: layout.mac_size], stored)

    def verify_page1(self, raw: bytes) -> bool:
        """校验 Page 1 的 HMAC，用于判断密钥是否匹配。"""
        layout = self._layout
        if len(raw) < layout.page_size:
            return False
        salt = raw[: layout.salt_size]
        try:
            return self._mac_matches(raw, 1, salt, layout.salt_size)
        except ValueError:
            return False

    def decrypt_page(self, raw: bytes, page_number: int, salt: bytes) -> bytes:
        """解密主库中的一页，校验失败抛出 :class:`PageAuthError`。"""
        layout = self._layout
        if len(raw) < layout.page_size:
            raise ValueError(
                f"第 {page_number} 页长度不足 {layout.page_size} 字节"
            )
        raw = raw[: layout.page_size]
        skip = layout.salt_size if page_number == 1 else 0
        if not self._mac_matches(raw, page_number, salt, skip):
            raise PageAuthError(page_number)

        enc_key, _ = self.keys(salt)
        iv_start = layout.page_size - layout.reserve_size
        iv = raw[iv_start : iv_start + layout.iv_size]
        body = raw[skip : iv_start]
        plain = Cipher(algorithms.AES(enc_key), modes.CBC(iv)).decryptor().update(body)

        if page_number == 1:
            page = SQLITE_HEADER + plain
        else:
            page = plain
        if len(page) < layout.page_size:
            page += b"\x00" * (layout.page_size - len(page))
        return page

    def decrypt_wal_frame(
        self, raw: bytes, page_number: int, salt: bytes
    ) -> bytes | None:
        """解密 WAL 中的一帧，校验失败返回 ``None``。

        WAL 帧里 Page 1 是否带 salt 前缀取决于 SQLCipher 版本，这里两种
        布局都尝试，以明文是否以 SQLite 文件头开头作为判据。
        """
        layout = self._layout
        if len(raw) < layout.page_size:
            return None
        raw = raw[: layout.page_size]

        skips = (0, layout.salt_size) if page_number == 1 else (0,)
        enc_key, _ = self.keys(salt)
        iv_start = layout.page_size - layout.reserve_size
        iv = raw[iv_start : iv_start + layout.iv_size]

        for skip in skips:
            if not self._mac_matches(raw, page_number, salt, skip):
                continue
            plain = (
                Cipher(algorithms.AES(enc_key), modes.CBC(iv))
                .decryptor()
                .update(raw[skip:iv_start])
            )
            if page_number == 1:
                if skip == 0:
                    if plain[: len(SQLITE_HEADER)] != SQLITE_HEADER:
                        continue
                    page = plain
                else:
                    page = SQLITE_HEADER + plain
            else:
                page = plain
            if len(page) < layout.page_size:
                page += b"\x00" * (layout.page_size - len(page))
            return page
        return None
