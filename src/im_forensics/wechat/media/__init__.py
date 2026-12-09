# -*- coding: utf-8 -*-
"""微信本地富媒体导出 (图片 .dat / 语音 SILK)"""

from __future__ import annotations

from .dat_image import (
    DatImageKey,
    decrypt_dat,
    decrypt_dat_file,
    derive_image_key,
    derive_xor_key,
    extract_wxgf_hevc,
    find_sample_dat,
    guess_extension,
    resolve_image_key,
    scan_codes,
)
from .silk_wav import (
    SILK_FRAME_MS,
    SILK_SAMPLE_RATE,
    WECHAT_SILK_MAGIC,
    SilkDecodeError,
    SilkInfo,
    count_frames,
    decode_wechat_silk,
    is_voice_blob,
    parse_wechat_silk,
    pcm_duration_ms,
    silk_to_wav,
    wechat_silk_to_standard,
    write_wav,
)

__all__ = [
    "DatImageKey",
    "ImageExportService",
    "VoiceExportService",
    "decrypt_dat",
    "decrypt_dat_file",
    "derive_image_key",
    "derive_xor_key",
    "extract_wxgf_hevc",
    "find_sample_dat",
    "guess_extension",
    "resolve_image_key",
    "scan_codes",
    "SILK_FRAME_MS",
    "SILK_SAMPLE_RATE",
    "WECHAT_SILK_MAGIC",
    "SilkDecodeError",
    "SilkInfo",
    "count_frames",
    "decode_wechat_silk",
    "is_voice_blob",
    "parse_wechat_silk",
    "pcm_duration_ms",
    "silk_to_wav",
    "wechat_silk_to_standard",
    "write_wav",
]


def __getattr__(name: str):
    # 延迟导入，避免仅用 dat_image / silk_wav 时也加载 sqlite 相关的导出服务
    if name == "ImageExportService":
        from .image_export import ImageExportService

        return ImageExportService
    if name == "VoiceExportService":
        from .voice_export import VoiceExportService

        return VoiceExportService
    raise AttributeError(name)
