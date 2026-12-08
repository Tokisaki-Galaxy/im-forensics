# -*- coding: utf-8 -*-
"""只读在线数据库对象。

一个 :class:`DecryptedDatabase` 对应磁盘上的一个加密库文件。它能：

- 在打开时校验密钥，密钥不对立即报 :class:`WrongKeyError`
- 每次 :meth:`connect` 重新读取 WAL，拿到当前已提交状态
- 以只读 ``immutable=1`` 方式挂载自定义 VFS，不产生任何副本文件

关于 SQLite 锁字节页：SQLite 把文件 1GiB 偏移处（4096 字节页下即第
262145 页）保留给锁字节，页管理器拒绝寻址该页。QQ NT 在文件前面加了
1024 字节私有头，页号基准随之错开一页，库自身留空的“锁页”落在
262144。页数超过 262145 时，真实的 262145 页就在 SQLite 的保留位上。
遇到这种情况整库不可寻址，:meth:`boundary_error` 会返回带说明的错误，
而不是让它伪装成数据损坏。
"""

from __future__ import annotations

import contextlib
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import apsw

from .cipher import PageCipher
from .errors import DatabaseError, LockPageBoundaryError, WrongKeyError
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
    wal_commits: int
    wal_pages: int
    wal_stale: int
    wal_skipped: int

    @property
    def size_bytes(self) -> int:
        return self.page_size * self.page_count

    @property
    def has_pending_wal(self) -> bool:
        return self.wal_pages > 0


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
        page1 = self._read_page1()
        self._salt = page1[: self._layout.salt_size]
        header = cipher.decrypt_page(page1, 1, self._salt)
        self._page1_page_count = struct.unpack(">I", header[28:32])[0]

    # ------------------------------------------------------------------
    def _read_page1(self) -> bytes:
        """读取并校验 Page 1，撕裂读时重试，密钥错误时快速失败。"""
        previous: bytes | None = None
        for attempt in range(self._retries + 1):
            with open(self._path, "rb") as handle:
                handle.seek(self._layout.header_size)
                page1 = handle.read(self._layout.page_size)
            if len(page1) < self._layout.page_size:
                raise DatabaseError(f"数据库文件过小，无法读取 Page 1: {self._path}")
            if self._cipher.verify_page1(page1):
                return page1
            if previous == page1:
                # 重读结果一致，说明不是并发写入撕裂，而是密钥不匹配
                break
            previous = page1
            if attempt < self._retries:
                time.sleep(0.002 * (attempt + 1))
        raise WrongKeyError(self._path)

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
            page_count=wal.page_count or self._page1_page_count,
            wal_frames=wal.total_frames,
            wal_commits=wal.commits,
            wal_pages=len(wal.pages),
            wal_stale=wal.stale_frames,
            wal_skipped=wal.skipped_frames,
        )

    def boundary_error(self) -> LockPageBoundaryError | None:
        """页号覆盖 SQLite 锁字节页时返回可读的错误对象。"""
        status = self.status()
        lock_page = self._layout.lock_page()
        if status.page_count < lock_page:
            return None
        return LockPageBoundaryError(self._path, lock_page, status.page_count)

    # ------------------------------------------------------------------
    @contextlib.contextmanager
    def connect(self) -> Iterator[apsw.Connection]:
        """打开一个只读连接，退出时自动卸载 VFS。"""
        if self._layout.header_size:
            error = self.boundary_error()
            if error is not None:
                raise error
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
            vfs.clear_cache()
            unregister(vfs)
            raise
        try:
            yield conn
        finally:
            conn.close()
            vfs.clear_cache()
            unregister(vfs)
