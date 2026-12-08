# -*- coding: utf-8 -*-
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "src", ROOT / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))


@pytest.fixture
def wechat_key() -> bytes:
    return bytes(range(32))


@pytest.fixture
def qqnt_key() -> bytes:
    return bytes(range(32, 64))


@pytest.fixture
def config_file(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "config.json"
    monkeypatch.setenv("IM_FORENSICS_CONFIG", str(path))
    return path
