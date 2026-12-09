# -*- coding: utf-8 -*-
"""微信 SILK 语音格式与导出测试"""

from __future__ import annotations

import struct

import pytest

from im_forensics.wechat.media.silk_wav import (
    SILK_FRAME_MS,
    WECHAT_SILK_MAGIC,
    SilkDecodeError,
    count_frames,
    is_voice_blob,
    parse_wechat_silk,
    pcm_duration_ms,
    wechat_silk_to_standard,
)


def make_wechat_silk(frame_sizes=(20, 36, 24)) -> bytes:
    """构造一段微信 SILK：\\x02 + #!SILK_V3 + (长度, 数据)*"""
    out = bytearray(WECHAT_SILK_MAGIC)
    for i, size in enumerate(frame_sizes):
        payload = bytes([(i + 1) % 256]) * size
        out += struct.pack("<H", size)
        out += payload
    return bytes(out)


def test_magic_prefix():
    data = make_wechat_silk()
    assert data.startswith(b"\x02#!SILK_V3")
    assert is_voice_blob(data)


def test_parse_frames():
    frames = parse_wechat_silk(make_wechat_silk((20, 36, 24)))
    assert [len(f) for f in frames] == [20, 36, 24]


def test_parse_rejects_garbage():
    with pytest.raises(SilkDecodeError):
        parse_wechat_silk(b"\x00\x01\x02\x03")


def test_parse_rejects_empty():
    with pytest.raises(SilkDecodeError):
        parse_wechat_silk(b"")


def test_frame_count_and_duration():
    info = count_frames(make_wechat_silk((20, 36, 24)))
    assert info.frames == 3
    assert info.duration_ms == 3 * SILK_FRAME_MS
    assert info.payload_bytes == 80


def test_to_standard_roundtrip():
    """还原成标准 SILK 后，帧序列应当能被重新解析出来"""
    standard = wechat_silk_to_standard(make_wechat_silk((20, 36, 24)))
    assert standard.startswith(b"#!SILK_V3")
    assert standard.endswith(b"\xff\xff")
    assert not standard.startswith(b"\x02")
    frames = parse_wechat_silk(standard)
    assert [len(f) for f in frames] == [20, 36, 24]


def test_to_standard_idempotent():
    """已经是标准 SILK 的输入也能再走一遍还原"""
    standard = wechat_silk_to_standard(make_wechat_silk())
    again = wechat_silk_to_standard(standard)
    assert again == standard


def test_truncated_tail_is_dropped():
    """末帧被截断时丢弃残帧，不抛异常"""
    data = make_wechat_silk((20, 36, 24))
    truncated = data[:-5]
    frames = parse_wechat_silk(truncated)
    assert [len(f) for f in frames] == [20, 36]


def test_zero_length_frame_stops():
    data = make_wechat_silk((20,)) + struct.pack("<H", 0) + b"tail"
    frames = parse_wechat_silk(data)
    assert [len(f) for f in frames] == [20]


def test_pcm_duration():
    """24000Hz 下，256 个采样等于约 10.7ms"""
    assert pcm_duration_ms(b"\x00\x01" * 24000) == 1000
    assert pcm_duration_ms(b"") == 0


def test_not_voice_blob():
    assert not is_voice_blob(b"\xff\xd8\xff\xe0")  # JPEG
    assert not is_voice_blob(b"")
