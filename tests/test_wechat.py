# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import sys

import pytest

from im_forensics.config import Config
from im_forensics.db.layout import WECHAT_LAYOUT
from im_forensics.wechat.chat.service import ChatExportService
from im_forensics.wechat.common.config import WeChatConfig
from im_forensics.wechat.common.db_locator import locate_wechat_db_dir
from im_forensics.wechat.db import WeChatStore

from helpers import build_sqlite, encrypt_database

ALICE = "wxid_alice"
ME = "wxid_me"
BASE_TIME = 1_700_000_000


def _md5(name: str) -> str:
    return hashlib.md5(name.encode("utf-8")).hexdigest()


@pytest.fixture
def wechat_live(tmp_path, wechat_key, config_file):
    account = tmp_path / "xwechat_files" / "wxid_demo_0001"
    db_dir = account / "db_storage"
    (db_dir / "contact").mkdir(parents=True)
    (db_dir / "message").mkdir(parents=True)

    contact_plain = build_sqlite(
        tmp_path / "contact_plain.db",
        [
            "CREATE TABLE contact(username TEXT, remark TEXT, nick_name TEXT, alias TEXT, local_type INTEGER)",
            f"INSERT INTO contact VALUES ('{ALICE}','Alice','alice_nick','alice',1)",
            "INSERT INTO contact VALUES ('wxid_bob','','Bob','',1)",
        ],
    )
    encrypt_database(contact_plain, db_dir / "contact" / "contact.db", WECHAT_LAYOUT, wechat_key)

    table = f"Msg_{_md5(ALICE)}"
    statements = [
        "CREATE TABLE Name2Id(user_name TEXT)",
        f"INSERT INTO Name2Id(rowid, user_name) VALUES (1, '{ALICE}')",
        f"INSERT INTO Name2Id(rowid, user_name) VALUES (2, '{ME}')",
        (
            f"CREATE TABLE {table}(local_id INTEGER PRIMARY KEY, server_id INTEGER, "
            "local_type INTEGER, real_sender_id INTEGER, create_time INTEGER, message_content TEXT)"
        ),
    ]
    statements += [
        f"INSERT INTO {table} VALUES ({index}, {index}, 1, {2 if index % 2 else 1}, "
        f"{BASE_TIME + index * 60}, 'hello-{index}')"
        for index in range(1, 7)
    ]
    msg_plain = build_sqlite(tmp_path / "msg_plain.db", statements)
    encrypt_database(msg_plain, db_dir / "message" / "message_1.db", WECHAT_LAYOUT, wechat_key)

    config = Config(config_file)
    config.update_section("wechat", {"db_dir": str(db_dir), "key": wechat_key.hex()})
    config.save()
    return db_dir, table


def test_locate_db_storage_accepts_every_level(wechat_live):
    db_dir, _table = wechat_live
    assert locate_wechat_db_dir(db_dir) == db_dir
    assert locate_wechat_db_dir(db_dir.parent) == db_dir
    assert locate_wechat_db_dir(db_dir.parent.parent) == db_dir


def test_store_connects_via_config(wechat_live):
    db_dir, _table = wechat_live
    store = WeChatStore.from_config()
    assert store.db_dir == db_dir
    with store.connect("contact/contact.db") as conn:
        assert conn.execute("SELECT count(*) FROM contact").fetchone()[0] == 2


def test_contact_resolver_and_fetch(wechat_live):
    service = ChatExportService()
    profile, messages = service.fetch_messages("Alice")
    assert profile.username == ALICE
    assert profile.display_name == "Alice"
    assert len(messages) == 6
    assert [m["content"] for m in messages] == [f"hello-{i}" for i in range(1, 7)]
    assert {m["sender_name"] for m in messages} == {"Alice", ME}


def test_date_filter_and_reverse(wechat_live):
    service = ChatExportService()
    target = "Alice"
    _, all_messages = service.fetch_messages(target)
    first_ts = all_messages[0]["timestamp"]
    _, filtered = service.fetch_messages(target, since=None, until=None, reverse=True, limit=2)
    assert len(filtered) == 2
    assert filtered[0]["timestamp"] >= filtered[1]["timestamp"]
    assert first_ts == all_messages[0]["timestamp"]


def test_search_and_rank(wechat_live):
    service = ChatExportService()
    hits = service.search_messages("hello-3", contact="Alice")
    assert len(hits) == 1
    assert hits[0]["match_message"]["content"] == "hello-3"

    ranking = service.rank_top_contacts(limit=5)
    assert ranking[0]["username"] == ALICE
    assert ranking[0]["total_messages"] == 6


def test_missing_key_is_reported(config_file, tmp_path, monkeypatch):
    monkeypatch.delenv("WECHAT_DB_KEY", raising=False)
    monkeypatch.delenv("WECHAT_DB_DIR", raising=False)
    config = WeChatConfig()
    with pytest.raises(RuntimeError, match="密钥"):
        config.key_bytes()


def test_invalid_key_length_rejected(config_file):
    Config(config_file).update_section("wechat", {"key": "00" * 16})
    Config(config_file).save()
    with pytest.raises(RuntimeError, match="32 字节"):
        WeChatConfig().key_bytes()


def test_cli_doctor_smoke(wechat_live, monkeypatch, capsys):
    from im_forensics.wechat.cli import main

    monkeypatch.setattr(sys, "argv", ["wechat-cli", "doctor"])
    main()
    output = capsys.readouterr().out
    assert "微信在线库体检" in output
    assert "contact/contact.db" in output
    assert "不会写出任何副本文件" in output
