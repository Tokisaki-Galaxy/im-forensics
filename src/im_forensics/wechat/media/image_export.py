# -*- coding: utf-8 -*-
"""微信图片消息批量导出

把某个联系人的图片消息从 ``msg/attach/<wxid_md5>/<YYYY-MM>/Img/`` 里取出来，
用 :mod:`im_forensics.wechat.media.dat_image` 解密成可直接查看的 jpg/png。

同一张图片在本地可能有三种形态：
    ``<md5>_h.dat``  高清原图（用户点开看过才会落盘）
    ``<md5>.dat``    中图（约 30-120KB）
    ``<md5>_t.dat``  缩略图（约 5-12KB，聊天窗口里默认显示的清晰度）

导出时按 ``prefer`` 顺序取可用的最高清版本；缺失原图的会在清单里标注，便于后续判断
是否值得走 CDN 重拉。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import apsw

from ..common.contact_resolver import ContactResolver
from ..common.time_utils import DEFAULT_TZ, parse_date_boundary
from ..crypto.wcdb_decompress import decompress_wcdb_content
from ..db import WeChatStore
from ...db import DatabaseError
from .dat_image import DatImageKey, decrypt_dat, extract_wxgf_hevc, resolve_image_key

IMAGE_MSG_TYPE = 3
_QUALITY_ORDER = {"hd": 0, "mid": 1, "thumb": 2}
_SUFFIX_QUALITY = (("_h.dat", "hd"), (".dat", "mid"), ("_t.dat", "thumb"))
_MD5_RE = re.compile(r"[0-9a-f]{32}")


@dataclass
class ImageMessage:
    """单条图片消息的落盘信息"""

    local_id: int
    timestamp: int
    msg_md5: str = ""
    aeskey: str = ""
    mid_size: int = 0
    hd_size: int = 0
    thumb_size: int = 0
    local_md5: list[str] = field(default_factory=list)
    quality: str = "none"
    source_file: str = ""
    output_file: str = ""
    output_size: int = 0
    note: str = ""

    @property
    def iso_time(self) -> str:
        return datetime.datetime.fromtimestamp(self.timestamp).strftime("%Y-%m-%d %H:%M:%S")


class ImageExportService:
    """图片消息导出流水线"""

    def __init__(
        self,
        db_dir: str | Path | None = None,
        attach_root: str | Path | None = None,
        account_wxid: str | None = None,
        ffmpeg_path: str | None = None,
        tz=DEFAULT_TZ,
        key: str | bytes | None = None,
        store: WeChatStore | None = None,
    ) -> None:
        self.store = store or WeChatStore.from_config(db_dir=db_dir, key=key)
        self.db_dir = self.store.db_dir
        self.tz = tz
        self.contact_resolver = ContactResolver(self.store)
        self.attach_root = Path(attach_root) if attach_root else self._guess_attach_root()
        self.account_wxid = account_wxid or self._guess_account_wxid()
        self.ffmpeg_path = ffmpeg_path or os.environ.get("IM_FORENSICS_FFMPEG") or shutil.which("ffmpeg")

    # ------------------------------------------------------------------ 路径
    def _guess_attach_root(self) -> Path | None:
        """从数据库目录猜测原始附件根目录 (db_storage 的兄弟目录 msg/attach)"""
        for base in (self.db_dir, *self.db_dir.parents):
            cand = base / "msg" / "attach"
            if cand.is_dir():
                return cand
        return None

    def _guess_account_wxid(self) -> str | None:
        """从 attach 路径的账号目录 (wxid_xxx_7004) 反推登录账号 wxid"""
        if self.attach_root is None:
            return None
        # .../xwechat_files/<wxid>_<4位后缀>/msg/attach
        try:
            name = self.attach_root.parents[1].name
        except IndexError:
            return None
        if name.startswith("wxid_") and "_" in name[5:]:
            return name.rsplit("_", 1)[0]
        return name or None

    # ------------------------------------------------------------------ 数据
    def _load_local_md5_map(self, wxid: str) -> dict[int, list[str]]:
        """message_local_id -> 本地文件 md5 列表（来自 message_resource）"""
        if not (self.db_dir / "message" / "message_resource.db").is_file():
            return {}
        with self.store.connect("message/message_resource.db") as conn:
            row = conn.execute("SELECT rowid FROM ChatName2Id WHERE user_name=?", (wxid,)).fetchone()
            if not row:
                return {}
            chat_id = row[0]
            result: dict[int, list[str]] = {}
            for local_id, packed in conn.execute(
                "SELECT message_local_id, packed_info FROM MessageResourceInfo WHERE chat_id=?",
                (chat_id,),
            ):
                if not packed:
                    continue
                md5s = _MD5_RE.findall(bytes(packed).decode("latin-1"))
                if md5s:
                    result.setdefault(local_id, []).extend(md5s)
            return result

    def _iter_image_rows(self, wxid: str, start_ts: int, end_ts: int):
        table = f"Msg_{hashlib.md5(wxid.encode('utf-8')).hexdigest()}"
        shards = [p.relative_to(self.db_dir).as_posix() for p in self.store.message_shards()]
        self.store.warm(shards)
        for relative in shards:
            try:
                with self.store.connect(relative) as conn:
                    cur = conn.cursor()
                    if not cur.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                    ).fetchone():
                        continue
                    rows = cur.execute(
                        f'SELECT local_id, create_time, message_content FROM "{table}" '
                        "WHERE local_type=? AND create_time BETWEEN ? AND ? ORDER BY create_time",
                        (IMAGE_MSG_TYPE, start_ts, end_ts),
                    ).fetchall()
            except (apsw.Error, DatabaseError):
                continue
            for row in rows:
                yield row

    @staticmethod
    def _parse_img_xml(raw: str) -> dict:
        info = {"md5": "", "aeskey": "", "mid_size": 0, "hd_size": 0, "thumb_size": 0}
        if not raw or "<img" not in raw:
            return info
        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            return info
        img = root if root.tag == "img" else root.find("img")
        if img is None:
            return info
        info["md5"] = img.get("md5", "")
        info["aeskey"] = img.get("aeskey", "")
        for attr, key in (("length", "mid_size"), ("hdlength", "hd_size"), ("cdnthumblength", "thumb_size")):
            try:
                info[key] = int(img.get(attr) or 0)
            except ValueError:
                pass
        return info

    def _pick_local_file(self, dir_md5: Path, month: str, md5s: list[str], prefer: list[str]):
        """在 Img 目录里按清晰度优先级找可用文件"""
        img_dir = self.attach_root / dir_md5 / month / "Img"
        if not img_dir.is_dir():
            return None, None
        for quality in prefer:
            suffix = next(s for s, q in _SUFFIX_QUALITY if q == quality)
            for md5 in md5s:
                cand = img_dir / (md5 + suffix)
                if cand.is_file() and cand.stat().st_size > 0:
                    return cand, quality
        return None, None

    def _wxgf_to_png(self, data: bytes, dst: Path) -> Path | None:
        """把 wxgf 容器里的 HEVC 静止帧转成 PNG；无 ffmpeg 时返回 None"""
        if not self.ffmpeg_path:
            return None
        stream = extract_wxgf_hevc(data)
        if not stream:
            return None
        with tempfile.TemporaryDirectory(prefix="wxgf_") as tmp:
            hevc = Path(tmp) / "frame.hevc"
            hevc.write_bytes(stream)
            cmd = [
                self.ffmpeg_path,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "hevc",
                "-i",
                str(hevc),
                "-frames:v",
                "1",
                "-update",
                "1",
                str(dst),
            ]
            try:
                subprocess.run(cmd, check=True, capture_output=True, timeout=120)
            except (OSError, subprocess.SubprocessError):
                return None
        return dst if dst.is_file() and dst.stat().st_size else None

    # ------------------------------------------------------------------ 主流程
    def export(
        self,
        contact: str,
        out_dir: str | Path,
        since: str | None = None,
        until: str | None = None,
        prefer: tuple[str, ...] = ("hd", "mid", "thumb"),
        keep_wxgf: bool = True,
        write_manifest: bool = True,
    ) -> dict:
        """导出联系人全部图片消息

        :param prefer: 清晰度优先顺序，可选 hd/mid/thumb
        :param keep_wxgf: 中图是微信自研 wxgf 容器时，是否保留原始文件
        """
        if self.attach_root is None or not self.attach_root.is_dir():
            raise FileNotFoundError("未能定位 msg/attach 目录，请通过 attach_root 显式指定")

        profile = self.contact_resolver.find_contact(contact)
        wxid = profile.username
        dir_md5 = hashlib.md5(wxid.encode("utf-8")).hexdigest()

        now = datetime.datetime.now(tz=self.tz)
        start_dt = (
            parse_date_boundary(since, is_end=False, default_year=now.year, tz=self.tz)
            if since
            else datetime.datetime(1970, 1, 1, tzinfo=self.tz)
        )
        end_dt = (
            parse_date_boundary(until, is_end=True, default_year=now.year, tz=self.tz)
            if until
            else datetime.datetime(2099, 12, 31, 23, 59, 59, tzinfo=self.tz)
        )

        rows = list(self._iter_image_rows(wxid, int(start_dt.timestamp()), int(end_dt.timestamp())))
        if not rows:
            return {"contact": profile.display_name, "wxid": wxid, "total": 0, "exported": 0, "messages": []}

        local_md5_map = self._load_local_md5_map(wxid)
        sample = next(
            (p for p in sorted(self.attach_root.glob(f"{dir_md5}/*/Img/*_t.dat"))),
            None,
        )
        if sample is None:
            raise FileNotFoundError(f"attach 目录下没有可用的 {dir_md5} 图片样本，无法派生密钥")
        if not self.account_wxid:
            raise RuntimeError("未能确定登录账号 wxid，请通过 account_wxid 显式指定")
        key: DatImageKey = resolve_image_key(sample, self.account_wxid)

        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)

        results: list[ImageMessage] = []
        for local_id, create_time, content in rows:
            raw = decompress_wcdb_content(content)
            info = self._parse_img_xml(raw)
            month = datetime.datetime.fromtimestamp(create_time).strftime("%Y-%m")
            md5s = local_md5_map.get(local_id, [])
            if not md5s and info["md5"]:
                md5s = [info["md5"]]

            item = ImageMessage(
                local_id=local_id,
                timestamp=create_time,
                msg_md5=info["md5"],
                aeskey=info["aeskey"],
                mid_size=info["mid_size"],
                hd_size=info["hd_size"],
                thumb_size=info["thumb_size"],
                local_md5=md5s,
            )

            src, quality = self._pick_local_file(Path(dir_md5), month, md5s, list(prefer))
            if src is None:
                item.note = "本地无缓存，仅有 CDN 记录（可能已过期）"
                results.append(item)
                continue

            plain, ext = decrypt_dat(src.read_bytes(), key)
            if plain is None:
                item.note = f"解密失败: {ext}"
                results.append(item)
                continue

            item.quality = quality
            item.source_file = str(src)
            stem = (
                datetime.datetime.fromtimestamp(create_time).strftime("%Y%m%d_%H%M%S")
                + f"_{local_id}_{quality}"
            )

            if ext == "wxgf":
                if keep_wxgf:
                    (out_path / f"{stem}.wxgf").write_bytes(plain)
                converted = self._wxgf_to_png(plain, out_path / f"{stem}.png")
                if converted is None:
                    item.note = "wxgf 容器转换失败，仅保留原始文件"
                    if not keep_wxgf:
                        (out_path / f"{stem}.wxgf").write_bytes(plain)
                    results.append(item)
                    continue
                dst = converted
                ext = "png"
            else:
                dst = out_path / f"{stem}.{ext}"
                dst.write_bytes(plain)

            item.output_file = str(dst)
            item.output_size = dst.stat().st_size
            results.append(item)

        manifest = {
            "contact": profile.display_name,
            "wxid": wxid,
            "account_wxid": self.account_wxid,
            "attach_root": str(self.attach_root),
            "key": key.describe(),
            "total": len(results),
            "exported": sum(1 for r in results if r.output_file),
            "by_quality": {
                q: sum(1 for r in results if r.quality == q)
                for q in ("hd", "mid", "thumb", "none")
            },
            "messages": [
                {
                    "local_id": r.local_id,
                    "time": r.iso_time,
                    "timestamp": r.timestamp,
                    "msg_md5": r.msg_md5,
                    "aeskey": r.aeskey,
                    "cdn_mid_size": r.mid_size,
                    "cdn_hd_size": r.hd_size,
                    "local_md5": r.local_md5,
                    "quality": r.quality,
                    "source_file": r.source_file,
                    "output_file": r.output_file,
                    "output_size": r.output_size,
                    "note": r.note,
                }
                for r in results
            ],
        }
        if write_manifest:
            (out_path / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        return manifest
