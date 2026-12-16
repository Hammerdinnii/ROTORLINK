"""Safe RAM-only Base DJI UI Color & Font customization engine for ROTORLINK."""
from .fonts import BUILTIN_DJI_FONTS, DjiFontInfo, DjiFontStore, validate_sfnt_bytes, validate_sfnt_file
from .presets import (
    DJI_PRESETS,
    DjiPreset,
    format_runtime_conf,
    normalize_hex_color,
    preset_for,
    recolor_rgba_bytes,
    render_dji_ui_preview,
)

__all__ = [
    "BUILTIN_DJI_FONTS",
    "DJI_PRESETS",
    "DjiFontInfo",
    "DjiFontStore",
    "DjiPreset",
    "format_runtime_conf",
    "normalize_hex_color",
    "preset_for",
    "recolor_rgba_bytes",
    "render_dji_ui_preview",
    "validate_sfnt_bytes",
    "validate_sfnt_file",
]
