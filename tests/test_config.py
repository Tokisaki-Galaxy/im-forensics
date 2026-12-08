# -*- coding: utf-8 -*-
from __future__ import annotations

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
