# -*- coding: utf-8 -*-
"""微信 4.x 本地 .dat 图片解密

微信 4.0 起，``msg/attach/<md5(wxid)>/<YYYY-MM>/Img/*.dat`` 不再使用 3.x 的全文件
单字节异或，而是 **AES-128-ECB 段 + 明文段 + 单字节异或段** 的三段结构：

    偏移 0..5    魔数 07 08 56 32 08 07
    偏移 6..9    AES 段明文长度 aes_len (LE uint32)
    偏移 10..13  异或段长度 xor_len (LE uint32)
    偏移 14      保留位 01
    偏移 15..  数据区 = AES 段 (长度抬到 16 对齐并带 PKCS7 填充)
                        + 中间明文段
                        + 异或段 (与 xor_key 逐字节异或)

密钥不落盘在显式配置里，而是由 kvcomm 目录下的
``key_<code>_*.statistic`` 文件名中的 ``code`` 与账号 wxid 派生：

    xor_key = code & 0xFF
    aes_key = md5(str(code) + wxid).hexdigest()[:16]   (ASCII 16 字节)

同一账号下所有 .dat 共用一把 aes_key。本模块提供格式解析、密钥派生与自动定位。
"""

from __future__ import annotations

import glob
import hashlib
import os
import re
import struct
from dataclasses import dataclass
from pathlib import Path

from Crypto.Cipher import AES

__all__ = [
    "DatImageKey",
    "IMAGE_MAGIC",
    "derive_image_key",
    "derive_xor_key",
    "decrypt_dat",
    "decrypt_dat_file",
    "default_kvcomm_dirs",
    "scan_codes",
    "resolve_image_key",
    "guess_extension",
    "extract_wxgf_hevc",
    "find_sample_dat",
]

IMAGE_MAGIC = b"\x07\x08\x56\x32\x08\x07"

_SIGNATURES = (
    (b"\xff\xd8\xff", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"GIF8", "gif"),
    (b"wxgf", "wxgf"),  # 微信自研动图/HEVC 容器
    (b"RIFF", "webp"),
    (b"BM", "bmp"),
)


@dataclass(frozen=True)
class DatImageKey:
    """一把可复用的图片密钥组合"""

    code: int
    wxid: str
    aes_key: bytes
    xor_key: int

    def describe(self) -> str:
        return f"code={self.code} xor=0x{self.xor_key:02x} aes={self.aes_key.decode('ascii', 'replace')}"


def guess_extension(data: bytes) -> str:
    """根据明文首字节判定图片扩展名"""
    for sig, ext in _SIGNATURES:
        if data.startswith(sig):
            return ext
    return "bin"


def derive_xor_key(last_two_bytes: bytes) -> int:
    """由 .dat 尾部两个字节反推异或密钥 (JPEG 尾标记 FFD9)"""
    if len(last_two_bytes) < 2:
        raise ValueError("样本过短")
    return last_two_bytes[-2] ^ 0xFF


def derive_image_key(code: int, wxid: str) -> DatImageKey:
    """按微信 4.x 规则由 code 与 wxid 派生完整密钥"""
    digest = hashlib.md5((str(code) + wxid).encode("utf-8")).hexdigest()
    return DatImageKey(
        code=code,
        wxid=wxid,
        aes_key=digest[:16].encode("ascii"),
        xor_key=code & 0xFF,
    )


def _unpad_pkcs7(data: bytes) -> bytes | None:
    if not data:
        return None
    pad = data[-1]
    if 1 <= pad <= AES.block_size and data[-pad:] == bytes([pad]) * pad:
        return data[:-pad]
    return None


def decrypt_dat(data: bytes, key: DatImageKey) -> tuple[bytes | None, str]:
    """解密单个 .dat 的内容

    返回 ``(明文, 扩展名)``；失败时返回 ``(None, 原因)``。
    未加密的图片、以及 3.x 的旧格式（整体单字节异或）会原样返回或明确报错。
    """
    if data[:6] != IMAGE_MAGIC:
        ext = guess_extension(data)
        if ext != "bin":
            return data, ext
        return None, "非 4.x .dat 魔数: " + data[:8].hex()

    if len(data) < 16:
        return None, "头部不完整"

    aes_len, xor_len = struct.unpack("<II", data[6:14])
    body = data[15:]
    aes_block_len = aes_len + AES.block_size
    if len(body) < aes_block_len + xor_len:
        return None, f"长度不足 (aes={aes_len} xor={xor_len} body={len(body)})"

    cipher = AES.new(key.aes_key, AES.MODE_ECB)
    head = _unpad_pkcs7(cipher.decrypt(body[:aes_block_len]))
    if head is None:
        return None, "AES 段 PKCS7 校验失败，密钥不匹配"

    middle_end = len(body) - xor_len
    middle = body[aes_block_len:middle_end]
    tail = bytes(b ^ key.xor_key for b in body[middle_end:])
    plain = head + middle + tail
    return plain, guess_extension(plain)


