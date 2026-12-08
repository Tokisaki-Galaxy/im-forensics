# -*- coding: utf-8 -*-
from __future__ import annotations

import pytest

from im_forensics.db.cipher import PageCipher
from im_forensics.db.errors import PageAuthError
from im_forensics.db.layout import QQNT_LAYOUT, WECHAT_LAYOUT

from helpers import build_sqlite, derive_keys, encrypt_database, read_database_pages


def _make_plain(tmp_path, rows: int = 5):
    path = tmp_path / "plain.db"
    statements = ["CREATE TABLE demo(id INTEGER PRIMARY KEY, body TEXT)"]
    statements += [f"INSERT INTO demo(body) VALUES ('row-{i}')" for i in range(rows)]
    return build_sqlite(path, statements)


@pytest.mark.parametrize("layout", [WECHAT_LAYOUT, QQNT_LAYOUT])
def test_decrypt_page_roundtrip(tmp_path, layout, wechat_key):
    secret = wechat_key
    plain = _make_plain(tmp_path)
    encrypted = tmp_path / "encrypted.db"
    salt = encrypt_database(plain, encrypted, layout, secret)

    cipher = PageCipher(layout, secret)
    pages = read_database_pages(encrypted, layout)
    plaintext_pages = plain.read_bytes()
    assert cipher.verify_page1(pages[0])
    for index, page in enumerate(pages, start=1):
        decrypted = cipher.decrypt_page(page, index, salt)
        expected = plaintext_pages[(index - 1) * layout.page_size : index * layout.page_size]
        assert decrypted == expected


def test_wrong_key_is_detected(tmp_path, wechat_key):
    plain = _make_plain(tmp_path)
    encrypted = tmp_path / "encrypted.db"
    encrypt_database(plain, encrypted, WECHAT_LAYOUT, wechat_key)
    page1 = encrypted.read_bytes()[: WECHAT_LAYOUT.page_size]

    wrong = PageCipher(WECHAT_LAYOUT, bytes(reversed(wechat_key)))
    assert wrong.verify_page1(page1) is False


def test_tampered_page_raises(tmp_path, wechat_key):
    plain = _make_plain(tmp_path)
    encrypted = tmp_path / "encrypted.db"
    salt = encrypt_database(plain, encrypted, WECHAT_LAYOUT, wechat_key)
    pages = read_database_pages(encrypted, WECHAT_LAYOUT)
    tampered = bytearray(pages[1])
    tampered[10] ^= 0xFF

    cipher = PageCipher(WECHAT_LAYOUT, wechat_key)
    with pytest.raises(PageAuthError):
        cipher.decrypt_page(bytes(tampered), 2, salt)


def test_qqnt_requires_32_byte_key():
    with pytest.raises(ValueError):
        PageCipher(QQNT_LAYOUT, b"short")


def test_warm_derives_multiple_salts(monkeypatch, wechat_key):
    cipher = PageCipher(WECHAT_LAYOUT, wechat_key)
    salts = [bytes([i]) * 16 for i in range(4)]
    cipher.warm(salts)
    assert set(cipher._keys) == set(salts)
    # 预热后的结果必须与逐个派生一致
    for salt in salts:
        assert cipher.keys(salt) == derive_keys(WECHAT_LAYOUT, wechat_key, salt)


def test_hex_string_key_accepted():
    cipher = PageCipher(WECHAT_LAYOUT, (b"\x01" * 32).hex())
    assert cipher._secret == b"\x01" * 32
