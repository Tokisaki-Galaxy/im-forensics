# -*- coding: utf-8 -*-
import pytest

from im_forensics.db.layout import PENDING_BYTE, QQNT_LAYOUT, WECHAT_LAYOUT, PageLayout


def test_wechat_layout_defaults():
    assert WECHAT_LAYOUT.page_size == 4096
    assert WECHAT_LAYOUT.header_size == 0
    assert WECHAT_LAYOUT.reserve_size == 80
    assert WECHAT_LAYOUT.mac_algorithm == "sha512"
    assert WECHAT_LAYOUT.mac_offset == 4096 - 80 + 16


def test_qqnt_layout_defaults():
    assert QQNT_LAYOUT.header_size == 1024
    assert QQNT_LAYOUT.reserve_size == 48
    assert QQNT_LAYOUT.mac_size == 20
    assert QQNT_LAYOUT.mac_algorithm == "sha1"
    assert QQNT_LAYOUT.raw_key is True
    assert QQNT_LAYOUT.mac_offset == 4096 - 48 + 16


def test_lock_page_follows_sqlite_pending_byte():
    assert PENDING_BYTE == 0x40000000
    assert WECHAT_LAYOUT.lock_page == 262145
    # SQLite 的 PENDING_BYTE_PAGE 宏只除以 page_size，私有头不参与换算：
    # VFS 交给 SQLite 的视图已经剥掉 header，第 262145 个逻辑页正好从 1GiB 起
    assert QQNT_LAYOUT.lock_page == 262145
    assert PageLayout(page_size=1024).lock_page == 1048577


def test_lock_page_can_be_injected_for_tests():
    """测试用小 pending_byte，避免造 1GiB 文件。"""
    layout = PageLayout(pending_byte=4096 * 4)
    assert layout.lock_page == 5
    assert layout.blocked_from(4) is None
    assert layout.blocked_from(5) == 5


def test_blocked_from_reports_boundary():
    assert WECHAT_LAYOUT.blocked_from(262144) is None
    assert WECHAT_LAYOUT.blocked_from(262145) == 262145
    assert WECHAT_LAYOUT.blocked_from(400_000) == 262145


def test_invalid_layout_rejected():
    with pytest.raises(ValueError):
        PageLayout(iv_size=16, mac_size=80, reserve_size=80)
    with pytest.raises(ValueError):
        PageLayout(page_size=0)
    with pytest.raises(ValueError):
        PageLayout(kdf_iterations=0)
