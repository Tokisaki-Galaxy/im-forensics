# -*- coding: utf-8 -*-
from __future__ import annotations

from im_forensics.db.cipher import PageCipher
from im_forensics.db.layout import WECHAT_LAYOUT
from im_forensics.db.wal import load_wal

from helpers import build_sqlite, encrypt_database, write_wal

WAL_SALT = (0x11223344, 0x55667788)


def _page(seed: int) -> bytes:
    payload = bytes([seed]) * (WECHAT_LAYOUT.page_size - WECHAT_LAYOUT.reserve_size)
    return payload + b"\x00" * WECHAT_LAYOUT.reserve_size


def _setup(tmp_path, key):
    plain = tmp_path / "plain.db"
    build_sqlite(plain, ["CREATE TABLE demo(id INTEGER PRIMARY KEY)"])
    encrypted = tmp_path / "db.db"
    salt = encrypt_database(plain, encrypted, WECHAT_LAYOUT, key)
    cipher = PageCipher(WECHAT_LAYOUT, key)
    return encrypted, cipher, salt


def test_committed_frames_are_applied(tmp_path, wechat_key):
    encrypted, cipher, salt = _setup(tmp_path, wechat_key)
    write_wal(
        str(encrypted) + "-wal",
        [(5, 0, _page(1)), (6, 2, _page(2))],
        WECHAT_LAYOUT,
        db_salt=salt,
        secret=wechat_key,
        wal_salt=WAL_SALT,
    )
    snapshot = load_wal(str(encrypted) + "-wal", cipher, salt)
    assert snapshot.applied_frames == 1
    assert snapshot.page_count == 2
    assert snapshot.pages[5] == _page(1)
    assert snapshot.pages[6] == _page(2)
    assert snapshot.committed is True


def test_uncommitted_tail_is_dropped(tmp_path, wechat_key):
    encrypted, cipher, salt = _setup(tmp_path, wechat_key)
    write_wal(
        str(encrypted) + "-wal",
        [(5, 0, _page(1))],
        WECHAT_LAYOUT,
        db_salt=salt,
        secret=wechat_key,
        wal_salt=WAL_SALT,
    )
    snapshot = load_wal(str(encrypted) + "-wal", cipher, salt)
    assert snapshot.pages == {}
    assert snapshot.total_frames == 1


def test_stale_generation_is_ignored(tmp_path, wechat_key):
    encrypted, cipher, salt = _setup(tmp_path, wechat_key)
    write_wal(
        str(encrypted) + "-wal",
        [(5, 1, _page(1))],
        WECHAT_LAYOUT,
        db_salt=salt,
        secret=wechat_key,
        wal_salt=WAL_SALT,
        frame_salt=(0, 0),
    )
    snapshot = load_wal(str(encrypted) + "-wal", cipher, salt)
    assert snapshot.stale_frames == 1
    assert snapshot.pages == {}


def test_corrupted_frame_is_skipped(tmp_path, wechat_key):
    encrypted, cipher, salt = _setup(tmp_path, wechat_key)
    path = str(encrypted) + "-wal"
    write_wal(
        path,
        [(5, 1, _page(1))],
        WECHAT_LAYOUT,
        db_salt=salt,
        secret=wechat_key,
        wal_salt=WAL_SALT,
    )
    raw = bytearray(open(path, "rb").read())
    raw[32 + 24 + 8] ^= 0xFF  # 篡改密文
    open(path, "wb").write(bytes(raw))

    snapshot = load_wal(path, cipher, salt)
    assert snapshot.skipped_frames == 1
    assert snapshot.pages == {}


def test_page_one_frame_without_salt_prefix(tmp_path, wechat_key):
    encrypted, cipher, salt = _setup(tmp_path, wechat_key)
    plain_pages = tmp_path / "plain.db"
    page1 = plain_pages.read_bytes()[: WECHAT_LAYOUT.page_size]
    assert page1[:16] == b"SQLite format 3\x00"

    write_wal(
        str(encrypted) + "-wal",
        [(1, 1, page1)],
        WECHAT_LAYOUT,
        db_salt=salt,
        secret=wechat_key,
        wal_salt=WAL_SALT,
    )
    snapshot = load_wal(str(encrypted) + "-wal", cipher, salt)
    assert snapshot.pages[1] == page1


def test_invalid_header_returns_empty(tmp_path, wechat_key):
    encrypted, cipher, salt = _setup(tmp_path, wechat_key)
    path = str(encrypted) + "-wal"
    open(path, "wb").write(b"\x00" * 64)
    assert load_wal(path, cipher, salt).pages == {}


def test_truncated_tail_is_ignored(tmp_path, wechat_key):
    encrypted, cipher, salt = _setup(tmp_path, wechat_key)
    path = str(encrypted) + "-wal"
    write_wal(
        path,
        [(5, 1, _page(1))],
        WECHAT_LAYOUT,
        db_salt=salt,
        secret=wechat_key,
        wal_salt=WAL_SALT,
    )
    with open(path, "ab") as handle:
        handle.write(b"\x00" * 100)
    snapshot = load_wal(path, cipher, salt)
    assert snapshot.pages[5] == _page(1)
