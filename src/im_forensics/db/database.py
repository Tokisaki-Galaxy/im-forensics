# -*- coding: utf-8 -*-
"""只读在线数据库对象。

一个 :class:`DecryptedDatabase` 对应磁盘上的一个加密库文件。它能：

- 在打开时校验密钥，密钥不对立即报 :class:`WrongKeyError`
- 每次 :meth:`connect` 重新读取 WAL，拿到当前已提交状态
- 以只读 ``immutable=1`` 方式挂载自定义 VFS，不产生任何副本文件
"""

from __future__ import annotations

import contextlib
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import apsw

from .cipher import PageCipher
from .errors import DatabaseError, WrongKeyError
from .layout import PageLayout
from .wal import EMPTY_SNAPSHOT, WalSnapshot, load_wal
from .vfs import DecryptedVFS, unregister

DEFAULT_CACHE_BYTES = 64 << 20


@dataclass(frozen=True)
class DatabaseStatus:
    """供 CLI 与测试使用的库状态摘要。"""

    path: Path
    page_size: int
    page_count: int
    wal_frames: int
    wal_applied: int
    wal_stale: int
    wal_page_count: int | None

    @property
    def size_bytes(self) -> int:
        return self.page_size * self.page_count

    @property
    def has_pending_wal(self) -> bool:
        return self.wal_applied > 0


class DecryptedDatabase:
    """单个加密数据库的只读访问入口。"""

    def __init__(
        self,
        path: str | Path,
        cipher: PageCipher,
        cache_bytes: int = DEFAULT_CACHE_BYTES,
        enable_wal: bool = True,
        retries: int = 4,
    ):
        self._path = Path(path).expanduser().resolve()
        self._cipher = cipher
        self._layout: PageLayout = cipher.layout
        self._cache_bytes = cache_bytes
        self._enable_wal = enable_wal
        self._retries = retries
        self.last_vfs: DecryptedVFS | None = None

        if not self._path.is_file():
            raise FileNotFoundError(f"数据库不存在: {self._path}")
        with open(self._path, "rb") as handle:
            handle.seek(self._layout.header_size)
            page1 = handle.read(self._layout.page_size)
        if len(page1) < self._layout.page_size:
            raise DatabaseError(f"数据库文件过小，无法读取 Page 1: {self._path}")
        self._salt = page1[: self._layout.salt_size]
        if not cipher.verify_page1(page1):
            raise WrongKeyError(self._path)
        header = self._decrypt_page1(page1)
        self._page1_page_count = struct.unpack(">I", header[28:32])[0]

    # ------------------------------------------------------------------
    @property
    def path(self) -> Path:
        return self._path

    @property
    def cipher(self) -> PageCipher:
        return self._cipher

    @property
    def layout(self) -> PageLayout:
        return self._layout

    @property
    def salt(self) -> bytes:
        return self._salt

    @property
    def wal_path(self) -> Path:
        return self._path.with_name(self._path.name + "-wal")

    # ------------------------------------------------------------------
    def _decrypt_page1(self, page1: bytes) -> bytes:
        return self._cipher.decrypt_page(page1, 1, self._salt)

    def _wal_snapshot(self) -> WalSnapshot:
        if not self._enable_wal:
            return EMPTY_SNAPSHOT
        return load_wal(self.wal_path, self._cipher, self._salt)

    def status(self) -> DatabaseStatus:
        """读取当前页数与 WAL 状态，用于体检与日志。"""
        wal = self._wal_snapshot()
        return DatabaseStatus(
            path=self._path,
            page_size=self._layout.page_size,
            page_count=self._page1_page_count,
            wal_frames=wal.total_frames,
            wal_applied=wal.applied_frames,
            wal_stale=wal.stale_frames,
            wal_page_count=wal.page_count,
        )

    # ------------------------------------------------------------------
    @contextlib.contextmanager
    def connect(self) -> Iterator[apsw.Connection]:
        """打开一个只读连接，退出时自动卸载 VFS。"""
        wal = self._wal_snapshot()
        vfs = DecryptedVFS(
            self._cipher,
            self._salt,
            wal=wal,
            cache_bytes=self._cache_bytes,
            retries=self._retries,
        )
        self.last_vfs = vfs
        uri = self._path.as_uri() + "?immutable=1"
        try:
            conn = apsw.Connection(
                uri,
                flags=apsw.SQLITE_OPEN_READONLY | apsw.SQLITE_OPEN_URI,
                vfs=vfs.vfs_name,
            )
        except Exception:
            unregister(vfs)
            raise
        try:
            yield conn
        finally:
            conn.close()
            unregister(vfs)

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        return f"DecryptedDatabase({self._path})"
