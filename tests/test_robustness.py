# -*- coding: utf-8 -*-
from __future__ import annotations

import contextlib
import hashlib
import threading

import apsw
import pytest

from im_forensics.db import DecryptedDatabase, PageCipher
from im_forensics.db.errors import PageAuthError
from im_forensics.db.layout import WECHAT_LAYOUT, PageLayout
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


def _lock_page_db(tmp_path, secret, layout):
    """造一个包含锁字节页的小库。

    真实库要到 1GiB 才会碰上锁字节页，测试里把 ``pending_byte`` 调小，
    几 KB 就能覆盖同一条判定，不必写一个真占 1GiB 的文件。
    """
    plain = build_sqlite(
        tmp_path / "plain.db",
        ["CREATE TABLE demo(id INTEGER PRIMARY KEY, body TEXT)"]
        + [f"INSERT INTO demo(body) VALUES ('row-{i}')" for i in range(200)],
    )
    target = tmp_path / "big.db"
    encrypt_database(plain, target, layout, secret)
    want = layout.page_size * (layout.lock_page + 2)
    with open(target, "ab") as handle:
        handle.truncate(want)
    return target


def test_database_containing_lock_page_stays_readable(tmp_path, wechat_key):
    """库包含锁字节页时不能整体拒绝：其余页照常可读，只给出风险提示。

    SQLite 核心永远不读写锁字节页，库长大到包含它之后，普通表扫描仍然
    正常，受影响的只有需要全库遍历的操作。整体判死会误杀所有超过 1GiB 的库。
    """
    layout = PageLayout(pending_byte=PageLayout().page_size * 6)
    target = _lock_page_db(tmp_path, wechat_key, layout)
    big = DecryptedDatabase(target, PageCipher(layout, wechat_key))

    assert big.page_count > layout.lock_page
    warning = big.lock_page_warning()
    assert warning is not None
    assert str(layout.lock_page) in warning
    assert big.status().first_blocked == layout.lock_page

    # 关键：连接必须成功，且能读出实际数据
    with big.connect() as conn:
        assert conn.execute("SELECT count(*) FROM demo").fetchone()[0] == 200


def test_qqnt_layout_containing_lock_page_stays_readable(tmp_path, qqnt_key):
    """QQ 的 1024 字节私有头不影响锁字节页判定，同样不能整体拒绝。"""
    layout = PageLayout(
        header_size=1024,
        reserve_size=48,
        mac_size=20,
        mac_algorithm="sha1",
        kdf_iterations=0,
        raw_key=True,
        pending_byte=PageLayout().page_size * 6,
    )
    target = _lock_page_db(tmp_path, qqnt_key, layout)
    db = DecryptedDatabase(target, PageCipher(layout, qqnt_key))

    assert db.lock_page_warning() is not None
    assert db.status().first_blocked == layout.lock_page
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM demo").fetchone()[0] == 200


def test_wal_pushing_database_past_lock_page_still_readable(tmp_path, wechat_key):
    """WAL 把库撑过锁字节页时同样只提示，不拒绝连接。"""
    # 边界放在主库页数之外，WAL 才会把它撑过去
    layout = PageLayout(pending_byte=PageLayout().page_size * 40)
    database, salt, _plain = _make_db(tmp_path, wechat_key)
    database = DecryptedDatabase(database.path, PageCipher(layout, wechat_key))
    assert database.page_count < layout.lock_page
    assert database.lock_page_warning() is None

    write_wal(
        str(database.path) + "-wal",
        [(2, layout.lock_page, bytes(layout.page_size))],
        layout,
        db_salt=salt,
        secret=wechat_key,
    )
    status = database.status()
    assert status.first_blocked == layout.lock_page
    assert database.lock_page_warning() is not None
    # 不阻断连接：能打开并读到 schema，说明没被整体判死
    with database.connect() as conn:
        assert conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] >= 1


def test_missing_temp_dir_gives_readable_error(monkeypatch):
    """临时文件打不开时，报错要说清是临时目录，而不是甩 SQLite 的原始错误。"""
    import apsw

    from im_forensics.db.vfs import DecryptedVFS

    def boom(*args, **kwargs):
        raise apsw.CantOpenError("unable to open database file")

    monkeypatch.setattr(apsw, "VFSFile", boom)
    vfs = DecryptedVFS(PageCipher(WECHAT_LAYOUT, bytes(range(32))), bytes(16))

    with pytest.raises(OSError) as info:
        vfs.xOpen(None, (apsw.SQLITE_OPEN_READWRITE | apsw.SQLITE_OPEN_CREATE, 0))
    message = str(info.value)
    assert "临时" in message
    assert "TEMP" in message
