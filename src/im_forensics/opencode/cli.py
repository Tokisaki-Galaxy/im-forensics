# -*- coding: utf-8 -*-
"""OpenCode V2 会话列表、最近消息与关键词检索。"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys

from .service import OpenCodeService, OpenCodeStore


def make_service(args: argparse.Namespace) -> OpenCodeService:
    return OpenCodeService(OpenCodeStore(args.db))


def print_json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def handle_sessions(args: argparse.Namespace) -> None:
    sessions = make_service(args).list_sessions(args.query, args.directory, args.limit)
    if args.json:
        print_json([item.to_dict() for item in sessions])
        return
    for item in sessions:
        print(f"{item.id}  {item.updated}  {item.title}")
        print(f"  {item.directory}")


def handle_recent(args: argparse.Namespace) -> None:
    service = make_service(args)
    session = service.resolve_session(args.session)
    messages = service.get_recent(session.id, args.limit)
    if args.json:
        print_json({"session": session.to_dict(), "messages": [item.to_dict() for item in messages]})
        return
    print(f"{session.id}  {session.title}")
    for item in messages:
        print(f"\n[{item.time}] {item.role}\n{item.text}")


def handle_search(args: argparse.Namespace) -> None:
    results = make_service(args).search(
        args.query, args.session, args.role, args.context, args.limit
    )
    if args.json:
        print_json(results)
        return
    print(f"命中 {len(results)} 条")
    for index, result in enumerate(results, 1):
        session = result["session"]
        match = result["match"]
        print(f"\n#{index} {session['title']}  {session['id']}")
        for item in result["context"]:
            prefix = ">>" if item["message_id"] == match["message_id"] else "  "
            print(f"{prefix} [{item['time']}] {item['role']}\n{item['text']}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="opencode-cli", description="OpenCode V2 本地会话只读检索"
    )
    parser.add_argument("--db", help="opencode.db 路径，默认读取 OPENCODE_DB 或用户数据目录")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    sessions = subparsers.add_parser("sessions", help="列出最近会话")
    sessions.add_argument("-q", "--query", help="按标题或会话 ID 过滤")
    sessions.add_argument("-d", "--directory", help="按工作目录精确过滤")
    sessions.add_argument("-n", "--limit", type=int, default=20)
    sessions.add_argument("--json", action="store_true")
    sessions.set_defaults(handler=handle_sessions)

    recent = subparsers.add_parser("recent", help="查看会话最近的用户与助手正文")
    recent.add_argument("-s", "--session", required=True, help="完整或唯一前缀会话 ID，也支持完整标题")
    recent.add_argument("-n", "--limit", type=int, default=30)
    recent.add_argument("--json", action="store_true")
    recent.set_defaults(handler=handle_recent)

    search = subparsers.add_parser("search", help="检索用户与助手正文")
    search.add_argument("-q", "--query", required=True)
    search.add_argument("-s", "--session", help="限定会话")
    search.add_argument("--role", choices=["user", "assistant"], help="限定发言角色")
    search.add_argument("-C", "--context", type=int, default=0, help="上下文条数")
    search.add_argument("-n", "--limit", type=int, default=20)
    search.add_argument("--json", action="store_true")
    search.set_defaults(handler=handle_search)
    return parser


def main() -> None:
    if sys.stdout.encoding != "utf-8":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except AttributeError:
            pass
    parser = build_parser()
    args = parser.parse_args()
    if getattr(args, "limit", 1) < 1 or getattr(args, "context", 0) < 0:
        parser.error("limit 必须大于 0，context 不能小于 0")
    try:
        args.handler(args)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
