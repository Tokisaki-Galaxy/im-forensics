# -*- coding: utf-8 -*-
"""微信本地富媒体导出 (图片 .dat / 后续可扩展语音视频)"""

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

__all__ = [
    "DatImageKey",
    "ImageExportService",
    "decrypt_dat",
    "decrypt_dat_file",
    "derive_image_key",
    "derive_xor_key",
    "extract_wxgf_hevc",
    "find_sample_dat",
    "guess_extension",
    "resolve_image_key",
    "scan_codes",
]


def __getattr__(name: str):
    # 延迟导入，避免仅用 dat_image 时也加载 sqlite 相关的导出服务
    if name == "ImageExportService":
        from .image_export import ImageExportService

        return ImageExportService
    raise AttributeError(name)
