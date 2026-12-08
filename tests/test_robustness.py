# -*- coding: utf-8 -*-
from __future__ import annotations

import contextlib
import hashlib
import threading

import apsw
import pytest

from im_forensics.db import DecryptedDatabase, PageCipher
from im_forensics.db.errors import LockBytePageExclusion, PageAuthError
from im_forensics.db.layout import QQNT_LAYOUT, WECHAT_LAYOUT
from im_forensics.db.vfs import DecryptedVFS

from helpers import build_sqlite, encrypt_database, read_database_pages, write_wal


def _make_db(tmp_path, secret, rows=200, name="db.db"):
    plain = build_sqlite(
        tmp_path / "plain.db",
        ["CREATE TABLE demo(id INTEGER PRIMARY KEY, body TEXT)"]
        + [f"INSERT INTO demo(body) VALUES ('{('y' * 120)}-{i}')" for i in range(rows)],
    )
    target = tmp_path / name
    salt = encrypt_database(plain, target, WECHAT_LAYOUT, secret)
    return DecryptedDatabase(target, PageCipher(WECHAT_LAYOUT, secret)), salt, plain


@contextlib.contextmanager
def _connect(database, vfs):
    conn = apsw.Connection(
        database.path.as_uri() + "?immutable=1",
        flags=apsw.SQLITE_OPEN_READONLY | apsw.SQLITE_OPEN_URI,
        vfs=vfs.vfs_name,
    )
    try:
        yield conn
    finally:
        conn.close()
        vfs.clear_cache()
        vfs.unregister()


def _fingerprint(database):
    wal = database.wal_path
    return (
        hashlib.sha256(database.path.read_bytes()).hexdigest(),
        database.path.stat().st_mtime_ns,
        hashlib.sha256(wal.read_bytes()).hexdigest() if wal.exists() else None,
    )


def test_source_database_is_not_touched(tmp_path, wechat_key):
    database, _salt, _plain = _make_db(tmp_path, wechat_key)
    before = _fingerprint(database)
    with database.connect() as conn:
        conn.execute("SELECT count(*) FROM demo").fetchone()
    assert _fingerprint(database) == before
    assert not database.path.with_name(database.path.name + "-shm").exists()


def test_cache_is_released_after_connect(tmp_path, wechat_key):
    database, _salt, _plain = _make_db(tmp_path, wechat_key)
    with database.connect() as conn:
        conn.execute("SELECT count(*) FROM demo").fetchone()
    vfs = database.last_vfs
    assert vfs.stats.pages_decrypted > 0
    assert vfs._cache._bytes == 0


def test_cache_eviction(tmp_path, wechat_key):
    database, salt, _plain = _make_db(tmp_path, wechat_key, rows=400)
    vfs = DecryptedVFS(database.cipher, salt, cache_bytes=WECHAT_LAYOUT.page_size * 2)
    with _connect(database, vfs) as conn:
        conn.execute("SELECT count(*) FROM demo").fetchone()
    assert vfs.stats.cache_evictions > 0


def test_auth_retry_is_counted(tmp_path, wechat_key):
    database, salt, _plain = _make_db(tmp_path, wechat_key)
    pages = read_database_pages(database.path, WECHAT_LAYOUT)
    tampered = bytearray(pages[1])
    tampered[100] ^= 0xFF
    database.path.write_bytes(pages[0] + bytes(tampered) + b"".join(pages[2:]))

    vfs = DecryptedVFS(database.cipher, salt, retries=2)
    with pytest.raises(PageAuthError):
        with _connect(database, vfs) as conn:
            conn.execute("SELECT count(*) FROM demo").fetchone()
    assert vfs.stats.auth_retries == 2


def test_write_is_rejected_by_vfs(tmp_path, wechat_key):
    database, salt, _plain = _make_db(tmp_path, wechat_key)
    vfs = DecryptedVFS(database.cipher, salt)
    with pytest.raises(OSError):
        vfs.xOpen(str(database.path), [apsw.SQLITE_OPEN_READWRITE, 0])
    vfs.unregister()


def test_concurrent_connections_are_consistent(tmp_path, wechat_key):
    database, _salt, _plain = _make_db(tmp_path, wechat_key, rows=300)
    results = []
    errors = []

    def worker():
        try:
            with database.connect() as conn:
                results.append(conn.execute("SELECT count(*) FROM demo").fetchone()[0])
        except Exception as exc:  # noqa: BLE001 - 收集异常用于断言
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert results == [300] * 8


