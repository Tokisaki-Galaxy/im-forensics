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
    assert WECHAT_LAYOUT.lock_page() == 262145
    assert QQNT_LAYOUT.lock_page() == 262145


def test_crosses_lock_page_boundary():
    assert not WECHAT_LAYOUT.crosses_lock_page(262144)
    assert WECHAT_LAYOUT.crosses_lock_page(262145)
    # 与页大小 1 KiB 的库一致：锁字节页号随页大小变化
    assert PageLayout(page_size=1024).lock_page() == 1048577


def test_invalid_layout_rejected():
    with pytest.raises(ValueError):
        PageLayout(iv_size=16, mac_size=80, reserve_size=80)
    with pytest.raises(ValueError):
        PageLayout(page_size=0)
    with pytest.raises(ValueError):
        PageLayout(kdf_iterations=0)
