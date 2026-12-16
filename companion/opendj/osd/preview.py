"""Pictures for people at a PC: font specimens and menu snapshots.

These are what the GUI's font manager, ``opendj fonts preview``,
``opendj menu preview`` and the dashboard show. They use the same renderer the
goggles get, so a preview shows exactly what the goggles will show.
"""
from __future__ import annotations

from typing import Iterable, Optional, Sequence

from .canvas import Canvas
from .fontpack import Font
from .surface import ImageSurface, OverlayHub
from .text import TextRenderer
from .theme import MenuTheme, theme_for

SAMPLE = (
    "ROTORLINK  0123456789",
    "ABCDEFGHIJKLM NOPQRSTUVWXYZ",
    "abcdefghijklm nopqrstuvwxyz",
    "98 fps  45.0 Mb  12 ms  ▲▼◀▶ ✓",
)


def font_specimen(font: Font, text_px: int = 36, lines: Sequence[str] = SAMPLE,
                  theme: Optional[MenuTheme] = None, pad: int = 16) -> Canvas:
    """``lines`` drawn in ``font`` (stock fallback for missing glyphs) on the theme's panel."""
    t = theme or theme_for("midnight")
    tr = TextRenderer.for_height(font, text_px)
    gap = max(2, tr.line_height // 5)
    w = max([tr.measure(s) for s in lines] + [1]) + 2 * pad
    h = len(lines) * tr.line_height + max(0, len(lines) - 1) * gap + 2 * pad
    bg = t.panel[:3] + (255,)
    c = Canvas(w, h, bg)
    y = pad
    for i, s in enumerate(lines):
        tr.draw(c, pad, y, s, t.value if i == 0 else t.text, bg)
        y += tr.line_height + gap
    return c


def compose(hub: OverlayHub, layer_ids: Optional[Iterable[str]] = None,
            background: Optional[Canvas] = None) -> Canvas:
    """The full 1920x1080 frame with the hub's current layers drawn over a backdrop."""
    surf = ImageSurface()
    wanted = set(layer_ids) if layer_ids is not None else None
    for layer in hub.layers():
        if wanted is None or layer.id in wanted:
            surf.show(layer)
    return surf.frame(background)


def layer_png(hub: OverlayHub, layer_id: str) -> Optional[bytes]:
    """One layer on its own (cheap enough to poll), or None if it is not shown."""
    for layer in hub.layers():
        if layer.id == layer_id:
            return layer.canvas.to_png()
    return None