def test_wal_later_commit_wins(tmp_path, wechat_key):
    plain = build_sqlite(
        tmp_path / "plain.db",
        ["CREATE TABLE demo(id INTEGER PRIMARY KEY, body TEXT)"],
    )
    target = tmp_path / "db.db"
    salt = encrypt_database(plain, target, WECHAT_LAYOUT, wechat_key)

    first = bytearray(plain.read_bytes()[: WECHAT_LAYOUT.page_size])
    second = bytearray(first)
    second[100:104] = b"\x01\x02\x03\x04"
    write_wal(
        str(target) + "-wal",
        [(1, 1, bytes(first)), (1, 2, bytes(second))],
        WECHAT_LAYOUT,
        db_salt=salt,
        secret=wechat_key,
    )
    cipher = PageCipher(WECHAT_LAYOUT, wechat_key)
    database = DecryptedDatabase(target, cipher)
    vfs = DecryptedVFS(cipher, salt, wal=database._wal_snapshot())
    assert vfs._wal.pages[1] == bytes(second)
    assert vfs._wal.commits == 2
    vfs.unregister()


def test_lock_page_boundary_detection(tmp_path, wechat_key, qqnt_key):
    """越过锁字节页时必须能被识别，connect 明确拒绝而不是返回损坏数据。

    页数来自库头声明：把 Page 1 的页数字段改成越过锁字节位的值即可让
    真实文件走完整链路，不需要造一个 1GiB 的大文件。
    """
    # 先在普通库上确认不误报
    database, _salt, _plain = _make_db(tmp_path, wechat_key)
    assert database.boundary_error() is None
    assert database.page_count < WECHAT_LAYOUT.lock_page

    # 构造一个声明了越界页数的库：替换 Page 1 的页数字段后重新加密
    raw = bytearray((tmp_path / "plain.db").read_bytes())
    assert len(raw) > WECHAT_LAYOUT.page_size
    raw[28:32] = WECHAT_LAYOUT.lock_page.to_bytes(4, "big")
    big_plain = tmp_path / "big_plain.db"
    big_plain.write_bytes(bytes(raw))

    target = tmp_path / "big.db"
    encrypt_database(big_plain, target, WECHAT_LAYOUT, wechat_key)
    big = DecryptedDatabase(target, PageCipher(WECHAT_LAYOUT, wechat_key))

    error = big.boundary_error()
    assert isinstance(error, LockBytePageExclusion)
    assert error.lock_page == 262145
    assert error.first_blocked == 262145
    assert "不代表数据损坏" in str(error)
    with pytest.raises(LockBytePageExclusion):
        with big.connect():
            pass

    # QQ 布局（1024 字节私有头）走同样的真实加密文件链路
    qq_plain = bytearray((tmp_path / "plain.db").read_bytes())
    qq_plain[28:32] = QQNT_LAYOUT.lock_page.to_bytes(4, "big")
    (tmp_path / "qq_plain.db").write_bytes(bytes(qq_plain))
    qq_target = tmp_path / "qq.db"
    encrypt_database(tmp_path / "qq_plain.db", qq_target, QQNT_LAYOUT, qqnt_key)
    qq_db = DecryptedDatabase(qq_target, PageCipher(QQNT_LAYOUT, qqnt_key))
    qq_error = qq_db.boundary_error()
    assert isinstance(qq_error, LockBytePageExclusion)
    assert qq_error.lock_page == 262145
    assert "1GiB" in str(qq_error)
    with pytest.raises(LockBytePageExclusion):
        with qq_db.connect():
            pass


def test_wal_pushing_database_past_lock_page_is_detected(tmp_path, wechat_key):
    """WAL 把库撑过 1GiB 时，微信库也要报越界（不能静默读出错页）。"""
    database, salt, _plain = _make_db(tmp_path, wechat_key)
    assert database.boundary_error() is None

    # 只写 WAL 头与一帧，让 dbsize 声明越过锁字节页
    write_wal(
        str(database.path) + "-wal",
        [(2, WECHAT_LAYOUT.lock_page, bytes(WECHAT_LAYOUT.page_size))],
        WECHAT_LAYOUT,
        db_salt=salt,
        secret=wechat_key,
    )
    status = database.status()
    assert status.first_blocked == WECHAT_LAYOUT.lock_page
    with pytest.raises(LockBytePageExclusion):
        with database.connect():
            pass
