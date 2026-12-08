# -*- coding: utf-8 -*-
"""按需解密的只读 SQLite VFS。

SQLite 每读一页都经过 ``xRead``，这里把文件偏移换算成页号，命中缓存就
直接返回，否则解密该页。整库只在查询实际触达的页上付出 AES 代价。

同时负责用 WAL 快照覆盖主库中的旧页，使读取结果等于“客户端当前这一刻”
的数据。
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field

import apsw

from .cipher import PageCipher
from .errors import PageAuthError
from .layout import PageLayout
from .wal import EMPTY_SNAPSHOT, WalSnapshot

_NAME_LOCK = threading.Lock()
_NAME_COUNTER = 0

_WRITE_FLAGS = apsw.SQLITE_OPEN_READWRITE | apsw.SQLITE_OPEN_CREATE


def _next_vfs_name(prefix: str = "imforensics") -> str:
    global _NAME_COUNTER
    with _NAME_LOCK:
        _NAME_COUNTER += 1
        return f"{prefix}-{_NAME_COUNTER}"


@dataclass
class VfsStats:
    """解密统计，用于 CLI 展示与测试断言。"""

    pages_decrypted: int = 0
    cache_hits: int = 0
    cache_evictions: int = 0
    auth_retries: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record_decrypt(self) -> None:
        with self.lock:
            self.pages_decrypted += 1

    def record_hit(self) -> None:
        with self.lock:
            self.cache_hits += 1

    def record_retry(self) -> None:
        with self.lock:
            self.auth_retries += 1

    def record_eviction(self) -> None:
        with self.lock:
            self.cache_evictions += 1


class _PageCache:
    """按字节预算淘汰的 LRU 页缓存。"""

    def __init__(self, budget_bytes: int, stats: VfsStats):
        self._budget = max(budget_bytes, 0)
        self._items: OrderedDict[int, bytes] = OrderedDict()
        self._bytes = 0
        self._stats = stats
        self._lock = threading.Lock()

    def get(self, page_number: int) -> bytes | None:
        with self._lock:
            page = self._items.get(page_number)
            if page is None:
                return None
            self._items.move_to_end(page_number)
        self._stats.record_hit()
        return page

    def put(self, page_number: int, page: bytes) -> None:
        if self._budget <= 0 or len(page) > self._budget:
            return
        with self._lock:
            if page_number in self._items:
                return
            while self._bytes + len(page) > self._budget and self._items:
                _, evicted = self._items.popitem(last=False)
                self._bytes -= len(evicted)
                self._stats.record_eviction()
            self._items[page_number] = page
            self._bytes += len(page)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0


class DecryptedFile(apsw.VFSFile):
    """把解密后的页序列伪装成一个普通只读文件。"""

    def __init__(self, owner: "DecryptedVFS", filename, flags):
        super().__init__("", filename, flags)
        self._owner = owner

    def read_raw_page(self, page_number: int) -> bytes:
        layout = self._owner.layout
        offset = layout.header_size + (page_number - 1) * layout.page_size
        return super().xRead(layout.page_size, offset)

    def xRead(self, amount: int, offset: int) -> bytes:
        return self._owner.read(self, amount, offset)

    def xFileSize(self) -> int:
        return self._owner.file_size(super().xFileSize())

    def xFetch(self, amount: int, offset: int):
        # 不允许 mmap：默认 VFS 会映射到密文，必须走按页解密
        return None

    def xWrite(self, data: bytes, offset: int) -> None:
        raise OSError("在线数据库为只读挂载，拒绝写入")

    def xTruncate(self, size: int) -> None:
        raise OSError("在线数据库为只读挂载，拒绝截断")


class DecryptedVFS(apsw.VFS):
    """带按页解密能力的只读 VFS。"""

    def __init__(
        self,
        cipher: PageCipher,
        salt: bytes,
        wal: WalSnapshot = EMPTY_SNAPSHOT,
        cache_bytes: int = 0,
        retries: int = 4,
        name: str | None = None,
    ):
        self.vfs_name = name or _next_vfs_name()
        self._cipher = cipher
        self._layout: PageLayout = cipher.layout
        self._salt = salt
        self._wal = wal
        self._retries = max(retries, 0)
        self.stats = VfsStats()
        self._cache = _PageCache(cache_bytes, self.stats)
        super().__init__(self.vfs_name, "")

    # ------------------------------------------------------------------
    @property
    def layout(self) -> PageLayout:
        return self._layout

    @property
    def wal(self) -> WalSnapshot:
        return self._wal

    def clear_cache(self) -> None:
        self._cache.clear()

    def xOpen(self, name, flags):
        # SQLite 的 sorter 与临时表会以写标志打开临时文件（name 为 None），
        # 那是它自己的工作区，不属于源库，必须放行。
        if name is None:
            try:
                return apsw.VFSFile("", name, flags)
            except apsw.Error as exc:
                # 排序溢出到临时文件时才会走到这里，目录不可用是常见原因
                raise OSError(
                    "SQLite 无法创建临时文件，排序与临时表需要可写的临时目录；"
                    f"请检查 TEMP/TMP 指向的目录是否存在且可写（{exc}）"
                ) from exc
        if flags[0] & _WRITE_FLAGS:
            raise OSError("在线数据库为只读挂载，拒绝写入")
        return DecryptedFile(self, name, flags)

    # ------------------------------------------------------------------
    def file_size(self, raw_size: int) -> int:
        size = max(raw_size - self._layout.header_size, 0)
        if self._wal.page_count is not None:
            size = self._wal.page_count * self._layout.page_size
        return size

    def _page(self, file: DecryptedFile, page_number: int) -> bytes | None:
        cached = self._cache.get(page_number)
        if cached is not None:
            return cached

        wal_page = self._wal.pages.get(page_number)
        if wal_page is not None:
            self._cache.put(page_number, wal_page)
            return wal_page

        last_error: PageAuthError | None = None
        for attempt in range(self._retries + 1):
            raw = file.read_raw_page(page_number)
            if len(raw) < self._layout.page_size:
                return None
            try:
                page = self._cipher.decrypt_page(raw, page_number, self._salt)
            except PageAuthError as exc:
                last_error = exc
                if attempt < self._retries:
                    self.stats.record_retry()
                    time.sleep(0.002 * (attempt + 1))
                    continue
                raise
            self.stats.record_decrypt()
            self._cache.put(page_number, page)
            return page
        raise last_error or PageAuthError(page_number)

    def read(self, file: DecryptedFile, amount: int, offset: int) -> bytes:
        if amount <= 0 or offset < 0:
            return b""
        page_size = self._layout.page_size
        first = offset // page_size + 1
        last = (offset + amount - 1) // page_size + 1
        if self._wal.page_count is not None:
            last = min(last, self._wal.page_count)

        chunks: list[bytes] = []
        for page_number in range(first, last + 1):
            page = self._page(file, page_number)
            if page is None:
                break
            chunks.append(page)
        if not chunks:
            return b""
        begin = offset - (first - 1) * page_size
        return b"".join(chunks)[begin : begin + amount]


def unregister(vfs: DecryptedVFS) -> None:
    try:
        vfs.unregister()
    except Exception:  # pragma: no cover - 已卸载时保持幂等
        pass
