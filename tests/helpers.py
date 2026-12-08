# -*- coding: utf-8 -*-
"""测试用的独立加密写出器。

这里按 SQLCipher 物理格式从零实现加密（与生产代码的解密逻辑相互独立），
用它生成可用于测试的合成数据库与 WAL 文件。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
import struct
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from im_forensics.db.layout import PageLayout

_MAC = {"sha1": hashlib.sha1, "sha256": hashlib.sha256, "sha512": hashlib.sha512}


def derive_keys(layout: PageLayout, secret: bytes, salt: bytes) -> tuple[bytes, bytes]:
    if layout.raw_key:
        enc_key = secret
    else:
        enc_key = hashlib.pbkdf2_hmac(
            "sha512", secret, salt, layout.kdf_iterations, 32
        )
    mac_key = hashlib.pbkdf2_hmac(
        "sha512", enc_key, bytes(b ^ 0x3A for b in salt), 2, 32
    )
    return enc_key, mac_key


def encrypt_page(
    page: bytes,
    page_number: int,
    layout: PageLayout,
    secret: bytes,
    salt: bytes,
    iv: bytes | None = None,
    skip_salt_prefix: bool = True,
) -> bytes:
    """把一页明文加密成磁盘上的物理页。"""
    if len(page) != layout.page_size:
        raise ValueError("页长度必须等于 page_size")
    enc_key, mac_key = derive_keys(layout, secret, salt)
    iv = iv or os.urandom(layout.iv_size)
    skip = layout.salt_size if (page_number == 1 and skip_salt_prefix) else 0
    body = page[skip : layout.page_size - layout.reserve_size]
    encrypted = (
        Cipher(algorithms.AES(enc_key), modes.CBC(iv)).encryptor().update(body)
    )
    covered = encrypted + iv
    digest = hmac.new(
        mac_key, covered + struct.pack("<I", page_number), _MAC[layout.mac_algorithm]
    ).digest()[: layout.mac_size]
    prefix = salt if (page_number == 1 and skip_salt_prefix) else b""
    out = prefix + encrypted + iv + digest
    return out + b"\x00" * (layout.page_size - len(out))


def encrypt_database(
    plain_path: str | Path,
    out_path: str | Path,
    layout: PageLayout,
    secret: bytes,
    salt: bytes | None = None,
) -> bytes:
    """把明文 SQLite 文件加密成目标格式，返回使用的 salt。"""
    plain = Path(plain_path).read_bytes()
    if len(plain) % layout.page_size != 0:
        raise ValueError("明文库大小必须是页大小整数倍")
    salt = salt or os.urandom(layout.salt_size)
    chunks = [b"\x00" * layout.header_size]
    pages = len(plain) // layout.page_size
    for page_number in range(1, pages + 1):
        page = plain[(page_number - 1) * layout.page_size : page_number * layout.page_size]
        chunks.append(encrypt_page(page, page_number, layout, secret, salt))
    Path(out_path).write_bytes(b"".join(chunks))
    return salt


def read_database_pages(path: str | Path, layout: PageLayout) -> list[bytes]:
    """读出物理文件的每一页（含私有头跳过）。"""
    raw = Path(path).read_bytes()
    body = raw[layout.header_size :]
    return [body[i : i + layout.page_size] for i in range(0, len(body), layout.page_size)]


def write_wal(
    out_path: str | Path,
    frames: list[tuple[int, int, bytes]],
    layout: PageLayout,
    db_salt: bytes,
    secret: bytes,
    wal_salt: tuple[int, int] = (1, 2),
    frame_salt: tuple[int, int] | None = None,
) -> None:
    """构造 WAL 文件。

    frames 为 ``(页号, 提交时的 db 页数, 明文页)``，页数非 0 表示这是一个提交帧。
    帧内页不带 salt 前缀，密钥派生仍使用主库 salt。
    """
    salt1, salt2 = wal_salt
    frame1, frame2 = frame_salt or wal_salt
    out = bytearray(
        struct.pack(">8I", 0x377F0682, 3007000, layout.page_size, 0, salt1, salt2, 0, 0)
    )
    for page_number, db_size, page in frames:
        encrypted = encrypt_page(
            page,
            page_number,
            layout,
            secret,
            db_salt,
            skip_salt_prefix=False,
        )
        out += struct.pack(">6I", page_number, db_size, frame1, frame2, 0, 0)
        out += encrypted
    Path(out_path).write_bytes(bytes(out))


def build_sqlite(path: str | Path, statements: list[str], reserve: int = 80) -> Path:
    """生成具有指定保留区的普通 SQLite 文件。

    SQLCipher 的加密页尾部保留区（微信 80，QQ 实际 48）会占用页面空间，
    为了让测试数据与真实库一致，这里先把库头 byte 20 改成目标保留区并
    VACUUM，再写入数据。VACUUM 放在写入之前，避免改变显式指定的 rowid。
    """
    target = Path(path)
    ddl = [s for s in statements if s.lstrip().upper().startswith(("CREATE", "PRAGMA"))]
    dml = [s for s in statements if s not in ddl]

    conn = sqlite3.connect(str(target))
    try:
        conn.execute("PRAGMA page_size=4096")
        for statement in ddl:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()

    if reserve:
        raw = bytearray(target.read_bytes())
        if len(raw) >= 100 and raw[20] != reserve:
            raw[20] = reserve
            target.write_bytes(bytes(raw))
        conn = sqlite3.connect(str(target))
        try:
            conn.execute("VACUUM")
            conn.commit()
        finally:
            conn.close()

    conn = sqlite3.connect(str(target))
    try:
        for statement in dml:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()
    return target
