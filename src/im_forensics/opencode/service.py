# -*- coding: utf-8 -*-
"""OpenCode V2 本地会话的只读检索。

V2 的正文分布在 ``session_message.data`` 与 ``session_part.data``，旧版
``session/message/part`` 不参与查询。只提取用户文本和助手可见回复，不展开
推理、工具输出、账号或凭据表。
"""

from __future__ import annotations

import datetime
import json
import os
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator


def default_db_path() -> Path:
    override = os.environ.get("OPENCODE_DB")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / ".local" / "share" / "opencode" / "opencode.db"


def format_time(milliseconds: int) -> str:
    return datetime.datetime.fromtimestamp(milliseconds / 1000).strftime("%Y-%m-%d %H:%M:%S")


def message_text(message_type: str, data: str) -> str:
    """用户正文在消息 JSON 的 text 字段。"""
    if message_type != "user":
        return ""
    try:
        value = json.loads(data).get("text", "")
    except (json.JSONDecodeError, AttributeError):
        return ""
    return value if isinstance(value, str) else ""


def part_text(part_type: str, data: str) -> str:
    """助手正文在 text 分片，推理与工具分片有意忽略。"""
    if part_type != "text":
        return ""
    try:
        value = json.loads(data).get("text", "")
    except (json.JSONDecodeError, AttributeError):
        return ""
    return value if isinstance(value, str) else ""


@dataclass
class SessionSummary:
    id: str
    title: str
    directory: str
    parent_id: str | None
    time_created: int
    time_updated: int
    created: str
    updated: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ConversationMessage:
    session_id: str
    message_id: str
    seq: int
    role: str
    time_created: int
    time: str
    text: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class OpenCodeStore:
    """打开 V2 在线库，SQLite 负责一致地读取 WAL。"""

    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path).expanduser().resolve() if db_path else default_db_path()
        if not self.db_path.is_file():
            raise FileNotFoundError(f"OpenCode 数据库不存在: {self.db_path}")

    def connect(self) -> sqlite3.Connection:
        uri = self.db_path.as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )}
            required = {"session_v2", "session_message", "session_part"}
            if not required.issubset(tables):
                missing = "、".join(sorted(required - tables))
                raise ValueError(f"不是 OpenCode V2 数据库，缺少表: {missing}")
            conn.execute("PRAGMA query_only = ON")
            return conn
        except Exception:
            conn.close()
            raise


