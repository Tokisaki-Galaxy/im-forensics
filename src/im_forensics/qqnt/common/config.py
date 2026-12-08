# -*- coding: utf-8 -*-
"""QQ NT 数据库配置管理。

QQ NT 每个库有独立的 salt 与密钥，提取成功后写回配置文件，后续直接复用。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from ...config import Config

PROFILE_DB = "profile_info.db"
MESSAGE_DB = "nt_msg.db"


class QQConfigManager:
    """QQ NT 账号、路径与密钥配置。"""

    def __init__(
        self,
        config_path: Optional[Path] = None,
        config: Optional[Config] = None,
    ):
        self._config = config or Config(config_path)

    @property
    def config(self) -> Config:
        return self._config

    # ------------------------------------------------------------------
    def get_uin(self) -> Optional[int]:
        value = self._config.section("qqnt").get("uin")
        return int(value) if value else None

    def set_uin(self, uin: int) -> None:
        self._config.update_section("qqnt", {"uin": int(uin)})

    def get_db_dir(self) -> Optional[str]:
        value = self._config.section("qqnt").get("db_dir")
        return str(value) if value else None

    def set_db_dir(self, db_dir: str | Path) -> None:
        self._config.update_section("qqnt", {"db_dir": str(Path(db_dir).resolve())})

    def get_output_dir(self) -> Path:
        value = self._config.section("qqnt").get("output_dir")
        if value:
            path = Path(str(value)).expanduser()
            if not path.is_absolute():
                path = self._config.path.parent / path
            return path.resolve()
        return (Path.cwd() / "exports").resolve()

    # ------------------------------------------------------------------
    def get_key(self, db_name: str, salt_hex: Optional[str] = None) -> Optional[str]:
        """返回指定库的缓存密钥；提供 salt 时必须匹配才返回。"""
        databases = self._config.section("qqnt").get("databases")
        if not isinstance(databases, dict):
            return None
        info = databases.get(db_name)
        if not isinstance(info, dict):
            return None
        cached_salt = info.get("salt")
        if salt_hex and cached_salt and str(cached_salt).lower() != salt_hex.lower():
            return None
        key = info.get("key")
        return str(key) if key else None

    def set_key(self, db_name: str, salt_hex: str, key_hex: str) -> None:
        section = self._config.section("qqnt")
        databases = section.get("databases")
        if not isinstance(databases, dict):
            databases = {}
            section["databases"] = databases
        databases[db_name] = {"salt": salt_hex.lower(), "key": key_hex.lower()}

    def save(self) -> None:
        self._config.save()
