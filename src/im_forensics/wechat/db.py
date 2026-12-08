# -*- coding: utf-8 -*-
"""微信在线数据库集合。

同一个微信账号下所有库共享一把 passphrase，因此密钥派生只在第一次访问
某个库的 salt 时发生；批量访问多个分卷前可以调用 :meth:`WeChatStore.warm`
并行预热，把 PBKDF2 的开销压到一次。
"""

from __future__ import annotations

import contextlib
import re
from pathlib import Path
from typing import Iterator

import apsw

from ..db import DEFAULT_CACHE_BYTES, DecryptedDatabase, PageCipher
from ..db.layout import WECHAT_LAYOUT
from .common.config import WeChatConfig

_SHARD_PATTERN = re.compile(r"^message_\d+\.db$")


class WeChatStore:
    """指向一个在线 ``db_storage`` 目录的只读数据库集合。"""

    def __init__(
        self,
        db_dir: str | Path,
        key: bytes | str,
        cache_bytes: int = DEFAULT_CACHE_BYTES,
    ):
        self._db_dir = Path(db_dir).expanduser().resolve()
        if not (self._db_dir / "contact" / "contact.db").is_file():
            raise FileNotFoundError(f"不是有效的微信 db_storage 目录: {self._db_dir}")
        if isinstance(key, str):
            key = bytes.fromhex(key)
        if len(key) != 32:
            raise ValueError("微信数据库密钥必须是 32 字节")
        self._cipher = PageCipher(WECHAT_LAYOUT, key)
        self._cache_bytes = cache_bytes
        self._databases: dict[str, DecryptedDatabase] = {}

    @classmethod
    def from_config(
        cls,
        db_dir: str | Path | None = None,
        key: str | bytes | None = None,
        cache_bytes: int = DEFAULT_CACHE_BYTES,
    ) -> "WeChatStore":
        from .common.db_locator import locate_wechat_db_dir

        resolved_dir = locate_wechat_db_dir(db_dir)
        resolved_key = key if key is not None else WeChatConfig().key_bytes()
        return cls(resolved_dir, resolved_key, cache_bytes=cache_bytes)

    # ------------------------------------------------------------------
    @property
    def db_dir(self) -> Path:
        return self._db_dir

    @property
    def cipher(self) -> PageCipher:
        return self._cipher

    def path(self, relative: str | Path) -> Path:
        candidate = Path(relative)
        if candidate.is_absolute():
            return candidate
        return self._db_dir / candidate

    def database(self, relative: str | Path) -> DecryptedDatabase:
        key = str(Path(relative).as_posix())
        cached = self._databases.get(key)
        if cached is None:
            cached = DecryptedDatabase(
                self.path(relative),
                self._cipher,
                cache_bytes=self._cache_bytes,
            )
            self._databases[key] = cached
        return cached

    @contextlib.contextmanager
    def connect(self, relative: str | Path) -> Iterator[apsw.Connection]:
        with self.database(relative).connect() as conn:
            yield conn

    def message_shards(self) -> list[Path]:
        """按体积无关的稳定顺序返回全部分卷库路径。"""
        shards = [
            path
            for path in self._db_dir.glob("message/message_*.db")
            if _SHARD_PATTERN.match(path.name)
        ]
        return sorted(shards)

    def warm(self, relatives: list[str | Path]) -> None:
        """并行派生若干分卷的密钥（只读 Page 1 取 salt）。"""
        salts: list[bytes] = []
        for relative in relatives:
            path = self.path(relative)
            try:
                with open(path, "rb") as handle:
                    handle.seek(WECHAT_LAYOUT.header_size)
                    salt = handle.read(WECHAT_LAYOUT.salt_size)
            except OSError:
                continue
            if len(salt) == WECHAT_LAYOUT.salt_size:
                salts.append(salt)
        self._cipher.warm(salts)
