# -*- coding: utf-8 -*-
"""微信语音消息批量导出

语音和图片的存储方式完全不同：图片是 ``msg/attach`` 下的独立 ``.dat`` 文件，
语音的原始数据就躺在 ``message/media_*.db`` 的 ``VoiceInfo.voice_data`` 字段里。
解出数据库这一层拿到的就是明文 SILK，不需要再解一次。

``VoiceInfo`` 通过 ``chat_name_id`` 关联到 ``Name2Id`` 表里的 ``user_name``，
而不是像消息表那样直接用 ``Msg_<md5>`` 分表。一次导出要遍历全部会话，
所以这里按会话 id 分组，而不是按联系人分表查。
"""

from __future__ import annotations

import datetime
import json
from dataclasses import dataclass
from pathlib import Path

import apsw

from ..common.contact_resolver import ContactResolver
from ..common.time_utils import DEFAULT_TZ, parse_date_boundary
from ..db import WeChatStore
from ...db import DatabaseError
from .silk_wav import (
    SilkDecodeError,
    SilkInfo,
    count_frames,
    is_voice_blob,
    silk_to_wav,
)

# 语音库可能拆成多个分卷，逐个尝试
_VOICE_DB_CANDIDATES = ("message/media_0.db", "message/media_1.db")

# 同一会话里按这个前缀命名输出文件，保证不重名
_FILE_STEM = "voice_{local_id}"


@dataclass
class VoiceMessage:
    """单条语音消息"""

    local_id: int
    timestamp: int
    peer: str = ""
    size: int = 0
    duration_ms: int = 0
    output_file: str = ""
    note: str = ""

    @property
    def iso_time(self) -> str:
        return datetime.datetime.fromtimestamp(self.timestamp).strftime("%Y-%m-%d %H:%M:%S")

    @property
    def duration(self) -> float:
        return self.duration_ms / 1000.0


class VoiceExportService:
    """语音消息导出流水线"""

    def __init__(
        self,
        db_dir: str | Path | None = None,
        tz=DEFAULT_TZ,
        key: str | bytes | None = None,
        store: WeChatStore | None = None,
    ) -> None:
        self.store = store or WeChatStore.from_config(db_dir=db_dir, key=key)
        self.db_dir = self.store.db_dir
        self.tz = tz
        self.contact_resolver = ContactResolver(self.store)

    # ------------------------------------------------------------------ 路径
    def voice_databases(self) -> list[str]:
        return [rel for rel in _VOICE_DB_CANDIDATES if (self.db_dir / rel).is_file()]

    def _resolve_peer(self, target: str) -> tuple[str, str]:
        """把用户输入的备注名/昵称/微信 ID 解析成真实的 username"""
        profile = self.contact_resolver.find_contact(target)
        return profile.username, profile.display_name

    def _name_table(self, conn: apsw.Connection) -> dict[int, str]:
        """Name2Id: id -> user_name"""
        result: dict[int, str] = {}
        for row in conn.execute("SELECT rowid, user_name FROM Name2Id"):
            if row[1]:
                result[row[0]] = row[1].strip()
        return result

    def _iter_rows(self, peer: str, start_ts: int, end_ts: int):
        """遍历指定会话在全部语音分卷里的语音记录"""
        for relative in self.voice_databases():
            try:
                with self.store.connect(relative) as conn:
                    names = self._name_table(conn)
                    chat_id = next((k for k, v in names.items() if v == peer), None)
                    if chat_id is None:
                        continue
                    rows = conn.execute(
                        "SELECT local_id, create_time, voice_data FROM VoiceInfo "
                        "WHERE chat_name_id=? AND create_time BETWEEN ? AND ? "
                        "ORDER BY create_time",
                        (chat_id, start_ts, end_ts),
                    ).fetchall()
            except (apsw.Error, DatabaseError):
                continue
            for row in rows:
                yield row

    # ------------------------------------------------------------------ 导出
    def export(
        self,
        contact: str,
        out_dir: str | Path,
        since: str | None = None,
        until: str | None = None,
        fmt: str = "wav",
        workdir: str | Path | None = None,
    ) -> dict:
        """导出某位联系人的全部语音

        ``fmt`` 支持 ``wav`` 和 ``silk``：前者解码成可直接播放的音频，
        后者只还原成标准 SILK 文件，不需要安装 SILK 解码依赖。
        """
        peer, display = self._resolve_peer(contact)
        target_dir = Path(out_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        start_ts = (
            int(parse_date_boundary(since, is_end=False, tz=self.tz).timestamp())
            if since
            else 0
        )
        end_ts = (
            int(parse_date_boundary(until, is_end=True, tz=self.tz).timestamp())
            if until
            else 2**62
        )

        messages: list[VoiceMessage] = []
        exported = 0
        failed = 0
        skipped = 0

        for local_id, create_time, blob in self._iter_rows(peer, start_ts, end_ts):
            if not blob:
                skipped += 1
                continue
            data = bytes(blob)
            msg = VoiceMessage(local_id=local_id, timestamp=create_time, peer=peer, size=len(data))

            if not is_voice_blob(data):
                msg.note = "不是 SILK 语音数据"
                skipped += 1
                messages.append(msg)
                continue

            try:
                info: SilkInfo = count_frames(data)
                msg.duration_ms = info.duration_ms
            except SilkDecodeError as exc:
                msg.note = str(exc)
                skipped += 1
                messages.append(msg)
                continue

            stem = _FILE_STEM.format(local_id=local_id)
            try:
                if fmt == "silk":
                    from .silk_wav import wechat_silk_to_standard

                    dst = target_dir / f"{stem}.silk"
                    dst.write_bytes(wechat_silk_to_standard(data))
                else:
                    dst = target_dir / f"{stem}.wav"
                    silk_to_wav(data, dst, workdir=workdir)
                msg.output_file = str(dst)
                exported += 1
            except SilkDecodeError as exc:
                msg.note = str(exc)
                failed += 1
            messages.append(msg)

        return {
            "contact": display,
            "peer": peer,
            "format": fmt,
            "total": len(messages),
            "exported": exported,
            "failed": failed,
            "skipped": skipped,
            "output_dir": str(target_dir),
            "messages": [
                {
                    "local_id": m.local_id,
                    "time": iso_or_empty(m.timestamp),
                    "size": m.size,
                    "duration": round(m.duration, 2),
                    "output_file": m.output_file,
                    "note": m.note,
                }
                for m in messages
            ],
        }


def iso_or_empty(ts: int) -> str:
    if not ts:
        return ""
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def dump_json(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False, indent=2)
