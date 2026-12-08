# -*- coding: utf-8 -*-
"""统一配置文件读写。

配置文件保存数据库路径与密钥，默认落在仓库根目录的 ``config.json``（已被
``.gitignore`` 屏蔽）。可以通过 ``IM_FORENSICS_CONFIG`` 指向别处，便于把
凭据与代码分开存放。

文件结构::

    {
      "wechat": {"db_dir": "...", "key": "..."},
      "qqnt": {
        "uin": 10001,
        "db_dir": "...",
        "output_dir": "exports",
        "databases": {"nt_msg.db": {"salt": "...", "key": "..."}}
      }
    }
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

CONFIG_ENV = "IM_FORENSICS_CONFIG"
CONFIG_FILENAME = "config.json"

#: 旧版扁平的 QQ 配置键，读取时自动迁移到 ``qqnt`` 段。
LEGACY_QQ_KEYS = ("uin", "db_dir", "cache_dir", "databases")


def default_config_path() -> Path:
    """确定配置文件位置：环境变量优先，其次仓库根目录，最后当前目录。"""
    override = os.environ.get(CONFIG_ENV)
    if override:
        return Path(override).expanduser().resolve()
    repo_root = Path(__file__).resolve().parents[2]
    repo_config = repo_root / CONFIG_FILENAME
    if repo_config.exists():
        return repo_config
    return (Path.cwd() / CONFIG_FILENAME).resolve()


class Config:
    """轻量级 JSON 配置容器，写入使用原子替换。"""

    def __init__(self, path: str | Path | None = None):
        self._path = Path(path).expanduser().resolve() if path else default_config_path()
        self._data: dict[str, Any] = {}
        self._loaded = False
        self._migrated = False

    @property
    def path(self) -> Path:
        return self._path

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        if self._path.is_file():
            try:
                with open(self._path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
                if isinstance(data, dict):
                    self._data = data
            except OSError as exc:
                raise RuntimeError(f"无法读取配置文件 {self._path}: {exc}") from exc
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"配置文件不是合法的 JSON: {self._path}: {exc}") from exc
        self._migrate_legacy()
        self._loaded = True

    def _migrate_legacy(self) -> None:
        """把旧版顶层的 QQ 配置搬进 ``qqnt`` 段。"""
        legacy = {key: self._data.pop(key) for key in LEGACY_QQ_KEYS if key in self._data}
        if not legacy:
            return
        section = self._data.get("qqnt")
        if not isinstance(section, dict):
            section = {}
            self._data["qqnt"] = section
        for key, value in legacy.items():
            if key == "cache_dir":
                continue
            section.setdefault(key, value)
        self._migrated = True

    @property
    def data(self) -> dict[str, Any]:
        self._ensure_loaded()
        return self._data

    @property
    def migrated(self) -> bool:
        """加载时是否发生过旧版结构迁移。"""
        return self._migrated

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value

    def section(self, name: str) -> dict[str, Any]:
        value = self.data.get(name)
        if not isinstance(value, dict):
            value = {}
            self.data[name] = value
        return value

    def update_section(self, name: str, values: dict[str, Any]) -> None:
        self.section(name).update(values)

    def save(self) -> None:
        self._ensure_loaded()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.is_file():
            backup = self._path.with_name(self._path.name + ".bak")
            try:
                shutil.copy2(self._path, backup)
            except OSError:
                pass
        tmp = self._path.with_name(self._path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(self._data, handle, ensure_ascii=False, indent=2)
        tmp.replace(self._path)
        self._migrated = False