def decrypt_dat_file(path: str | Path, key: DatImageKey) -> tuple[bytes | None, str]:
    """解密磁盘上的单个 .dat 文件"""
    return decrypt_dat(Path(path).read_bytes(), key)


def default_kvcomm_dirs() -> list[Path]:
    """枚举微信 4.x 存放 key_<code>_*.statistic 的 kvcomm 目录"""
    dirs: list[Path] = []
    for env in ("APPDATA", "LOCALAPPDATA"):
        root = os.environ.get(env)
        if root:
            dirs.append(Path(root) / "Tencent" / "xwechat" / "net" / "kvcomm")
            dirs.append(Path(root) / "Tencent" / "xwechat" / "net_1" / "kvcomm")
            dirs.append(Path(root) / "Tencent" / "WeChat" / "xwechat" / "net" / "kvcomm")
            dirs.append(Path(root) / "Tencent" / "xwechat_files" / "app_data" / "net" / "kvcomm")
    seen: set[Path] = set()
    unique: list[Path] = []
    for d in dirs:
        if d not in seen and d.is_dir():
            seen.add(d)
            unique.append(d)
    return unique


_CODE_PATTERN = re.compile(r"^key_(\d+)_.+\.statistic$")


def scan_codes(kvcomm_dirs: list[Path] | None = None) -> list[int]:
    """收集 kvcomm 目录中出现过的 code"""
    dirs = kvcomm_dirs or default_kvcomm_dirs()
    codes: set[int] = set()
    for d in dirs:
        try:
            for name in os.listdir(d):
                m = _CODE_PATTERN.match(name)
                if m:
                    codes.add(int(m.group(1)))
        except OSError:
            continue
    return sorted(codes)


def resolve_image_key(
    sample_path: str | Path,
    wxid: str,
    kvcomm_dirs: list[Path] | None = None,
) -> DatImageKey:
    """用一张样本 .dat 自动确定账号的图片密钥

    先用尾部两字节反推 xor_key，再只保留 ``code & 0xFF`` 相符的 code 候选，
    最后用 AES 段能否解出合法图片做最终校验。
    """
    sample = Path(sample_path).read_bytes()
    if sample[:6] != IMAGE_MAGIC:
        raise ValueError(f"样本不是 4.x .dat: {sample_path}")

    xor_key = derive_xor_key(sample[-2:])
    codes = [c for c in scan_codes(kvcomm_dirs) if c & 0xFF == xor_key]
    if not codes:
        raise RuntimeError(
            f"kvcomm 中未找到与 xor_key=0x{xor_key:02x} 相符的 code，无法派生图片密钥"
        )

    for code in codes:
        key = derive_image_key(code, wxid)
        plain, ext = decrypt_dat(sample, key)
        if plain is not None and ext != "bin":
            return key
    raise RuntimeError(f"候选 code {codes} 均未通过样本校验")


def find_sample_dat(attach_dir: str | Path) -> Path | None:
    """在联系人的 attach 目录里随便找一张 .dat 作为密钥校验样本"""
    pattern = str(Path(attach_dir) / "*" / "Img" / "*_t.dat")
    hits = sorted(glob.glob(pattern))
    return Path(hits[0]) if hits else None


_HEVC_VPS = (b"\x00\x00\x00\x01\x40\x01", b"\x00\x00\x01\x40\x01")


def extract_wxgf_hevc(data: bytes) -> bytes | None:
    """从 wxgf 容器里剥出 HEVC 码流

    wxgf 头部是容器元信息与 ICC 色彩描述，真正的图像是紧随其后的 HEVC 静止帧
    （VPS/SPS/PPS + IDR）。定位到首个 VPS 起始码即可交给 ffmpeg 解码。
    """
    if not data.startswith(b"wxgf"):
        return None
    for marker in _HEVC_VPS:
        idx = data.find(marker)
        if idx >= 0:
            return data[idx:]
    return None
