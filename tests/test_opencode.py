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


def test_rejects_legacy_schema(tmp_path):
    path = tmp_path / "legacy.db"
    sqlite3.connect(path).close()
    with pytest.raises(ValueError, match="V2"):
        OpenCodeStore(path).connect()
