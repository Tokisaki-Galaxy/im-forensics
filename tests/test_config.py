# -*- coding: utf-8 -*-
from __future__ import annotations

import json

import pytest

from im_forensics.config import Config


def test_config_roundtrip(tmp_path, monkeypatch):
    path = tmp_path / "nested" / "config.json"
    monkeypatch.setenv("IM_FORENSICS_CONFIG", str(path))

    config = Config()
    assert config.path == path
    config.update_section("wechat", {"key": "ab" * 32})
    config.update_section("qqnt", {"uin": 1})
    config.save()

    assert path.is_file()
    assert not (tmp_path / "nested" / "config.json.tmp").exists()

    reloaded = Config()
    assert reloaded.section("wechat")["key"] == "ab" * 32
    assert reloaded.section("qqnt")["uin"] == 1


def test_missing_file_yields_empty_sections(tmp_path, monkeypatch):
    monkeypatch.setenv("IM_FORENSICS_CONFIG", str(tmp_path / "absent.json"))
    config = Config()
    assert config.section("wechat") == {}
    assert config.get("nothing", "fallback") == "fallback"


def test_unknown_sections_are_preserved(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setenv("IM_FORENSICS_CONFIG", str(path))
    path.write_text('{"custom": {"keep": true}}', encoding="utf-8")

    config = Config()
    config.update_section("wechat", {"key": "00" * 32})
    config.save()

    assert Config().get("custom") == {"keep": True}


def test_legacy_flat_qq_config_is_migrated(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setenv("IM_FORENSICS_CONFIG", str(path))
    path.write_text(
        '{"uin": 12345, "db_dir": "D:/qq", "cache_dir": "data/qqnt_cache",'
        ' "databases": {"nt_msg.db": {"salt": "aa", "key": "bb"}}}',
        encoding="utf-8",
    )

    config = Config()
    section = config.section("qqnt")
    assert config.migrated is True
    assert section["uin"] == 12345
    assert section["db_dir"] == "D:/qq"
    assert "cache_dir" not in section
    assert section["databases"]["nt_msg.db"]["key"] == "bb"
    assert "uin" not in config.data


def test_corrupt_config_raises_without_dataclass_loss(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setenv("IM_FORENSICS_CONFIG", str(path))
    path.write_text("{ not json", encoding="utf-8")

    with pytest.raises(RuntimeError, match="JSON"):
        Config().section("wechat")
    # 原文件必须原样保留
    assert path.read_text(encoding="utf-8") == "{ not json"


def test_save_keeps_backup(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setenv("IM_FORENSICS_CONFIG", str(path))
    config = Config()
    config.update_section("wechat", {"key": "aa" * 32})
    config.save()
    config.update_section("wechat", {"key": "bb" * 32})
    config.save()

    backup = path.with_name("config.json.bak")
    assert backup.is_file()
    assert json.loads(backup.read_text(encoding="utf-8"))["wechat"]["key"] == "aa" * 32
