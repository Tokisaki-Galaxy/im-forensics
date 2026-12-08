# -*- coding: utf-8 -*-
from __future__ import annotations

import sys

import pytest

from im_forensics.config import Config
from im_forensics.db.layout import QQNT_LAYOUT
from im_forensics.qqnt.chat.service import QQChatService
from im_forensics.qqnt.common.config import MESSAGE_DB, PROFILE_DB, QQConfigManager
from im_forensics.qqnt.db import QQStore

from helpers import build_sqlite, encrypt_database

MY_UIN = 10001
PEER_UIN = 20002
BASE_TIME = 1_700_000_000


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _field(tag: int, wire: int, payload: bytes) -> bytes:
    key = _varint((tag << 3) | wire)
    if wire == 0:
        return key + _varint(int.from_bytes(payload, "big"))
    return key + _varint(len(payload)) + payload


def qq_text_blob(text: str) -> bytes:
    element = _field(45002, 0, b"\x01") + _field(45101, 2, text.encode("utf-8"))
    return _field(40800, 2, element)


def _build_qq_db(tmp_path, qqnt_key, config_file, rows):
    """按 (方向, 发送者, 时间戳, 文本) 造一套加密的 QQ 库并写配置。"""
    import sqlite3

    nt_db = tmp_path / "Tencent Files" / str(MY_UIN) / "nt_qq" / "nt_db"
    nt_db.mkdir(parents=True)

    profile_plain = build_sqlite(
        tmp_path / "profile_plain.db",
        [
            'CREATE TABLE profile_info_v6("1000" TEXT, "1001" TEXT, "1002" INTEGER, '
            '"20002" TEXT, "20009" TEXT)',
            f'INSERT INTO profile_info_v6 VALUES ("uid_peer", "qid_peer", {PEER_UIN}, "PeerNick", "PeerRemark")',
            f'INSERT INTO profile_info_v6 VALUES ("uid_me", "", {MY_UIN}, "MeNick", "")',
        ],
    )
    encrypt_database(profile_plain, nt_db / PROFILE_DB, QQNT_LAYOUT, qqnt_key)

    msg_plain = build_sqlite(
        tmp_path / "msg_plain.db",
        [
            'CREATE TABLE c2c_msg_table("40001" INTEGER PRIMARY KEY, "40050" INTEGER, '
            '"40013" INTEGER, "40030" INTEGER, "40033" INTEGER, "40011" INTEGER, "40800" BLOB)',
        ],
    )
    conn = sqlite3.connect(str(msg_plain))
    for index, (direction, sender, when, text) in enumerate(rows, start=1):
        conn.execute(
            'INSERT INTO c2c_msg_table VALUES (?, ?, ?, ?, ?, ?, ?)',
            (index, when, direction, PEER_UIN, sender, 1, qq_text_blob(text)),
        )
    conn.commit()
    conn.close()
    encrypt_database(msg_plain, nt_db / MESSAGE_DB, QQNT_LAYOUT, qqnt_key)

    salts = {}
    for name in (MESSAGE_DB, PROFILE_DB):
        with open(nt_db / name, "rb") as handle:
            handle.seek(QQNT_LAYOUT.header_size)
            salts[name] = handle.read(QQNT_LAYOUT.salt_size).hex()

    config = Config(config_file)
    config.update_section(
        "qqnt",
        {
            "uin": MY_UIN,
            "db_dir": str(nt_db),
            "databases": {
                name: {"salt": salt, "key": qqnt_key.hex()} for name, salt in salts.items()
            },
        },
    )
    config.save()
    return nt_db


@pytest.fixture
def qq_live(tmp_path, qqnt_key, config_file):
    rows = [
        (0, PEER_UIN, BASE_TIME + 300, "早上好"),
        (1, MY_UIN, BASE_TIME + 600, "起床了"),
        (0, PEER_UIN, BASE_TIME + 900, "今天很热"),
        (0, PEER_UIN, BASE_TIME + 1200, "晚上再说"),
        # 系统消息发送者为 0，且不计入会话条数
        (3, 0, BASE_TIME + 1500, "对方撤回了一条消息"),
    ]
    return _build_qq_db(tmp_path, qqnt_key, config_file, rows)


def test_store_reads_live_database(qq_live):
    store = QQStore.from_config()
    assert store.uin == MY_UIN
    with store.connect_messages() as conn:
        assert conn.execute("SELECT count(*) FROM c2c_msg_table").fetchone()[0] == 5


def test_contact_resolver(qq_live):
    from im_forensics.qqnt.common.contact_resolver import QQContactResolver

    store = QQStore.from_config()
    resolver = QQContactResolver(store)
    assert resolver.get_display_name(PEER_UIN) == "PeerRemark"
    assert resolver.resolve_target("PeerNick").uin == PEER_UIN


