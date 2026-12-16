"""Base DJI UI theme presets, warning-safe continuous recolor engine & live preview renderer."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Tuple

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


@dataclass(frozen=True)
class DjiPreset:
    id: str
    name: str
    accent_hex: str
    text_hex: str
    panel_hex: str
    summary: str


DJI_PRESETS: Dict[str, DjiPreset] = {
    "stock": DjiPreset(
        id="stock",
        name="Stock DJI",
        accent_hex="#FACC15",
        text_hex="#FFFFFF",
        panel_hex="#14161A",
        summary="100% factory DJI Goggles dark + yellow OEM UI (passthrough in RAM).",
    ),
    "cyber_cyan": DjiPreset(
        id="cyber_cyan",
        name="Cyber Cyan",
        accent_hex="#38BDF8",
        text_hex="#E0F2FE",
        panel_hex="#0B1324",
        summary="Electric cyan highlights, ice-white telemetry & deep slate glass.",
    ),
    "tactical_amber": DjiPreset(
        id="tactical_amber",
        name="Tactical Amber",
        accent_hex="#F59E0B",
        text_hex="#FEF3C7",
        panel_hex="#1C1308",
        summary="Fighter-HUD warm amber highlights & low-glare cockpit panels.",
    ),
    "rotor_green": DjiPreset(
        id="rotor_green",
        name="Rotor Green",
        accent_hex="#22C55E",
        text_hex="#DCFCE7",
        panel_hex="#071A0E",
        summary="Night-ops phosphor green highlights with crisp mint readouts.",
    ),
    "night_red": DjiPreset(
        id="night_red",
        name="Night Vision Red",
        accent_hex="#EF4444",
        text_hex="#FECACA",
        panel_hex="#180606",
        summary="Dark-adapted crimson UI designed to preserve night vision at the field.",
    ),
    "stealth_violet": DjiPreset(
        id="stealth_violet",
        name="Stealth Violet",
        accent_hex="#A855F7",
        text_hex="#F3E8FF",
        panel_hex="#130B24",
        summary="Ultraviolet accents over deep midnight translucent cards.",
    ),
    "custom": DjiPreset(
        id="custom",
        name="Custom Palette",
        accent_hex="#38BDF8",
        text_hex="#ECF2F8",
        panel_hex="#0E121C",
        summary="User-selected hex colors for highlights, text & translucent panels.",
    ),
}


def normalize_hex_color(value: str, fallback: str = "#38BDF8") -> str:
    m = _HEX_RE.match((value or "").strip())
    if not m:
        return fallback.upper()
    return f"#{m.group(1).upper()}"


def hex_to_rgb(value: str, fallback: Tuple[int, int, int] = (56, 189, 248)) -> Tuple[int, int, int]:
    m = _HEX_RE.match((value or "").strip())
    if not m:
        return fallback
    h = m.group(1)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def preset_for(preset_id: str) -> DjiPreset:
    return DJI_PRESETS.get((preset_id or "").strip().lower(), DJI_PRESETS["stock"])


def effective_colors(prefs) -> Tuple[Tuple[int, int, int], Tuple[int, int, int], Tuple[int, int, int]]:
    pid = (getattr(prefs, "preset", "stock") or "stock").lower()
    p = preset_for(pid)
    if pid == "custom":
        return (
            hex_to_rgb(getattr(prefs, "accent_hex", p.accent_hex)),
            hex_to_rgb(getattr(prefs, "text_hex", p.text_hex)),
            hex_to_rgb(getattr(prefs, "panel_hex", p.panel_hex)),
        )
    return hex_to_rgb(p.accent_hex), hex_to_rgb(p.text_hex), hex_to_rgb(p.panel_hex)


def format_runtime_conf(prefs, remote_font_path: str = "", plugin_enabled: bool = True) -> str:
    """Render ``/data/local/tmp/opendj_dji_theme.conf`` consumed in RAM by ``hook_dji_theme.so``."""
    pid = (getattr(prefs, "preset", "stock") or "stock").lower()
    if pid not in DJI_PRESETS:
        pid = "stock"
    acc, txt, pnl = effective_colors(prefs)
    font_id = (getattr(prefs, "font", "stock") or "stock").strip()
    fpath = remote_font_path if (font_id.lower() != "stock" and remote_font_path) else ""
    active = bool(
        plugin_enabled
        and getattr(prefs, "enabled", True)
        and (pid != "stock" or bool(fpath))
    )
    tint = max(0, min(100, int(getattr(prefs, "tint_strength", 75))))
    warnings = 1 if getattr(prefs, "preserve_warnings", True) else 0
    return (
        f"ENABLED={1 if active else 0}\n"
        f"PRESET={pid}\n"
        f"ACCENT=#{acc[0]:02X}{acc[1]:02X}{acc[2]:02X}\n"
        f"TEXT=#{txt[0]:02X}{txt[1]:02X}{txt[2]:02X}\n"
        f"PANEL=#{pnl[0]:02X}{pnl[1]:02X}{pnl[2]:02X}\n"
        f"TINT={tint}\n"
        f"WARNINGS={warnings}\n"
        f"FONT_ID={font_id}\n"
        f"FONT_PATH={fpath}\n"
    )


def is_warning_pixel(r: int, g: int, b: int) -> bool:
    """Exact Python mirror of ``odj_dji_is_warning_pixel`` in ``dji_theme_engine.h``."""
    if r >= 150 and r > g + 55 and r > b + 55:
        return True
    if r >= 160 and 95 <= g <= 180 and b < 85 and (r - b) >= 90 and (r - g) >= 50:
        return True
    return False


# --- Recolor engine: exact integer mirror of 0.4's goggles/src/dji_theme_engine.h (v0.4.x tags) --
#
# The mapping is a projection (see the C header for the reasoning): brightness V = max(r, g, b)
# is never raised, chroma is clamped between the neutral tint and the accent, hue depends on
# (V, chroma) only and V is limited to the text / accent brightness. Applying it twice gives the
# same bytes as applying it once, and neighbouring input colours give neighbouring output colours.

_HUE_N = 1536          # ODJ_DJI_HUE_N: 6 sectors of 256 steps
_TONE_V_LO = 88        # ODJ_DJI_TONE_V_LO
_TONE_V_SPAN = 64      # ODJ_DJI_TONE_V_SPAN
_PROJECT_STEPS = 255   # ODJ_DJI_PROJECT_STEPS


def _sat16(c: Tuple[int, int, int]) -> int:
    mx, mn = max(c), min(c)
    if mx == 0:
        return 0
    return min(65535, ((mx - mn) << 16) // mx)


def _hue1536(c: Tuple[int, int, int]) -> int:
    r, g, b = c
    mx, mn = max(c), min(c)
    ch = mx - mn
    if ch == 0:
        return -1
    half = ch >> 1
    if mx == r and mn == b:
        h = ((g - mn) * 256 + half) // ch
    elif mx == g and mn == b:
        h = 256 + ((mx - r) * 256 + half) // ch
    elif mx == g and mn == r:
        h = 512 + ((b - mn) * 256 + half) // ch
    elif mx == b and mn == r:
        h = 768 + ((mx - g) * 256 + half) // ch
    elif mx == b and mn == g:
        h = 1024 + ((r - mn) * 256 + half) // ch
    else:
        h = 1280 + ((mx - b) * 256 + half) // ch
    return h % _HUE_N


def _hue_lerp(h0: int, h1: int, w16: int) -> int:
    d = (h1 + _HUE_N - h0) % _HUE_N
    if d >= _HUE_N // 2:
        step = ((_HUE_N - d) * w16 + 32768) >> 16
        return (h0 + _HUE_N - step) % _HUE_N
    return (h0 + ((d * w16 + 32768) >> 16)) % _HUE_N


class _ToneAxis:
    """Per-theme tables (``odj_dji_axis_t``)."""

    __slots__ = ("s_hi", "h_acc", "v_acc", "s_lo", "h_tint", "v_cap", "keep_warn")

    def __init__(self, prefs) -> None:
        acc, txt, pnl = effective_colors(prefs)
        k = max(0, min(100, int(getattr(prefs, "tint_strength", 75))))
        self.keep_warn = bool(getattr(prefs, "preserve_warnings", True))
        self.s_hi = _sat16(acc)
        self.v_acc = max(acc)
        v_text = max(txt)
        s_cap = (self.s_hi * 3) // 4
        s_text = _sat16(txt)
        s_panel = (_sat16(pnl) * k) // 100

        h_acc, h_text, h_panel = _hue1536(acc), _hue1536(txt), _hue1536(pnl)
        if s_panel == 0:
            h_panel = -1
        if h_panel < 0:
            h_panel = h_text
        if h_text < 0:
            h_text = h_panel
        if h_text < 0:
            h_text = 0 if h_acc < 0 else h_acc
            h_panel = h_text
        if h_acc < 0:
            h_acc = h_text
        self.h_acc = h_acc
        gap = (h_text + _HUE_N - h_panel) % _HUE_N
        if gap > _HUE_N // 2:
            gap = _HUE_N - gap

        self.s_lo = []
        self.h_tint = []
        self.v_cap = []
        for v in range(256):
            t16 = 0
            if v > _TONE_V_LO:
                t16 = min(65536, ((v - _TONE_V_LO) << 16) // _TONE_V_SPAN)
            w = (((t16 * t16) >> 16) * (3 * 65536 - 2 * t16)) >> 16
            sat = (s_panel * (65536 - w) + s_text * w) >> 16
            bump = (4 * w * (65536 - w)) >> 16
            sat = (sat * (65536 - (bump * gap) // (_HUE_N // 2))) >> 16
            self.s_lo.append(min(sat, s_cap))
            self.h_tint.append(_hue_lerp(h_panel, h_text, w))
            self.v_cap.append(255 - (((255 - v_text) * w) >> 16))


def _build_px(v: int, c: int, hue: int) -> Tuple[int, int, int]:
    sector, f = hue >> 8, hue & 255
    low = v - c
    mid = low + (((c * (256 - f) + 128) >> 8) if (sector & 1) else ((c * f + 128) >> 8))
    if sector == 0:
        return v, mid, low
    if sector == 1:
        return mid, v, low
    if sector == 2:
        return low, v, mid
    if sector == 3:
        return low, mid, v
    if sector == 4:
        return mid, low, v
    return v, low, mid


def _project_px(ax: _ToneAxis, r: int, g: int, b: int, a: int) -> Tuple[int, int, int]:
    """``odj_dji_project_px``: channels premultiplied by ``a`` (``a == 255``: straight colour)."""
    step = 0
    while True:
        v = max(r, g, b)
        c = v - min(r, g, b)
        vs = v if a == 255 else min(255, (v * 255 + (a >> 1)) // a)
        lo = (v * ax.s_lo[vs] + 32768) >> 16
        hi = (v * ax.s_hi + 32768) >> 16
        if hi < lo:
            hi = lo
        c = lo if c < lo else (hi if c > hi else c)
        if c <= lo:
            lam = 0
        elif c >= hi:
            lam = 65536
        else:
            lam = ((c - lo) << 16) // (hi - lo)
        hue = _hue_lerp(ax.h_tint[vs], ax.h_acc, lam)
        cap = (ax.v_cap[vs] * (65536 - lam) + ax.v_acc * lam + 32768) >> 16
        if a != 255:
            cap = (cap * a + 127) // 255
        if v <= cap or step >= _PROJECT_STEPS:
            return _build_px(v, c, hue)
        c = (c * cap + (v >> 1)) // v
        r, g, b = _build_px(cap, c, hue)
        step += 1


def is_warning_pixel_premul(r: int, g: int, b: int, a: int) -> bool:
    """Exact Python mirror of ``odj_dji_is_warning_premul`` (alert test on a premultiplied pixel)."""
    if r * 255 >= 150 * a and (r - g - 1) * 255 > 55 * a and (r - b - 1) * 255 > 55 * a:
        return True
    if (r * 255 >= 160 * a and 95 * a <= g * 255 <= 180 * a and b * 255 < 85 * a
            and (r - b - 1) * 255 >= 90 * a and (r - g - 1) * 255 >= 50 * a):
        return True
    return False


def recolor_rgba_bytes(raw_rgba: bytes, prefs, premultiplied: bool = False) -> bytes:
    """Apply the warning-safe DJI Base UI recolor pass to an RGBA buffer.

    Bit-exact mirror of the goggles engine: ``odj_dji_recolor_pixels_rgba`` for straight alpha
    (the default, as used by the PC preview) and the per-pixel path of
    ``odj_dji_recolor_pixels_bgra_premul`` with ``premultiplied=True`` (channel order RGBA here).
    Fully transparent pixels are camera video and are never touched.
    """
    pid = (getattr(prefs, "preset", "stock") or "stock").lower()
    if not getattr(prefs, "enabled", True) or pid == "stock":
        return raw_rgba

    ax = _ToneAxis(prefs)
    keep_warn = ax.keep_warn
    buf = bytearray(raw_rgba)
    seen: Dict[Tuple[int, int, int, int], Tuple[int, int, int]] = {}
    for off in range(0, len(buf) - 3, 4):
        a = buf[off + 3]
        if a == 0:
            continue
        r = buf[off]
        g = buf[off + 1]
        b = buf[off + 2]
        pa = a if premultiplied else 255
        key = (r, g, b, pa)
        out = seen.get(key)
        if out is None:
            if keep_warn and (is_warning_pixel(r, g, b) if pa == 255
                              else is_warning_pixel_premul(r, g, b, pa)):
                out = (r, g, b)
            else:
                out = _project_px(ax, r, g, b, pa)
            seen[key] = out
        buf[off] = out[0]
        buf[off + 1] = out[1]
        buf[off + 2] = out[2]
    return bytes(buf)


def _render_preview_qt(
    prefs,
    font_path: Optional[Path],
    w: int,
    h: int,
) -> bytes:
    """High-resolution Qt + FreeType renderer for OEM 3-column DJI Settings -> Display UI."""
    import os

    from PySide6.QtCore import QBuffer, QIODevice, QPoint, QRect, Qt
    from PySide6.QtGui import (
        QColor,
        QFont,
        QFontDatabase,
        QGuiApplication,
        QImage,
        QLinearGradient,
        QPainter,
        QPen,
        QPolygon,
    )
    from PySide6.QtWidgets import QApplication

    if QGuiApplication.instance() is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        QApplication([])

    # 1. Hardware VIDEO0 plane: natural FPV camera scene (never touched!)
    video0 = QImage(w, h, QImage.Format_RGBA8888)
    hy = int(h * 0.52)
    vp = QPainter(video0)
    vp.setRenderHint(QPainter.Antialiasing, True)

    sky = QLinearGradient(0, 0, 0, hy)
    sky.setColorAt(0.0, QColor(24, 52, 98))
    sky.setColorAt(1.0, QColor(72, 122, 180))
    vp.fillRect(0, 0, w, hy, sky)

    ground = QLinearGradient(0, hy, 0, h)
    ground.setColorAt(0.0, QColor(48, 64, 54))
    ground.setColorAt(1.0, QColor(24, 34, 30))
    vp.fillRect(0, hy, w, h - hy, ground)

    ridge = QPolygon([
        QPoint(0, hy),
        QPoint(int(w * 0.14), hy - 26),
        QPoint(int(w * 0.28), hy - 8),
        QPoint(int(w * 0.44), hy - 38),
        QPoint(int(w * 0.58), hy - 14),
        QPoint(int(w * 0.76), hy - 30),
        QPoint(w, hy),
    ])
    vp.setPen(Qt.NoPen)
    vp.setBrush(QColor(32, 46, 58))
    vp.drawPolygon(ridge)
    vp.end()

    # 2. Load active TrueType/OpenType font via FreeType (QFontDatabase)
    family = ""
    loaded_font_id = -1
    if font_path is not None and Path(font_path).is_file():
        loaded_font_id = QFontDatabase.addApplicationFont(str(font_path))
        if loaded_font_id >= 0:
            fams = QFontDatabase.applicationFontFamilies(loaded_font_id)
            if fams:
                family = fams[0]

    def _mk_font(px: int, bold: bool = True) -> QFont:
        f = QFont(family) if family else QFont("DejaVu Sans")
        f.setPixelSize(max(9, int(px * h / 428)))
        f.setBold(bold)
        return f

    # 3. Draw OEM DJI Goggles 3 3-column Settings -> Display + Font flyout onto transparent OSD plane
    osd = QImage(w, h, QImage.Format_RGBA8888)
    osd.fill(QColor(0, 0, 0, 0))
    p = QPainter(osd)
    p.setRenderHint(QPainter.Antialiasing, False)
    p.setRenderHint(QPainter.TextAntialiasing, True)

    sx = w / 760.0
    sy = h / 428.0

    def _r(x0: float, y0: float, x1: float, y1: float) -> QRect:
        return QRect(int(x0 * sx), int(y0 * sy), max(2, int((x1 - x0) * sx)), max(2, int((y1 - y0) * sy)))

    f_title = _mk_font(15, True)
    f_body = _mk_font(13, False)
    f_small = _mk_font(11, True)

    dji_yellow = QColor(250, 204, 21, 255)   # OEM DJI #FACC15 accent
    dji_card = QColor(20, 22, 26, 236)
    dji_active = QColor(28, 30, 36, 248)

    # Column 1: OEM DJI left navigation rail (Status, Album, Transmission, Settings [active], More)
    p.setPen(Qt.NoPen)
    p.setBrush(dji_card)
    p.drawRoundedRect(_r(24, 24, 110, 384), 4, 4)
    nav_items = ["Status", "Album", "Transm.", "Settings", "More"]
    p.setFont(f_small)
    for idx, nav in enumerate(nav_items):
        ny = 32 + idx * 68
        if nav == "Settings":
            p.setPen(Qt.NoPen)
            p.setBrush(dji_active)
            p.drawRect(_r(25, ny, 109, ny + 60))
            p.setPen(dji_yellow)
        else:
            p.setPen(QColor(212, 216, 222, 255))
        p.drawText(_r(26, ny + 18, 108, ny + 54), Qt.AlignCenter, nav)

    # Column 2: OEM DJI "Display" panel (DuThemedControlsLevel3Menu)
    p.setPen(Qt.NoPen)
    p.setBrush(dji_card)
    p.drawRoundedRect(_r(118, 24, 396, 384), 4, 4)
    p.setFont(f_title)
    p.setPen(QColor(246, 248, 250, 255))
    p.drawText(_r(124, 28, 390, 62), Qt.AlignCenter, "Display")
    p.setPen(QPen(QColor(255, 255, 255, 28), 1))
    p.drawLine(int(122 * sx), int(64 * sy), int(392 * sx), int(64 * sy))

    preset_lbl = preset_for(getattr(prefs, "preset", "stock")).name
    disp_rows = [
        ("Brightness", "4 ↕", False),
        ("Air Unit Scaling", "100% ↕", False),
        ("FC", "Betaflight ↕", False),
        ("Font", "Default ↕", True),
        ("UI Theme", f"{preset_lbl} ↕", False),
        ("UI Font", f"{getattr(prefs, 'font', 'stock')} ↕", False),
        ("Resolution", "HD ↕", False),
    ]
    p.setFont(f_body)
    ry = 70
    for label, val, selected in disp_rows:
        if selected:
            p.setPen(Qt.NoPen)
            p.setBrush(dji_active)
            p.drawRect(_r(120, ry, 394, ry + 41))
        p.setPen(dji_yellow if selected else QColor(232, 236, 240, 255))
        p.drawText(_r(132, ry, 268, ry + 41), Qt.AlignVCenter | Qt.AlignLeft, label)
        p.setPen(QColor(244, 246, 248, 255))
        p.drawText(_r(250, ry, 384, ry + 41), Qt.AlignVCenter | Qt.AlignRight, val)
        ry += 44

    # Column 3: OEM DJI SelectorList flyout with #FACC15 yellow selection ring
    p.setPen(Qt.NoPen)
    p.setBrush(dji_card)
    p.drawRoundedRect(_r(404, 24, 496, 384), 4, 4)
    flyout_opts = ["Default", "Blinder", "Clash", "Conthrax", "DJI", "Nexus", "Sphere"]
    fy = 36
    for opt in flyout_opts:
        if opt == "Nexus":
            p.setBrush(dji_active)
            p.setPen(QPen(dji_yellow, max(2, int(2 * sx))))
            p.drawRoundedRect(_r(406, fy, 494, fy + 44), 3, 3)
            p.setPen(QColor(250, 250, 252, 255))
        elif opt == "Default":
            p.setPen(dji_yellow)
        else:
            p.setPen(QColor(224, 228, 234, 255))
        p.drawText(_r(408, fy, 492, fy + 44), Qt.AlignCenter, opt)
        fy += 48

    # Right-side OSD glyph & flight-critical RED/AMBER warning verification area
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(18, 20, 24, 212))
    p.drawRoundedRect(_r(512, 24, 738, 128), 5, 5)
    p.setFont(f_small)
    p.setPen(QColor(240, 244, 248, 255))
    p.drawText(_r(524, 30, 728, 54), Qt.AlignVCenter | Qt.AlignLeft, "BTFL / Nexus / Day")
    p.setFont(f_title)
    p.drawText(_r(524, 58, 728, 90), Qt.AlignVCenter | Qt.AlignLeft, "0123456789 ABCDEF")
    p.setFont(f_small)
    p.drawText(_r(524, 92, 728, 118), Qt.AlignVCenter | Qt.AlignLeft, "ALT 142m   SPD 68 km/h")

    # Bottom-right Flight-Critical RED & AMBER warning alerts (stay RED/AMBER when Keep Warnings is ON!)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(20, 22, 28, 224))
    p.drawRoundedRect(_r(512, 344, 738, 384), 5, 5)
    p.setBrush(QColor(228, 38, 38, 252))
    p.drawRoundedRect(_r(518, 349, 616, 379), 4, 4)
    p.setPen(QColor(255, 245, 245, 255))
    p.drawText(_r(518, 349, 616, 379), Qt.AlignCenter, "LOW 13.8V")
    p.setBrush(QColor(234, 152, 16, 250))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(_r(622, 349, 732, 379), 4, 4)
    p.setPen(QColor(24, 18, 8, 255))
    p.drawText(_r(622, 349, 732, 379), Qt.AlignCenter, "RC LINK WARN")
    p.end()

    if loaded_font_id >= 0:
        QFontDatabase.removeApplicationFont(loaded_font_id)

    # 4. Run the EXACT warning-safe recolor pass of the goggles hook on the OSD plane ONLY!
    bpl = osd.bytesPerLine()
    ptr = osd.constBits()
    raw_bytes = bytes(ptr)
    if bpl == w * 4:
        tight_rgba = raw_bytes[: w * h * 4]
    else:
        tight_rgba = b"".join(raw_bytes[y * bpl : y * bpl + w * 4] for y in range(h))

    recolored = recolor_rgba_bytes(tight_rgba, prefs)
    themed_osd = QImage(recolored, w, h, w * 4, QImage.Format_RGBA8888)

    # 5. Composite themed OSD over untouched VIDEO0 drone camera feed
    comp = QPainter(video0)
    comp.drawImage(0, 0, themed_osd)
    comp.end()

    qbuf = QBuffer()
    qbuf.open(QIODevice.WriteOnly)
    video0.save(qbuf, "PNG")
    return bytes(qbuf.data())


def _render_preview_pure_python(prefs, w: int, h: int) -> bytes:
    """Zero-dependency pure-Python OEM 3-column Settings -> Display preview."""
    from ..osd.canvas import Canvas
    from ..osd.stockfont import stock_font
    from ..osd.text import TextRenderer

    video0 = Canvas(w, h, (24, 52, 98, 255))
    hy = h // 2
    for y in range(hy):
        t = y / max(1, hy)
        video0.fill_rect(0, y, w, 1, (int(24 + 48 * t), int(52 + 70 * t), int(98 + 82 * t), 255))
    for y in range(hy, h):
        t = (y - hy) / max(1, h - hy)
        video0.fill_rect(0, y, w, 1, (int(48 - 22 * t), int(64 - 28 * t), int(54 - 24 * t), 255))

    tr = TextRenderer(stock_font(), scale=1 if h < 300 else 2)
    lh = tr.line_height
    osd = Canvas(w, h, (0, 0, 0, 0))

    card_bg = (20, 22, 26, 236)
    hdr_bg = (28, 30, 36, 248)
    dji_yel = (250, 204, 21, 255)
    red_warn = (228, 38, 38, 252)
    amb_warn = (234, 152, 16, 250)
    white_fg = (248, 250, 255, 255)
    dark_fg = (24, 18, 8, 255)

    # Left OEM Display menu card + yellow selection ring
    px0 = 10
    pw = max(80, int(w * 0.54))
    osd.fill_rect(px0, 8, pw, h - 16, card_bg)
    osd.fill_rect(px0, 8, pw, lh + 10, hdr_bg)
    tr.draw(osd, px0 + 8, 13, tr.fit("DISPLAY", pw - 16), white_fg, hdr_bg)

    rows = [("Brightness  4", False), ("FC  Betaflight", False), ("Font  Default", True), ("UI Theme", False)]
    ry = 18 + lh + 6
    for label, sel in rows:
        if ry + lh + 6 > h - 10:
            break
        if sel:
            osd.fill_rect(px0 + 3, ry, pw - 6, lh + 6, dji_yel)
            osd.fill_rect(px0 + 5, ry + 2, pw - 10, lh + 2, hdr_bg)
        fg = dji_yel if sel else white_fg
        bg = hdr_bg if sel else card_bg
        tr.draw(osd, px0 + 8, ry + 3, tr.fit(label, pw - 16), fg, bg)
        ry += lh + 8

    # Bottom-right RED & AMBER flight warnings (stay red/amber when Keep Warnings is ON!)
    wy = max(lh + 20, h - (lh + 12))
    rw = tr.measure("13.8V") + 8
    aw = tr.measure("LINK") + 8
    wx = max(px0 + pw + 6, w - (rw + aw + 18))
    osd.fill_rect(wx, wy, rw + aw + 10, lh + 8, card_bg)
    osd.fill_rect(wx + 2, wy + 2, rw, lh + 4, red_warn)
    tr.draw(osd, wx + 6, wy + 4, "13.8V", white_fg, red_warn)
    osd.fill_rect(wx + 4 + rw, wy + 2, aw, lh + 4, amb_warn)
    tr.draw(osd, wx + 8 + rw, wy + 4, "LINK", dark_fg, amb_warn)

    recolored = Canvas.from_rgba(w, h, recolor_rgba_bytes(bytes(osd.buf), prefs))
    video0.blit_over(recolored, 0, 0)
    return video0.to_png()


def render_dji_ui_preview(
    prefs,
    font_path: Optional[Path] = None,
    size: Tuple[int, int] = (760, 428),
) -> bytes:
    """Render a realistic Base DJI UI HUD over an untouched VIDEO0 camera feed as PNG bytes."""
    w, h = size
    try:
        return _render_preview_qt(prefs, font_path, w, h)
    except Exception:  # noqa: BLE001
        return _render_preview_pure_python(prefs, w, h)
