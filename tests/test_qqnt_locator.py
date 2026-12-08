# -*- coding: utf-8 -*-
from __future__ import annotations

import pytest

from im_forensics.config import Config
from im_forensics.db import PageCipher
from im_forensics.db.layout import QQNT_LAYOUT

from helpers import build_sqlite, encrypt_database


def test_qqnt_verify_matches_page_cipher(tmp_path, qqnt_key):
    plain = build_sqlite(
        tmp_path / "plain.db", ["CREATE TABLE demo(id INTEGER PRIMARY KEY, body TEXT)"]
    )
    target = tmp_path / "nt.db"
    encrypt_database(plain, target, QQNT_LAYOUT, qqnt_key)

    with open(target, "rb") as handle:
        handle.seek(QQNT_LAYOUT.header_size)
        page1 = handle.read(QQNT_LAYOUT.page_size)

    from im_forensics.qqnt.crypto.key_extractor import verify_key_hmac

    assert verify_key_hmac(page1, qqnt_key) is True
    assert verify_key_hmac(page1, bytes(reversed(qqnt_key))) is False
    assert PageCipher(QQNT_LAYOUT, qqnt_key).verify_page1(page1) is True


def test_key_extractor_uses_shared_layout():
    from im_forensics.qqnt.crypto import key_extractor

    assert key_extractor.EXT_HEADER == QQNT_LAYOUT.header_size
    assert key_extractor.PAGE_SIZE == QQNT_LAYOUT.page_size
    assert key_extractor.SALT_SIZE == QQNT_LAYOUT.salt_size
    assert key_extractor.RESERVE == QQNT_LAYOUT.reserve_size


def test_discovery_does_not_write_config(tmp_path, monkeypatch, config_file):
    root = tmp_path / "Tencent Files"
    nt_db = root / "10001" / "nt_qq" / "nt_db"
    nt_db.mkdir(parents=True)
    (nt_db / "nt_msg.db").write_bytes(b"x")
    config = Config(config_file)
    config.update_section("qqnt", {"db_dir": str(nt_db)})
    config.save()
    before = config_file.read_bytes()

    from im_forensics.qqnt.common import db_locator

    monkeypatch.setattr(db_locator, "DEFAULT_ROOTS", (root,))
    uin, db_dir, _msg, _profile = db_locator.QQNTLocator().get_default_account()
    assert uin == 10001
    assert db_dir == nt_db
    assert config_file.read_bytes() == before


def test_set_account_persists_selection(tmp_path, monkeypatch, config_file):
    root = tmp_path / "Tencent Files"
    for uin in (10001, 20002):
        nt_db = root / str(uin) / "nt_qq" / "nt_db"
        nt_db.mkdir(parents=True)
        (nt_db / "nt_msg.db").write_bytes(b"x")

    from im_forensics.qqnt.common import db_locator
    from im_forensics.qqnt.common.config import QQConfigManager

    monkeypatch.setattr(db_locator, "DEFAULT_ROOTS", (root,))
    uin, db_dir = db_locator.QQNTLocator(QQConfigManager()).set_account(20002)
    assert uin == 20002
    assert db_dir == root / "20002" / "nt_qq" / "nt_db"
    assert QQConfigManager().get_uin() == 20002
    assert QQConfigManager().get_db_dir() == str(db_dir)


def test_missing_db_does_not_crash_status():
    from im_forensics.db import DecryptedDatabase

    with pytest.raises(FileNotFoundError):
        DecryptedDatabase(
            "../../definitely/missing.db", PageCipher(QQNT_LAYOUT, bytes(32))
        )