def test_chat_service(qq_live):
    from im_forensics.qqnt.common.contact_resolver import QQContactResolver

    store = QQStore.from_config()
    service = QQChatService(store, QQContactResolver(store))
    peers = service.get_c2c_peers()
    assert peers[0]["peer_uin"] == PEER_UIN
    assert peers[0]["message_count"] == 4

    recent = service.get_recent(PEER_UIN, limit=10)
    assert [message.display_text for message in recent] == [
        "早上好",
        "起床了",
        "今天很热",
        "晚上再说",
        "对方撤回了一条消息",
    ]
    assert [message.is_self for message in recent] == [False, True, False, False, False]
    assert [message.is_system for message in recent] == [False, False, False, False, True]

    report = service.analyze_relationship(PEER_UIN)
    # 系统消息 peer 为 0，本就不属于这个会话
    assert report["volume_metrics"]["total_messages"] == 4
    assert report["volume_metrics"]["my_messages"] == 1

    hits = service.search_messages("很热", peer_uin=PEER_UIN)
    assert len(hits) == 1


def test_config_key_is_bound_to_salt(qq_live):
    manager = QQConfigManager()
    assert manager.get_key(MESSAGE_DB) is not None
    assert manager.get_key(MESSAGE_DB, salt_hex="00" * 16) is None


def test_cli_doctor_smoke(qq_live, monkeypatch, capsys):
    from im_forensics.qqnt.cli import main

    monkeypatch.setattr(sys, "argv", ["qqnt-cli", "doctor"])
    main()
    output = capsys.readouterr().out
    assert "QQ NT 在线库体检" in output
    assert "nt_msg.db" in output


def test_analyze_relationship_aggregates_every_message(qq_live):
    """关系指标必须遍历全部消息，不能只统计最后一条。"""
    from im_forensics.qqnt.common.contact_resolver import QQContactResolver

    store = QQStore.from_config()
    service = QQChatService(store, QQContactResolver(store))
    report = service.analyze_relationship(PEER_UIN)

    daily = report["daily_series"]
    assert sum(day["total"] for day in daily.values()) == 4
    assert sum(day["me"] + day["peer"] for day in daily.values()) == 4
    for day in daily.values():
        assert day["me"] + day["peer"] == day["total"]

    burst = report["burst_metrics"]
    # 消息顺序：对方、我、对方、对方 → 我方最长连续 1 条，对方 2 条
    assert burst["my_max_consecutive_messages"] == 1
    assert burst["peer_max_consecutive_messages"] == 2
    assert burst["peer_follow_ups_after_30min"] == 0
    assert burst["my_follow_ups_after_30min"] == 0

    latency = report["latency_metrics"]
    assert latency["me"]["median_delay_sec"] == 300
    assert latency["peer"]["median_delay_sec"] > 0


def test_nighttime_latency_includes_small_hours(tmp_path, qqnt_key, config_file):
    """凌晨 0-9 点的回复延迟要计入夜间桶，不能整段丢弃。"""
    import datetime

    from im_forensics.qqnt.common.contact_resolver import QQContactResolver

    three_am = int(
        datetime.datetime.now().replace(hour=3, minute=0, second=0, microsecond=0).timestamp()
    )
    rows = [
        (0, PEER_UIN, three_am + 120, "第1条"),
        (1, MY_UIN, three_am + 240, "第2条"),
        (0, PEER_UIN, three_am + 360, "第3条"),
    ]
    _build_qq_db(tmp_path, qqnt_key, config_file, rows)

    store = QQStore.from_config()
    service = QQChatService(store, QQContactResolver(store))
    latency = service.analyze_relationship(PEER_UIN)["latency_metrics"]

    assert latency["me"]["nighttime_median_delay_sec"] == 120
    assert latency["peer"]["nighttime_median_delay_sec"] == 120
    assert latency["me"]["daytime_median_delay_sec"] == 0
    assert latency["peer"]["daytime_median_delay_sec"] == 0


def test_system_message_inside_conversation_is_skipped(tmp_path, qqnt_key, config_file):
    """系统消息即使挂在会话里，也不计入发言量与连续发送。"""
    from im_forensics.qqnt.common.contact_resolver import QQContactResolver

    base = BASE_TIME
    rows = [
        (0, PEER_UIN, base + 60, "在吗"),
        (3, PEER_UIN, base + 120, "对方正在输入"),
        (1, MY_UIN, base + 180, "在"),
    ]
    _build_qq_db(tmp_path, qqnt_key, config_file, rows)

    store = QQStore.from_config()
    service = QQChatService(store, QQContactResolver(store))
    report = service.analyze_relationship(PEER_UIN)

    assert report["volume_metrics"]["total_messages"] == 2
    assert report["volume_metrics"]["my_messages"] == 1
    assert report["volume_metrics"]["peer_messages"] == 1
    # 系统消息不打断连续计数：对方 1 条、我 1 条
    assert report["burst_metrics"]["peer_max_consecutive_messages"] == 1
    assert report["burst_metrics"]["my_max_consecutive_messages"] == 1
    # 系统消息不进入小时分布
    total_hours = sum(report["hourly_distribution"])
    assert total_hours == 2
