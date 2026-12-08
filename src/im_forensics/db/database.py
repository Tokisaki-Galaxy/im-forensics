# -*- coding: utf-8 -*-
"""只读在线数据库对象。

一个 :class:`DecryptedDatabase` 对应磁盘上的一个加密库文件。它能：

- 在打开时校验密钥，密钥不对立即报 :class:`WrongKeyError`
- 每次 :meth:`connect` 重新读取 WAL，拿到当前已提交状态
- 以只读 ``immutable=1`` 方式挂载自定义 VFS，不产生任何副本文件

SQLite 把文件 1GiB 偏移（4096 字节页下第 262145 页）留给锁字节，页管理器
拒绝读写这一页及其后的二级映射表。微信库没有私有头，页号与文件偏移对齐，
只有 WAL 把库撑过 1GiB 时才会撞上；QQ NT 的私有头让页号整体偏移一页，库
一旦够大就必然越过保留位。两种情况都由 :meth:`boundary_error` 明确报告。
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
from .errors import DatabaseError, LockBytePageExclusion, WrongKeyError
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
    wal_ignored: bool
    first_blocked: int | None

    @property
    def size_bytes(self) -> int:
        return self.page_size * self.page_count

    @property
    def has_pending_wal(self) -> bool:
        return self.wal_pages > 0

    @property
    def blocked(self) -> bool:
        return self.first_blocked is not None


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
        self._header_page_count = struct.unpack(">I", header[28:32])[0]
        physical = (
            self._path.stat().st_size - self._layout.header_size
        ) // self._layout.page_size
        self._page_count = max(self._header_page_count, physical)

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

    @property
    def page_count(self) -> int:
        """物理页数（主库头声明与文件实际取大者）。"""
        return self._page_count

    # ------------------------------------------------------------------
    def _wal_snapshot(self) -> WalSnapshot:
        if not self._enable_wal:
            return EMPTY_SNAPSHOT
        return load_wal(self.wal_path, self._cipher, self._salt)

    def status(self) -> DatabaseStatus:
        """读取当前页数与 WAL 状态，用于体检与日志。"""
        wal = self._wal_snapshot()
        effective_pages = max(self._page_count, wal.page_count or 0)
        first_blocked = self._layout.blocked_from(effective_pages)
        return DatabaseStatus(
            path=self._path,
            page_size=self._layout.page_size,
            page_count=effective_pages,
            wal_frames=wal.total_frames,
            wal_commits=wal.commits,
            wal_pages=len(wal.pages),
            wal_stale=wal.stale_frames,
            wal_skipped=wal.skipped_frames,
            wal_ignored=wal.ignored,
            first_blocked=first_blocked,
        )

    def boundary_error(self) -> LockBytePageExclusion | None:
        """数据跨过锁字节页时返回带说明的错误对象。"""
        status = self.status()
        if status.first_blocked is None:
            return None
        if self._layout.header_size:
            reason = (
                f"共 {status.page_count} 页，含 1024 字节私有头后整库尺寸已越过 1GiB 保留位"
            )
        else:
            reason = "库已超过 1GiB 保留位"
        return LockBytePageExclusion(
            self._path, self._layout.lock_page, status.first_blocked, reason
        )

    def wal_note(self) -> str | None:
        """WAL 未能解析时的说明，供 doctor 提示实际页数未知。"""
        if self._wal_snapshot().ignored:
            return "WAL 版本不符已忽略，实际页数未知"
        return None

    # ------------------------------------------------------------------
    @contextlib.contextmanager
    def connect(self) -> Iterator[apsw.Connection]:
        """打开一个只读连接，退出时自动卸载 VFS。"""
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
