# -*- coding: utf-8 -*-
"""SQLCipher 4 WAL 帧解密与回放

微信运行中，最近的改动常常还留在 ``-wal`` 里没有 checkpoint 回主库。
本模块把 WAL 里的加密帧逐页解密，按 SQLite WAL 语义回放到已经解密的明文库里，
从而拿到"当前这一刻"的完整数据。

注意：只对副本使用。当前样本里 30 个库的 WAL 均为上一世代残留帧，缺少真实待回放
数据，逐页 HMAC 校验这一环尚未在有效帧上验证过。

页面布局（与主库一致）::

    非 1 号页: [密文 4016][IV 16][HMAC 64]
    1 号页   : [密文 4016][IV 16][HMAC 64]   (WAL 里没有 salt 前缀，salt 在 WAL 头)
    HMAC 覆盖 页前 4032 字节 + uint32_le(pgno)
"""

from __future__ import annotations

import hashlib
import hmac
import struct
from pathlib import Path

from Crypto.Cipher import AES

WAL_MAGIC = (0x377F0682, 0x377F0683)
PAGE_SZ = 4096
IV_SZ = 16
HMAC_SZ = 64
RESERVE = 80


def _derive_keys(passphrase: bytes, salt: bytes) -> tuple[bytes, bytes]:
    """由 passphrase 与库 salt 派生 (加密密钥, MAC 密钥)"""
    raw = hashlib.pbkdf2_hmac("sha512", passphrase, salt, 256000, 32)
    mac_salt = bytes(b ^ 0x3A for b in salt)
    mac_key = hashlib.pbkdf2_hmac("sha512", raw, mac_salt, 2, 32)
    return raw, mac_key


def _decrypt_wal_page(page: bytes, enc_key: bytes, mac_key: bytes, pgno: int) -> bytes:
    """解密 WAL 中的一页并校验 HMAC，返回 4096 字节明文"""
    if len(page) != PAGE_SZ:
        raise ValueError("页面长度异常")
    iv = page[PAGE_SZ - RESERVE:PAGE_SZ - RESERVE + IV_SZ]
    stored = page[PAGE_SZ - HMAC_SZ:]
    mac_data = page[: PAGE_SZ - RESERVE + IV_SZ] + struct.pack("<I", pgno)
    calc = hmac.new(mac_key, mac_data, hashlib.sha512).digest()
    if not hmac.compare_digest(calc, stored):
        raise ValueError(f"第 {pgno} 页 HMAC 校验失败")

    cipher = AES.new(enc_key, AES.MODE_CBC, iv)
    plain = cipher.decrypt(page[: PAGE_SZ - RESERVE])
    # 明文页的数据区是 4016 字节（1 号页的库头也在这 4016 字节里），
    # 保留区（IV+HMAC）在明文库里是零填充
    return plain + b"\x00" * RESERVE


def apply_wal(db_path: str | Path, wal_path: str | Path, passphrase: bytes) -> dict:
    """把 WAL 回放到已解密的明文库，返回统计信息"""
    db_path = Path(db_path)
    wal_path = Path(wal_path)
    db = bytearray(db_path.read_bytes())
    wal = wal_path.read_bytes()

    if len(wal) < 32:
        return {"frames": 0, "applied": 0, "truncated_to": len(db) // PAGE_SZ, "note": "WAL 为空"}

    magic, version, page_size, ckpt_seq, salt1, salt2, ck1, ck2 = struct.unpack(">8I", wal[:32])
    if magic not in WAL_MAGIC:
        raise ValueError(f"WAL 魔数异常: {magic:08x}")
    if page_size != PAGE_SZ:
        raise ValueError(f"WAL 页大小 {page_size} 与预期不符")

    salt = bytes(db[:16])
    enc_key, mac_key = _derive_keys(passphrase, salt)

    frame_sz = 24 + page_size
    offset = 32
    applied = 0
    frames = 0
    commit_pages = None
    bad = 0
    skipped = 0
    while offset + frame_sz <= len(wal):
        header = wal[offset:offset + 24]
        pgno, dbsize, f_salt1, f_salt2, f_ck1, f_ck2 = struct.unpack(">6I", header)
        # WAL 被重置后，头部 salt 会换新，旧世代残留的帧直接跳过
        if f_salt1 != salt1 or f_salt2 != salt2:
            skipped += 1
            offset += frame_sz
            continue
        page = wal[offset + 24:offset + frame_sz]
        frames += 1
        try:
            plain = _decrypt_wal_page(page, enc_key, mac_key, pgno)
        except ValueError:
            bad += 1
        else:
            start = (pgno - 1) * PAGE_SZ
            if start + PAGE_SZ > len(db):
                db.extend(b"\x00" * (start + PAGE_SZ - len(db)))
            db[start:start + PAGE_SZ] = plain
            applied += 1
        if dbsize:
            commit_pages = dbsize
        offset += frame_sz

    if commit_pages:
        db = db[: commit_pages * PAGE_SZ]

    db_path.write_bytes(bytes(db))
    return {
        "frames": frames,
        "applied": applied,
        "bad_frames": bad,
        "skipped_frames": skipped,
        "truncated_to": len(db) // PAGE_SZ,
        "page_size": page_size,
        "checkpoint_seq": ckpt_seq,
    }
