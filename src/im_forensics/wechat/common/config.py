# -*- coding: utf-8 -*-
"""微信数据库目录与密钥解析。

微信 4.x 的在线数据目录长这样::

    <账号目录>/db_storage/{contact,message,session,sns,...}/*.db

工具直接读取这里，不再需要先解密出一份副本。
"""

from __future__ import annotations

import os
from pathlib import Path

from ...config import Config

DB_DIR_ENV = "WECHAT_DB_DIR"
KEY_ENV = "WECHAT_DB_KEY"

CANDIDATE_ROOTS = (
    Path.home() / "Documents" / "xwechat_files",
    Path("Z:/xwechat_files"),
    Path("C:/xwechat_files"),
    Path("D:/xwechat_files"),
)

_REQUIRED_RELATIVE = Path("contact") / "contact.db"


def _db_storage_from(path: Path) -> Path | None:
    """把一个候选路径归一化为 db_storage 目录。"""
    if (path / _REQUIRED_RELATIVE).is_file():
        return path
    direct = path / "db_storage"
    if (direct / _REQUIRED_RELATIVE).is_file():
        return direct
    if path.is_dir():
        matches = sorted(path.glob("*/db_storage"))
        matches = [m for m in matches if (m / _REQUIRED_RELATIVE).is_file()]
        if matches:
            return max(matches, key=lambda m: _latest_db_mtime(m))
    return None


def _latest_db_mtime(db_storage: Path) -> float:
    latest = 0.0
    for db in db_storage.glob("*/*.db"):
        try:
            latest = max(latest, db.stat().st_mtime)
        except OSError:
            continue
    return latest


def locate_db_storage(specified: str | Path | None = None) -> Path:
    """定位在线 db_storage 目录。

    优先级：显式参数 > ``WECHAT_DB_DIR`` > 配置文件 > 常见安装位置。
    多个账号目录同时存在时，取数据库最近被改动的那个。
    """
    if specified:
        resolved = _db_storage_from(Path(specified).expanduser().resolve())
        if resolved is None:
            raise FileNotFoundError(f"指定的路径不是有效的微信 db_storage: {specified}")
        return resolved

    env_dir = os.environ.get(DB_DIR_ENV)
    if env_dir:
        resolved = _db_storage_from(Path(env_dir).expanduser().resolve())
        if resolved is None:
            raise FileNotFoundError(
                f"{DB_DIR_ENV} 指向的路径不是有效的微信 db_storage: {env_dir}"
            )
        return resolved

    config_dir = WeChatConfig().db_dir_override()
    if config_dir:
        resolved = _db_storage_from(config_dir)
        if resolved is not None:
            return resolved

    candidates: list[Path] = []
    for root in CANDIDATE_ROOTS:
        resolved = _db_storage_from(root) if root.exists() else None
        if resolved is not None:
            candidates.append(resolved)
    if candidates:
        return max(candidates, key=_latest_db_mtime)

    raise FileNotFoundError(
        "未能自动定位微信 db_storage 目录。\n"
        f"请通过 -d/--db-dir 指定，或设置 {DB_DIR_ENV} 环境变量。"
    )


class WeChatConfig:
    """微信相关配置项。"""

    def __init__(self, config: Config | None = None):
        self._config = config or Config()

    def db_dir_override(self) -> Path | None:
        value = self._config.section("wechat").get("db_dir")
        if not value:
            return None
        return Path(str(value)).expanduser()

    def key_hex(self) -> str | None:
        env_key = os.environ.get(KEY_ENV)
        if env_key:
            return env_key.strip()
        value = self._config.section("wechat").get("key")
        if value:
            return str(value).strip()
        return None

    def key_bytes(self) -> bytes:
        key_hex = self.key_hex()
        if not key_hex:
            raise RuntimeError(
                "未配置微信数据库密钥。请把 32 字节 passphrase 写入 config.json 的 "
                f"wechat.key 字段，或设置 {KEY_ENV} 环境变量。"
            )
        try:
            key = bytes.fromhex(key_hex)
        except ValueError as exc:
            raise RuntimeError("微信数据库密钥必须是十六进制字符串") from exc
        if len(key) != 32:
            raise RuntimeError(
                f"微信数据库密钥应为 32 字节（64 个十六进制字符），当前为 {len(key)} 字节"
            )
        return key

    def store_key(self, key_hex: str) -> None:
        self._config.update_section("wechat", {"key": key_hex.strip().lower()})
        self._config.save()

    def store_db_dir(self, db_dir: str | Path) -> None:
        self._config.update_section("wechat", {"db_dir": str(Path(db_dir).resolve())})
        self._config.save()
