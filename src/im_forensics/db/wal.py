# -*- coding: utf-8 -*-
"""WAL 帧解析与校验。

客户端运行时，最近的提交常常还留在 ``-wal`` 里。只读连接使用
``immutable=1`` 绕开 SQLite 的共享内存锁，因此需要自己按 SQLite 的语义
回放已提交帧：

1. 只接受 salt 与 WAL 头一致的帧。文件被复位后旧的帧仍残留在磁盘上，
   它们的 salt 属于上一个世代，必须丢弃。
2. 只有出现过提交帧（帧头 dbsize 非 0）的帧才生效，未提交的事务丢弃。
3. 每一帧都做 HMAC 校验，撕裂读出来的半帧直接跳过。
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

from .cipher import PageCipher
from .layout import PageLayout

WAL_MAGIC = (0x377F0682, 0x377F0683)
WAL_HEADER_SIZE = 32
WAL_FRAME_HEADER_SIZE = 24


@dataclass(frozen=True)
class WalSnapshot:
    """某一时刻 WAL 中已提交页的快照。"""

    pages: dict[int, bytes] = field(default_factory=dict)
    page_count: int | None = None
    total_frames: int = 0
    applied_frames: int = 0
    skipped_frames: int = 0
    stale_frames: int = 0

    @property
    def committed(self) -> bool:
        return bool(self.pages)

    @property
    def page_size(self) -> int:
        return len(next(iter(self.pages.values()))) if self.pages else 0


EMPTY_SNAPSHOT = WalSnapshot()


def load_wal(
    wal_path: str | Path,
    cipher: PageCipher,
    salt: bytes,
) -> WalSnapshot:
    """读取并解析 WAL，返回可在用户态回放的页快照。"""
    layout: PageLayout = cipher.layout
    path = Path(wal_path)
    try:
        raw = path.read_bytes()
    except OSError:
        return EMPTY_SNAPSHOT

    if len(raw) < WAL_HEADER_SIZE:
        return EMPTY_SNAPSHOT

    magic, _version, page_size, _checkpoint, salt1, salt2, _ck1, _ck2 = struct.unpack(
        ">8I", raw[:WAL_HEADER_SIZE]
    )
    if magic not in WAL_MAGIC or page_size != layout.page_size:
        return EMPTY_SNAPSHOT

    frame_size = WAL_FRAME_HEADER_SIZE + page_size
    offset = WAL_HEADER_SIZE
    total = applied = skipped = stale = 0
    pending: dict[int, bytes] = {}
    committed: dict[int, bytes] = {}
    page_count: int | None = None

    while offset + frame_size <= len(raw):
        header = raw[offset : offset + WAL_FRAME_HEADER_SIZE]
        page_number, db_size, frame_salt1, frame_salt2, _fck1, _fck2 = struct.unpack(
            ">6I", header
        )
        frame = raw[offset + WAL_FRAME_HEADER_SIZE : offset + frame_size]
        offset += frame_size
        total += 1

        if page_number <= 0:
            break
        if (frame_salt1, frame_salt2) != (salt1, salt2):
            stale += 1
            continue

        plain = cipher.decrypt_wal_frame(frame, page_number, salt)
        if plain is None:
            skipped += 1
            continue

        pending[page_number] = plain
        if db_size:
            committed.update(pending)
            pending.clear()
            page_count = db_size
            applied += 1

    return WalSnapshot(
        pages=committed,
        page_count=page_count,
        total_frames=total,
        applied_frames=applied,
        skipped_frames=skipped,
        stale_frames=stale,
    )