class OpenCodeService:
    def __init__(self, store: OpenCodeStore):
        self.store = store

    @staticmethod
    def _session(row: tuple) -> SessionSummary:
        session_id, title, directory, parent_id, created, updated = row
        return SessionSummary(
            id=session_id,
            title=title or "(无标题)",
            directory=directory,
            parent_id=parent_id,
            time_created=created,
            time_updated=updated,
            created=format_time(created),
            updated=format_time(updated),
        )

    def list_sessions(
        self, query: str | None = None, directory: str | None = None, limit: int = 20
    ) -> list[SessionSummary]:
        clauses = ["parent_id IS NULL"]
        params: list[Any] = []
        if query:
            clauses.append("(title LIKE ? ESCAPE '\\' OR id LIKE ? ESCAPE '\\')")
            pattern = f"%{_like_escape(query)}%"
            params.extend((pattern, pattern))
        if directory:
            clauses.append("directory = ?")
            params.append(str(Path(directory).expanduser().resolve()).replace("\\", "/"))
        params.append(limit)
        sql = f"""
            SELECT id, title, directory, parent_id, time_created, time_updated
            FROM session_v2
            WHERE {' AND '.join(clauses)}
            ORDER BY time_updated DESC LIMIT ?
        """
        with self.store.connect() as conn:
            return [self._session(row) for row in conn.execute(sql, params)]

    def resolve_session(self, reference: str) -> SessionSummary:
        with self.store.connect() as conn:
            rows = conn.execute(
                """SELECT id, title, directory, parent_id, time_created, time_updated
                   FROM session_v2 WHERE id = ?""",
                (reference,),
            ).fetchall()
            if not rows:
                rows = conn.execute(
                    """SELECT id, title, directory, parent_id, time_created, time_updated
                       FROM session_v2 WHERE id LIKE ? ESCAPE '\\' OR title = ?
                       ORDER BY time_updated DESC LIMIT 2""",
                    (f"{_like_escape(reference)}%", reference),
                ).fetchall()
        if not rows:
            raise ValueError(f"未找到会话: {reference}")
        if len(rows) > 1:
            raise ValueError(f"会话标识不唯一: {reference}，请使用更长的会话 ID")
        return self._session(rows[0])

    def get_recent(self, session_id: str, limit: int = 30) -> list[ConversationMessage]:
        session = self.resolve_session(session_id)
        with self.store.connect() as conn:
            messages = list(self._session_messages(conn, session.id))
        return messages[-limit:]

    def search(
        self,
        query: str,
        session_id: str | None = None,
        role: str | None = None,
        context_window: int = 0,
        max_results: int = 20,
    ) -> list[dict[str, Any]]:
        if not query:
            raise ValueError("检索关键词不能为空")
        selected_session = self.resolve_session(session_id) if session_id else None
        params: list[Any] = []
        session_clause = ""
        if selected_session:
            session_clause = "AND s.id = ?"
            params.append(selected_session.id)
        sql = f"""
            SELECT s.id, s.title, s.directory, s.parent_id, s.time_created, s.time_updated,
                   m.id, m.seq, m.type, m.time_created, m.data, p.data
            FROM session_v2 s
            JOIN session_message m ON m.session_id = s.id
            LEFT JOIN session_part p
              ON p.session_id = m.session_id AND p.message_id = m.id AND p.type = 'text'
            WHERE s.parent_id IS NULL AND m.type IN ('user', 'assistant') {session_clause}
            ORDER BY s.id, m.seq, p.ordinal
        """
        results: list[dict[str, Any]] = []
        query_folded = query.casefold()
        with self.store.connect() as conn:
            current_id = None
            session: SessionSummary | None = None
            messages: list[ConversationMessage] = []
            for row in conn.execute(sql, params):
                if row[0] != current_id:
                    if current_id is not None:
                        self._collect_matches(
                            results, session, messages, query_folded, role, context_window, max_results
                        )
                        if len(results) >= max_results:
                            break
                    current_id = row[0]
                    session = self._session(row[:6])
                    messages = []
                text = message_text(row[8], row[10]) or part_text("text" if row[11] else "", row[11] or "")
                if not text:
                    continue
                messages.append(ConversationMessage(
                    session_id=row[0], message_id=row[6], seq=row[7], role=row[8],
                    time_created=row[9], time=format_time(row[9]), text=text,
                ))
            else:
                if current_id is not None:
                    self._collect_matches(
                        results, session, messages, query_folded, role, context_window, max_results
                    )
        return results

    @staticmethod
    def _session_messages(conn: sqlite3.Connection, session_id: str) -> Iterator[ConversationMessage]:
        rows = conn.execute(
            """SELECT m.id, m.seq, m.type, m.time_created, m.data, p.data
               FROM session_message m
               LEFT JOIN session_part p
                 ON p.session_id = m.session_id AND p.message_id = m.id AND p.type = 'text'
               WHERE m.session_id = ? AND m.type IN ('user', 'assistant')
               ORDER BY m.seq, p.ordinal""",
            (session_id,),
        )
        for message_id, seq, role, created, message_data, part_data in rows:
            text = message_text(role, message_data) or part_text("text" if part_data else "", part_data or "")
            if text:
                yield ConversationMessage(
                    session_id=session_id, message_id=message_id, seq=seq, role=role,
                    time_created=created, time=format_time(created), text=text,
                )

    @staticmethod
    def _collect_matches(
        results: list[dict[str, Any]],
        session: SessionSummary,
        messages: list[ConversationMessage],
        query_folded: str,
        role: str | None,
        context_window: int,
        max_results: int,
    ) -> None:
        for index, message in enumerate(messages):
            if len(results) >= max_results:
                return
            if role and message.role != role:
                continue
            if query_folded not in message.text.casefold():
                continue
            start = max(0, index - context_window)
            end = min(len(messages), index + context_window + 1)
            results.append({
                "session": session.to_dict(),
                "match": message.to_dict(),
                "context": [item.to_dict() for item in messages[start:end]],
            })


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
