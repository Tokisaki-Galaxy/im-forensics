# -*- coding: utf-8 -*-
from __future__ import annotations

import importlib

import pytest


@pytest.mark.parametrize(
    "module",
    [
        "im_forensics.config",
        "im_forensics.db",
        "im_forensics.db.cipher",
        "im_forensics.db.database",
        "im_forensics.db.vfs",
        "im_forensics.db.wal",
        "im_forensics.wechat.db",
        "im_forensics.qqnt.db",
        "im_forensics.opencode.service",
        "im_forensics.opencode.cli",
    ],
)
def test_module_imports_standalone(module):
    """每个模块都必须能独立导入，不受导入顺序影响。"""
    imported = importlib.import_module(module)
    assert imported is not None


def test_qq_store_importable_before_resolver():
    db_module = importlib.import_module("im_forensics.qqnt.db")
    assert hasattr(db_module, "QQStore")


def test_wechat_store_importable_first():
    importlib.import_module("im_forensics.wechat.db")
    from im_forensics.wechat.db import WeChatStore

    assert WeChatStore.__name__ == "WeChatStore"
