# -*- coding: utf-8 -*-
"""微信语音 SILK 转 PCM / WAV

微信把语音以 SILK 编码存进 ``media_*.db`` 的 ``VoiceInfo.voice_data`` 字段，
数据库本身就是唯一的加密层，解出 BLOB 拿到的就是明文 SILK 数据。

微信的 SILK 和标准 SILK（由 Skype 定义）有两处差异：

1. 开头多一个 ``\\x02`` 字节
2. 结尾没有标准 SILK 的 ``\\xFF\\xFF`` 终止标记

数据区（``#!SILK_V3`` 之后）逐帧排列，每帧前面 2 字节小端整数是这一帧的
字节数（不含这 2 字节自身），每帧默认 20ms 音频。

本模块负责把微信格式还原成标准 SILK，再交给 SILK 解码器转成 PCM。
解码本身由 ``pilk`` 提供（Skype 官方 SILK SDK 的 Python 绑定），属于可选依赖，
没装时给出明确提示而不是静默失败。
"""

from __future__ import annotations

import os
import struct
import wave
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "WECHAT_SILK_MAGIC",
    "SILK_SAMPLE_RATE",
    "SILK_FRAME_MS",
    "SilkDecodeError",
    "SilkInfo",
    "parse_wechat_silk",
    "wechat_silk_to_standard",
    "count_frames",
    "decode_wechat_silk",
    "write_wav",
    "silk_to_wav",
    "pcm_duration_ms",
    "is_voice_blob",
]

# 微信语音 BLOB 的前缀：\x02 + "#!SILK_V3"
WECHAT_SILK_MAGIC = b"\x02#!SILK_V3"
_STD_MAGIC = b"#!SILK_V3"
_STD_TERMINATOR = b"\xff\xff"

# 微信语音固定 24000Hz、16bit 单声道
SILK_SAMPLE_RATE = 24000
SILK_FRAME_MS = 20
_SAMPLE_WIDTH = 2


class SilkDecodeError(RuntimeError):
    """SILK 解码失败"""


@dataclass(frozen=True)
class SilkInfo:
    """微信语音 BLOB 的解析结果"""

    frames: int
    payload_bytes: int
    duration_ms: int

    @property
    def duration(self) -> float:
        """时长，秒"""
        return self.duration_ms / 1000.0


def _looks_like_wechat(data: bytes) -> bool:
    return data.startswith(WECHAT_SILK_MAGIC)


def _looks_like_standard(data: bytes) -> bool:
    return data.startswith(_STD_MAGIC)


def parse_wechat_silk(data: bytes) -> list[bytes]:
    """把微信 SILK BLOB 拆成逐帧的原始数据

    同时兼容三种输入：微信格式（``\\x02#!SILK_V3``）、已经还原过的标准
    SILK（``#!SILK_V3``）、以及裸帧流。认不出格式抛出 :class:`SilkDecodeError`。
    """
    if not data:
        raise SilkDecodeError("语音数据为空")

    if _looks_like_wechat(data):
        rest = data[len(WECHAT_SILK_MAGIC):]
    elif _looks_like_standard(data):
        rest = data[len(_STD_MAGIC):]
    else:
        # 裸帧流，从第一个长度前缀开始
        rest = data

    frames: list[bytes] = []
    offset = 0
    total = len(rest)
    while offset + 2 <= total:
        size = struct.unpack_from("<H", rest, offset)[0]
        offset += 2
        if size == 0:
            break
        if offset + size > total:
            # 末帧被截断，丢弃而不是报错，微信偶尔写不完整
            break
        frames.append(rest[offset: offset + size])
        offset += size
    if not frames:
        raise SilkDecodeError(f"没有解析出任何帧 (输入 {len(data)} 字节)")
    return frames


def count_frames(data: bytes) -> SilkInfo:
    """只解析帧头，不解码，用来快速拿时长"""
    frames = parse_wechat_silk(data)
    payload = sum(len(f) for f in frames)
    return SilkInfo(
        frames=len(frames),
        payload_bytes=payload,
        duration_ms=len(frames) * SILK_FRAME_MS,
    )


def wechat_silk_to_standard(data: bytes) -> bytes:
    """还原成标准 SILK：去掉 ``\\x02``，补回 ``\\xFF\\xFF`` 终止标记"""
    frames = parse_wechat_silk(data)
    out = bytearray(_STD_MAGIC)
    for frame in frames:
        out += struct.pack("<H", len(frame))
        out += frame
    out += _STD_TERMINATOR
    return bytes(out)


def _import_pilk():
    try:
        import pilk  # type: ignore
    except ImportError as exc:  # pragma: no cover - 取决于运行环境
        raise SilkDecodeError(
            "缺少 SILK 解码依赖，请先安装: pip install pilk"
        ) from exc
    return pilk


def decode_wechat_silk(data: bytes, workdir: str | Path | None = None) -> bytes:
    """把微信语音 BLOB 解码成 16bit 单声道 PCM

    返回的字节流是裸 PCM（s16le, 24000Hz），可以直接写 wav 或喂给别处。
    """
    pilk = _import_pilk()
    standard = wechat_silk_to_standard(data)

    import tempfile

    with tempfile.TemporaryDirectory(dir=workdir) as tmp:
        silk_path = os.path.join(tmp, "in.silk")
        pcm_path = os.path.join(tmp, "out.pcm")
        Path(silk_path).write_bytes(standard)
        try:
            pilk.decode(silk_path, pcm_path)
        except Exception as exc:  # pylint: disable=broad-except
            raise SilkDecodeError(f"SILK 解码失败: {exc}") from exc
        if not os.path.exists(pcm_path):
            raise SilkDecodeError("SILK 解码没有产出 PCM 文件")
        return Path(pcm_path).read_bytes()


def write_wav(pcm: bytes, path: str | Path, sample_rate: int = SILK_SAMPLE_RATE) -> Path:
    """把裸 PCM 写成标准 wav 文件"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(_SAMPLE_WIDTH)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return target


def silk_to_wav(
    data: bytes,
    path: str | Path,
    sample_rate: int = SILK_SAMPLE_RATE,
    workdir: str | Path | None = None,
) -> Path:
    """一步到位：微信语音 BLOB 直接写成 wav"""
    pcm = decode_wechat_silk(data, workdir=workdir)
    return write_wav(pcm, path, sample_rate=sample_rate)


def pcm_duration_ms(pcm: bytes, sample_rate: int = SILK_SAMPLE_RATE) -> int:
    """由 PCM 长度反推时长，用于和解帧数得到的时长互相印证"""
    if sample_rate <= 0:
        return 0
    samples = len(pcm) // _SAMPLE_WIDTH
    return samples * 1000 // sample_rate


# 供外部判断 BLOB 是不是语音，不必先解库
def is_voice_blob(data: bytes) -> bool:
    """粗判：是否像微信语音"""
    return bool(data) and (
        _looks_like_wechat(data) or _looks_like_standard(data)
    )
