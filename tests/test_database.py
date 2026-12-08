# -*- coding: utf-8 -*-
from __future__ import annotations

import pytest
import apsw

from im_forensics.db import DecryptedDatabase, PageCipher
from im_forensics.db.errors import PageAuthError, WrongKeyError
from im_forensics.db.layout import QQNT_LAYOUT, WECHAT_LAYOUT

from helpers import build_sqlite, encrypt_database, read_database_pages, write_wal


def _build_plain(tmp_path, rows: int = 300) -> "object":
    path = tmp_path / "plain.db"
    statements = ["CREATE TABLE demo(id INTEGER PRIMARY KEY, body TEXT)"]
    statements += [f"INSERT INTO demo(body) VALUES ('{('x' * 200)}-{i}')" for i in range(rows)]
    return build_sqlite(path, statements)


def _make_db(tmp_path, layout, secret, name="db.db", rows=300):
    plain = _build_plain(tmp_path, rows)
    target = tmp_path / name
    salt = encrypt_database(plain, target, layout, secret)
    cipher = PageCipher(layout, secret)
    return DecryptedDatabase(target, cipher), salt, plain


def test_query_reads_decrypted_rows(tmp_path, wechat_key):
    database, _salt, _plain = _make_db(tmp_path, WECHAT_LAYOUT, wechat_key)
    with database.connect() as conn:
        rows = conn.execute("SELECT count(*) FROM demo").fetchone()
        assert rows[0] == 300
        sample = conn.execute("SELECT body FROM demo WHERE id=1").fetchone()[0]
        assert sample.endswith("-0")


def test_only_touched_pages_are_decrypted(tmp_path, wechat_key):
    database, _salt, plain = _make_db(tmp_path, WECHAT_LAYOUT, wechat_key)
    with database.connect() as conn:
        conn.execute("SELECT id FROM demo ORDER BY id LIMIT 1").fetchall()
    stats = database.last_vfs.stats
    total_pages = len(plain.read_bytes()) // WECHAT_LAYOUT.page_size
    assert total_pages > 5
    assert 0 < stats.pages_decrypted <= 4


def test_page_cache_avoids_repeat_decryption(tmp_path, wechat_key):
    database, _salt, _plain = _make_db(tmp_path, WECHAT_LAYOUT, wechat_key)
    with database.connect() as conn:
        first = conn.execute("SELECT count(*) FROM demo").fetchone()[0]
        decrypted_after_first = database.last_vfs.stats.pages_decrypted
        second = conn.execute("SELECT count(*) FROM demo").fetchone()[0]
        decrypted_after_second = database.last_vfs.stats.pages_decrypted
    assert first == second == 300
    assert decrypted_after_second == decrypted_after_first
    assert database.last_vfs.stats.cache_hits > 0


def test_connection_is_read_only(tmp_path, wechat_key):
    database, _salt, _plain = _make_db(tmp_path, WECHAT_LAYOUT, wechat_key)
    with database.connect() as conn:
        with pytest.raises(apsw.Error):
            conn.execute("INSERT INTO demo(body) VALUES ('nope')")


def test_wrong_key_rejected(tmp_path, wechat_key):
    plain = _build_plain(tmp_path)
    target = tmp_path / "db.db"
    encrypt_database(plain, target, WECHAT_LAYOUT, wechat_key)
    with pytest.raises(WrongKeyError):
        DecryptedDatabase(target, PageCipher(WECHAT_LAYOUT, bytes(32)))


def test_corrupted_page_surfaces_as_auth_error(tmp_path, wechat_key):
    database, _salt, _plain = _make_db(tmp_path, WECHAT_LAYOUT, wechat_key)
    raw = bytearray(database.path.read_bytes())
    second_page = WECHAT_LAYOUT.header_size + WECHAT_LAYOUT.page_size
    raw[second_page + 32] ^= 0xFF
    database.path.write_bytes(bytes(raw))

    with pytest.raises(PageAuthError):
        with database.connect() as conn:
            conn.execute("SELECT count(*) FROM demo").fetchone()


def test_qqnt_header_is_skipped(tmp_path, qqnt_key):
    database, _salt, _plain = _make_db(tmp_path, QQNT_LAYOUT, qqnt_key, name="nt.db")
    with database.connect() as conn:
        assert conn.execute("SELECT count(*) FROM demo").fetchone()[0] == 300
    # 私有头必须原样保留，且页数据在 1024 字节之后
    assert database.path.read_bytes()[:1024] == b"\x00" * 1024


def test_wal_overlay_makes_fresh_rows_visible(tmp_path, wechat_key):
    plain_v1 = build_sqlite(
        tmp_path / "v1.db",
        ["CREATE TABLE demo(id INTEGER PRIMARY KEY, body TEXT)"]
        + [f"INSERT INTO demo(body) VALUES ('{('a' * 150)}-{i}')" for i in range(200)],
    )
    plain_v2 = build_sqlite(
        tmp_path / "v2.db",
        ["CREATE TABLE demo(id INTEGER PRIMARY KEY, body TEXT)"]
        + [f"INSERT INTO demo(body) VALUES ('{('a' * 150)}-{i}')" for i in range(260)],
    )
    target = tmp_path / "db.db"
    salt = encrypt_database(plain_v1, target, WECHAT_LAYOUT, wechat_key)

    pages_v1 = read_database_pages(plain_v1, WECHAT_LAYOUT)
    pages_v2 = read_database_pages(plain_v2, WECHAT_LAYOUT)
    assert len(pages_v2) >= len(pages_v1)
    frames = [
        (index + 1, 0, page)
        for index, page in enumerate(pages_v2)
        if index >= len(pages_v1) or pages_v1[index] != page
    ]
    frames[-1] = (frames[-1][0], len(pages_v2), frames[-1][2])
    write_wal(
        str(target) + "-wal",
        frames,
        WECHAT_LAYOUT,
        db_salt=salt,
        secret=wechat_key,
    )

    cipher = PageCipher(WECHAT_LAYOUT, wechat_key)
    fresh = DecryptedDatabase(target, cipher)
    with fresh.connect() as conn:
        assert conn.execute("SELECT count(*) FROM demo").fetchone()[0] == 260

    stale = DecryptedDatabase(target, cipher, enable_wal=False)
    with stale.connect() as conn:
        assert conn.execute("SELECT count(*) FROM demo").fetchone()[0] == 200


def test_status_reports_pending_wal(tmp_path, wechat_key):
    database, _salt, _plain = _make_db(tmp_path, WECHAT_LAYOUT, wechat_key)
    status = database.status()
    assert status.page_count > 0
    assert status.wal_applied == 0
    assert status.has_pending_wal is False
