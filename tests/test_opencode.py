# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import sqlite3

import pytest

from im_forensics.opencode.service import OpenCodeService, OpenCodeStore


def add_message(conn, session_id, message_id, seq, role, created, text):
    message_data = {"text": text} if role == "user" else {}
    conn.execute(
        "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
        (message_id, session_id, role, seq, created, created, json.dumps(message_data)),
    )
    if role == "assistant":
        conn.execute(
            "INSERT INTO session_part VALUES (?, ?, 0, 'text', NULL, ?, ?, ?)",
            (message_id, session_id, created, created, json.dumps({"text": text})),
        )


@pytest.fixture
def service(tmp_path):
    path = tmp_path / "opencode.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE session_v2 (
            id TEXT PRIMARY KEY, title TEXT, directory TEXT, parent_id TEXT,
            time_created INTEGER, time_updated INTEGER
        );
        CREATE TABLE session_message (
            id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER,
            time_created INTEGER, time_updated INTEGER, data TEXT
        );
        CREATE TABLE session_part (
            message_id TEXT, session_id TEXT, ordinal INTEGER, type TEXT,
            call_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT,
            PRIMARY KEY (message_id, ordinal)
        );
        """
    )
    conn.execute(
        "INSERT INTO session_v2 VALUES ('ses_alpha', '项目检索', 'Z:/work', NULL, 1000, 5000)"
    )
    conn.execute(
        "INSERT INTO session_v2 VALUES ('ses_child', '子会话', 'Z:/work', 'ses_alpha', 1000, 5000)"
    )
    add_message(conn, "ses_alpha", "msg_1", 1, "user", 1000, "如何按关键词检索旧会话？")
    add_message(conn, "ses_alpha", "msg_2", 2, "assistant", 2000, "可以按关键词检索。")
    add_message(conn, "ses_alpha", "msg_3", 3, "assistant", 3000, "只展示可见正文。")
    add_message(conn, "ses_alpha", "msg_4", 4, "user", 4000, "谢谢")
    conn.execute(
        "INSERT INTO session_part VALUES ('msg_2', 'ses_alpha', 1, 'reasoning', NULL, 2000, 2000, ?)",
        (json.dumps({"text": "隐藏推理关键词"}),),
    )
    conn.commit()
    conn.close()
    return OpenCodeService(OpenCodeStore(path))


def test_sessions_exclude_subagents(service):
    sessions = service.list_sessions()
    assert [item.id for item in sessions] == ["ses_alpha"]
    assert service.resolve_session("ses_al").title == "项目检索"


def test_recent_reads_user_and_visible_assistant_text(service):
    messages = service.get_recent("ses_alpha", 3)
    assert [item.text for item in messages] == ["可以按关键词检索。", "只展示可见正文。", "谢谢"]
    assert [item.role for item in messages] == ["assistant", "assistant", "user"]


def test_search_filters_role_and_adds_context(service):
    results = service.search("关键词", role="user", context_window=1)
    assert len(results) == 1
    assert results[0]["match"]["message_id"] == "msg_1"
    assert [item["message_id"] for item in results[0]["context"]] == ["msg_1", "msg_2"]
    assert service.search("隐藏推理") == []


def test_multiple_text_parts_form_one_message(service):
    conn = sqlite3.connect(service.store.db_path)
    conn.execute("DELETE FROM session_part WHERE message_id = 'msg_2' AND type = 'text'")
    conn.execute(
        "INSERT INTO session_part VALUES ('msg_2', 'ses_alpha', 2, 'text', NULL, 2000, 2000, ?)",
        (json.dumps({"text": "跨分片命中。"}),),
    )
    conn.execute(
        "INSERT INTO session_part VALUES ('msg_2', 'ses_alpha', 0, 'text', NULL, 2000, 2000, ?)",
        (json.dumps({"text": "可以按关键词检索。"}),),
    )
    conn.commit()
    conn.close()
    messages = service.get_recent("ses_alpha", 3)
    assert len(messages) == 3
    assert messages[0].text == "可以按关键词检索。跨分片命中。"
    results = service.search("检索。跨分片", context_window=1)
    assert len(results) == 1
    assert results[0]["match"]["message_id"] == "msg_2"
    assert [item["message_id"] for item in results[0]["context"]] == ["msg_1", "msg_2", "msg_3"]


def test_search_limit_and_recency(service):
    conn = sqlite3.connect(service.store.db_path)
    conn.execute("INSERT INTO session_v2 VALUES ('ses_beta', '新会话', 'Z:/new', NULL, 1000, 6000)")
    add_message(conn, "ses_beta", "msg_new", 1, "user", 6000, "新的关键词")
    conn.commit()
    conn.close()
    results = service.search("关键词", max_results=1)
    assert len(results) == 1
    assert results[0]["match"]["message_id"] == "msg_new"


def test_newer_cross_part_match_wins_limit(service):
    conn = sqlite3.connect(service.store.db_path)
    conn.execute("INSERT INTO session_v2 VALUES ('ses_beta', '新会话', 'Z:/new', NULL, 1000, 6000)")
    add_message(conn, "ses_beta", "msg_new", 1, "assistant", 6000, "前半段关键词")
    conn.execute(
        "INSERT INTO session_part VALUES ('msg_new', 'ses_beta', 1, 'text', NULL, 6000, 6000, ?)",
        (json.dumps({"text": "后半段"}),),
    )
    conn.commit()
    conn.close()
    results = service.search("关键词", max_results=1)
    assert results[0]["match"]["message_id"] == "msg_new"
    results = service.search("前半段关键词后半段", max_results=1)
    assert results[0]["match"]["message_id"] == "msg_new"


def test_context_counts_visible_messages_not_seq(service):
    conn = sqlite3.connect(service.store.db_path)
    conn.execute(
        "INSERT INTO session_message VALUES ('hidden', 'ses_alpha', 'assistant', 3, 2500, 2500, '{}')"
    )
    conn.execute("UPDATE session_message SET seq = 10 WHERE id = 'msg_4'")
    conn.commit()
    conn.close()
    results = service.search("可见正文", context_window=1)
    assert [item["message_id"] for item in results[0]["context"]] == ["msg_2", "msg_3", "msg_4"]


def test_ambiguous_prefix_and_bad_json(service):
    conn = sqlite3.connect(service.store.db_path)
    conn.execute("INSERT INTO session_v2 VALUES ('ses_alpine', '另一个', 'Z:/work', NULL, 1000, 6000)")
    conn.execute("UPDATE session_message SET data = 'null' WHERE id = 'msg_4'")
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match="不唯一"):
        service.resolve_session("ses_al")
    assert service.resolve_session("ses_alpha").id == "ses_alpha"
    assert service.get_recent("ses_alpha", 1)[0].message_id == "msg_3"


def test_wal_visible_and_connection_read_only(tmp_path):
    path = tmp_path / "wal.db"
    writer = sqlite3.connect(path)
    writer.execute("PRAGMA journal_mode = WAL")
    writer.executescript(
        """
        CREATE TABLE session_v2 (id TEXT PRIMARY KEY, title TEXT, directory TEXT, parent_id TEXT, time_created INTEGER, time_updated INTEGER);
        CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER, time_created INTEGER, time_updated INTEGER, data TEXT);
        CREATE TABLE session_part (message_id TEXT, session_id TEXT, ordinal INTEGER, type TEXT, call_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT, PRIMARY KEY (message_id, ordinal));
        """
    )
    writer.execute("INSERT INTO session_v2 VALUES ('ses_wal', 'WAL', 'Z:/work', NULL, 1000, 1000)")
    add_message(writer, "ses_wal", "msg_wal", 1, "user", 1000, "WAL 正文")
    writer.commit()
    assert (tmp_path / "wal.db-wal").stat().st_size > 0
    service = OpenCodeService(OpenCodeStore(path))
    assert service.get_recent("ses_wal")[0].text == "WAL 正文"
    conn = service.store.connect()
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("INSERT INTO session_v2 VALUES ('no', NULL, NULL, NULL, 0, 0)")
    conn.close()
    writer.close()


def test_rejects_legacy_schema(tmp_path):
    path = tmp_path / "legacy.db"
    sqlite3.connect(path).close()
    with pytest.raises(ValueError, match="V2"):
        OpenCodeStore(path).connect()


def test_cli_reports_corrupt_database(tmp_path, capsys):
    from im_forensics.opencode.cli import main

    path = tmp_path / "bad.db"
    path.write_bytes(b"not sqlite")
    import sys
    old_argv = sys.argv
    sys.argv = ["opencode-cli", "--db", str(path), "sessions"]
    try:
        with pytest.raises(SystemExit) as exc:
            main()
    finally:
        sys.argv = old_argv
    assert exc.value.code == 1
    assert "[错误]" in capsys.readouterr().err
