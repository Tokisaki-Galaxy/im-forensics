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
from typing import Any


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
        sql = f"""
            SELECT * FROM ({self._messages_sql("session_id = ? AND text IS NOT NULL")})
            ORDER BY seq DESC LIMIT ?
        """
        with self.store.connect() as conn:
            rows = conn.execute(sql, (session.id, limit)).fetchall()
        return [self._message(row) for row in reversed(rows)]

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
        # 数据库先按 JSON 正文筛候选，避免把数 GB 的消息元数据载入 Python。
        candidate_sql = f"""
            SELECT m.session_id, m.id
            FROM session_v2 s
            JOIN session_message m ON m.session_id = s.id
            LEFT JOIN session_part p
              ON p.session_id = m.session_id AND p.message_id = m.id AND p.type = 'text'
            WHERE s.parent_id IS NULL AND m.type IN ('user', 'assistant')
              AND ((m.type = 'user' AND instr(lower(json_extract(m.data, '$.text')), lower(?)) > 0)
                   OR (m.type = 'assistant' AND instr(lower(json_extract(p.data, '$.text')), lower(?)) > 0))
              {f'AND s.id = ?' if selected_session else ''}
              {f'AND m.type = ?' if role else ''}
            GROUP BY m.session_id, m.id
            ORDER BY s.time_updated DESC, m.seq DESC LIMIT ?
        """
        candidate_params: list[Any] = [query, query]
        if selected_session:
            candidate_params.append(selected_session.id)
        if role:
            candidate_params.append(role)
        candidate_params.append(max_results)
        with self.store.connect() as conn:
            candidate_rows = conn.execute(candidate_sql, candidate_params).fetchall()
            if not candidate_rows and role == "user":
                return []
            candidates = []
            if candidate_rows:
                placeholders = ",".join("(?, ?)" for _ in candidate_rows)
                sql = f"""
                    SELECT * FROM ({self._messages_sql(join_sessions=True)})
                    WHERE (session_id, message_id) IN (VALUES {placeholders})
                    ORDER BY session_updated DESC, seq DESC
                """
                candidates = conn.execute(sql, [value for row in candidate_rows for value in row]).fetchall()
            # 候选 SQL 先取分片命中；这里补回同一消息的其他分片，支持跨分片关键词。
            if len(candidates) < max_results:
                extra_sql = f"""
                    SELECT session_id, message_id FROM (
                        SELECT m.session_id, m.id AS message_id, m.seq, s.time_updated,
                               group_concat(json_extract(p.data, '$.text'), '') AS text
                        FROM session_v2 s
                        JOIN session_message m ON m.session_id = s.id
                        LEFT JOIN session_part p
                          ON p.session_id = m.session_id AND p.message_id = m.id AND p.type = 'text'
                        WHERE s.parent_id IS NULL AND m.type = 'assistant'
                          {f'AND s.id = ?' if selected_session else ''}
                          {f'AND m.type = ?' if role else ''}
                        GROUP BY m.session_id, m.id
                    ) WHERE instr(lower(text), lower(?)) > 0
                    ORDER BY time_updated DESC, seq DESC LIMIT ?
                """
                extra_params: list[Any] = []
                if selected_session:
                    extra_params.append(selected_session.id)
                if role:
                    extra_params.append(role)
                extra_params.extend((query, max_results))
                extra_rows = conn.execute(extra_sql, extra_params).fetchall()
                known = {(row[0], row[1]) for row in candidates}
                missing = [row for row in extra_rows if tuple(row) not in known]
                if missing:
                    extra_placeholders = ",".join("(?, ?)" for _ in missing)
                    extra_fetch = f"""
                        SELECT * FROM ({self._messages_sql(join_sessions=True)})
                        WHERE (session_id, message_id) IN (VALUES {extra_placeholders})
                    """
                    candidates.extend(conn.execute(extra_fetch, [v for row in missing for v in row]).fetchall())
                    candidates.sort(key=lambda row: (row[11], row[2]), reverse=True)
            results = []
            for row in candidates:
                message = self._message(row)
                # SQLite 只负责缩小候选，最终匹配保留 Unicode casefold 语义。
                if query.casefold() not in message.text.casefold():
                    continue
                session = self._session_from_message(row)
                context = []
                if context_window:
                    context_sql = f"""
                        SELECT * FROM ({self._messages_sql("session_id = ? AND seq BETWEEN ? AND ?")})
                        ORDER BY seq
                    """
                    context = [self._message(item) for item in conn.execute(
                        context_sql,
                        (message.session_id, message.seq - context_window, message.seq + context_window),
                    )]
                results.append({
                    "session": session.to_dict(),
                    "match": message.to_dict(),
                    "context": [item.to_dict() for item in context] or [message.to_dict()],
                })
        return results

    @staticmethod
    def _messages_sql(where: str = "", join_sessions: bool = False) -> str:
        """按消息聚合 text part，避免分片被误算成多条消息。"""
        session_columns = "s.title, s.directory, s.parent_id, s.time_created AS session_created, s.time_updated AS session_updated" if join_sessions else "NULL, NULL, NULL, NULL AS session_created, NULL AS session_updated"
        return f"""
            SELECT * FROM (
                SELECT m.session_id, m.id AS message_id, m.seq, m.type AS role,
                       m.time_created, m.data AS message_data,
                       COALESCE(json_group_array(p.data), '[]') AS part_data,
                       {session_columns},
                       CASE WHEN m.type = 'user' THEN json_extract(m.data, '$.text')
                            ELSE json_extract(p.data, '$.text') END AS text
                FROM session_message m
                {'JOIN session_v2 s ON s.id = m.session_id AND s.parent_id IS NULL' if join_sessions else ''}
                LEFT JOIN session_part p
                  ON p.session_id = m.session_id AND p.message_id = m.id AND p.type = 'text'
                WHERE m.type IN ('user', 'assistant')
                GROUP BY m.session_id, m.id
            ) WHERE {where or '1 = 1'}
        """

    @staticmethod
    def _message(row: tuple) -> ConversationMessage:
        session_id, message_id, seq, role, created, message_data, parts_json = row[:7]
        if role == "user":
            text = message_text(role, message_data)
        else:
            try:
                parts = json.loads(parts_json)
            except json.JSONDecodeError:
                parts = []
            text = "".join(part_text("text", part) for part in parts if isinstance(part, str))
        return ConversationMessage(
            session_id=session_id, message_id=message_id, seq=seq, role=role,
            time_created=created, time=format_time(created), text=text,
        )

    @staticmethod
    def _session_from_message(row: tuple) -> SessionSummary:
        return SessionSummary(
            id=row[0], title=row[7] or "(无标题)", directory=row[8], parent_id=row[9],
            time_created=row[10], time_updated=row[11],
            created=format_time(row[10]), updated=format_time(row[11]),
        )


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
