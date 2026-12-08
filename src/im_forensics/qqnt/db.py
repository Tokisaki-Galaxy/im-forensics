# -*- coding: utf-8 -*-
"""QQ NT 在线数据库集合。

QQ NT 的库文件前面有 1024 字节私有头，SQLCipher 无法直接识别，因此这里
用 :mod:`im_forensics.db` 的只读 VFS 按页解密，不再生成明文副本。
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Iterator

import apsw

from ..db import DEFAULT_CACHE_BYTES, DecryptedDatabase, PageCipher
from ..db.layout import QQNT_LAYOUT
from .common.config import MESSAGE_DB, PROFILE_DB, QQConfigManager
from .common.db_locator import QQNTLocator


class QQStore:
    """指向一个 QQ 账号 ``nt_db`` 目录的只读数据库集合。"""

    def __init__(
        self,
        uin: int,
        db_dir: str | Path,
        config_manager: QQConfigManager | None = None,
        cache_bytes: int = DEFAULT_CACHE_BYTES,
    ):
        self._uin = int(uin)
        self._db_dir = Path(db_dir).expanduser().resolve()
        self._config = config_manager or QQConfigManager()
        self._cache_bytes = cache_bytes
        self._ciphers: dict[str, PageCipher] = {}
        self._databases: dict[str, DecryptedDatabase] = {}

    @classmethod
    def from_config(
        cls,
        config_manager: QQConfigManager | None = None,
        cache_bytes: int = DEFAULT_CACHE_BYTES,
    ) -> "QQStore":
        manager = config_manager or QQConfigManager()
        locator = QQNTLocator(manager)
        uin, db_dir, _msg_db, _profile_db = locator.get_default_account()
        return cls(uin, db_dir, config_manager=manager, cache_bytes=cache_bytes)

    # ------------------------------------------------------------------
    @property
    def uin(self) -> int:
        return self._uin

    @property
    def db_dir(self) -> Path:
        return self._db_dir

    @property
    def config(self) -> QQConfigManager:
        return self._config

    def path(self, name: str) -> Path:
        return self._db_dir / name

    def key_hex(self, name: str) -> str:
        """取（必要时从进程内存提取）指定库的密钥。"""
        from .crypto.key_extractor import QQKeyExtractor

        return QQKeyExtractor(self._config).get_or_extract_key(self.path(name))

    def lock_page_warning(self, name: str) -> str | None:
        """库包含 SQLite 锁字节页时返回风险说明。"""
        return self.database(name).lock_page_warning()

    def database(self, name: str) -> DecryptedDatabase:
        cached = self._databases.get(name)
        if cached is None:
            cipher = self._ciphers.get(name)
            if cipher is None:
                cipher = PageCipher(QQNT_LAYOUT, bytes.fromhex(self.key_hex(name)))
                self._ciphers[name] = cipher
            cached = DecryptedDatabase(
                self.path(name), cipher, cache_bytes=self._cache_bytes
            )
            self._databases[name] = cached
        return cached

    @contextlib.contextmanager
    def connect(self, name: str) -> Iterator[apsw.Connection]:
        with self.database(name).connect() as conn:
            yield conn

    def connect_messages(self):
        return self.connect(MESSAGE_DB)

    def connect_profile(self):
        return self.connect(PROFILE_DB)
