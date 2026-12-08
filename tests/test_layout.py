# -*- coding: utf-8 -*-
import pytest

from im_forensics.db.layout import QQNT_LAYOUT, WECHAT_LAYOUT, PageLayout


def test_wechat_layout_defaults():
    assert WECHAT_LAYOUT.page_size == 4096
    assert WECHAT_LAYOUT.header_size == 0
    assert WECHAT_LAYOUT.reserve_size == 80
    assert WECHAT_LAYOUT.mac_algorithm == "sha512"
    assert WECHAT_LAYOUT.mac_offset == 4096 - 80 + 16
    assert WECHAT_LAYOUT.ciphertext_size == 4016


def test_qqnt_layout_defaults():
    assert QQNT_LAYOUT.header_size == 1024
    assert QQNT_LAYOUT.reserve_size == 48
    assert QQNT_LAYOUT.mac_size == 20
    assert QQNT_LAYOUT.mac_algorithm == "sha1"
    assert QQNT_LAYOUT.raw_key is True
    assert QQNT_LAYOUT.mac_offset == 4096 - 48 + 16


def test_ciphertext_size_accounts_for_salt_only_on_page_one():
    assert WECHAT_LAYOUT.ciphertext_size_for(1) == 4000
    assert WECHAT_LAYOUT.ciphertext_size_for(2) == 4016
    assert QQNT_LAYOUT.ciphertext_size_for(1) == 4032
    assert QQNT_LAYOUT.ciphertext_size_for(2) == 4048


def test_invalid_layout_rejected():
    with pytest.raises(ValueError):
        PageLayout(iv_size=16, mac_size=80, reserve_size=80)
    with pytest.raises(ValueError):
        PageLayout(page_size=0)
    with pytest.raises(ValueError):
        PageLayout(kdf_iterations=0)
