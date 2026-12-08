# -*- coding: utf-8 -*-
"""微信数据库目录探测器。

工具直接读取微信在线库，``specified`` 可以指向 ``db_storage``、账号目录或
``xwechat_files`` 根目录，最终都会归一化为 ``db_storage``。
"""

from __future__ import annotations

from pathlib import Path

from .config import locate_db_storage


def locate_wechat_db_dir(specified_path: str | Path | None = None) -> Path:
    """返回合法的微信 ``db_storage`` 目录。"""
    return locate_db_storage(specified_path)
