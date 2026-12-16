"""Draw text with a font pack, falling back to the stock font glyph by glyph.

Speed comes from one rule: **text is always drawn over a known solid
background** (a menu row, a highlight bar, an OSD box). Each glyph is then
composed once over that background, per (glyph, colour, background, scale),
and cached; drawing a string is only row copies into the canvas, with no
per-pixel blending. A full menu redraw stays fast in pure Python.

Fallback order for each character: the pack's glyph; the stock font's glyph
(scaled to the pack's line height, baseline-aligned); the stock "missing" box.
"""
from __future__ import annotations

from collections import OrderedDict
from typing import Optional, Tuple

from .canvas import RGBA, Canvas, over, rgba_bytes
from .fontpack import Font, Glyph
from .stockfont import MISSING, stock_font

ELLIPSIS = "…"
_CACHE_MAX = 4096


class TextRenderer:
    """Measures and draws single lines of text.

    ``scale`` is an integer pixel multiplier (pixel fonts stay crisp). The line
    box is ``line_height`` px tall with the baseline ``baseline`` px from its top.
    """

    def __init__(self, font: Font, scale: int = 1, fallback: Optional[Font] = None):
        self.font = font
        self.scale = max(1, int(scale))
        self.fallback = fallback or stock_font()
        self.line_height = font.line_height * self.scale
        self.baseline = font.baseline * self.scale
        # the stock font drawn at about the pack's size
        fb = self.fallback
        self.fb_scale = max(1, round(self.line_height / fb.line_height)) if fb is not font else self.scale
        self._cache: "OrderedDict[tuple, Tuple[Canvas, int, int]]" = OrderedDict()

    @classmethod
    def for_height(cls, font: Font, target_px: int, fallback: Optional[Font] = None) -> "TextRenderer":
        """The integer scale whose line height is closest to ``target_px``."""
        scale = max(1, round(target_px / max(1, font.line_height)))
        return cls(font, scale, fallback)

    # -- glyph lookup -------------------------------------------------------
    def _source(self, cp: int) -> Tuple[Glyph, Font, int]:
        g = self.font.glyph(cp)
        if g is not None:
            return g, self.font, self.scale
        g = self.fallback.glyph(cp)
        if g is not None:
            return g, self.fallback, self.fb_scale
        return self.fallback.glyph(MISSING), self.fallback, self.fb_scale

    def _prep(self, text: str) -> str:
        return text.upper() if self.font.uppercase_only else text

    def advance(self, ch: str) -> int:
        g, f, s = self._source(ord(ch))
        return g.advance * s

    def measure(self, text: str) -> int:
        return sum(self.advance(ch) for ch in self._prep(text))

    def fit(self, text: str, max_w: int) -> str:
        """``text``, cut with an ellipsis if it is wider than ``max_w`` px."""
        if self.measure(text) <= max_w:
            return text
        ell = self.measure(ELLIPSIS)
        out, w = "", 0
        for ch in text:
            a = self.measure(ch)
            if w + a + ell > max_w:
                break
            out += ch
            w += a
        return out.rstrip() + ELLIPSIS

    # -- drawing ------------------------------------------------------------
    def _composed(self, cp: int, fg: RGBA, bg: RGBA) -> Tuple[Canvas, int, int]:
        """(glyph composed over bg at its scale, y offset in the line box, advance)."""
        key = (cp, fg, bg)
        hit = self._cache.get(key)
        if hit is not None:
            self._cache.move_to_end(key)
            return hit
        g, f, s = self._source(cp)
        src = g.canvas
        if f.kind == "mask":
            fr, fgc, fb, fa = fg
            lut = [rgba_bytes(over((fr, fgc, fb, fa * a // 255), bg)) for a in range(256)]
            body = b"".join(lut[a] for a in src.buf[3::4])
        else:
            cache = {}
            parts = []
            buf = src.buf
            for i in range(0, len(buf), 4):
                px = (buf[i], buf[i + 1], buf[i + 2], buf[i + 3])
                v = cache.get(px)
                if v is None:
                    v = cache[px] = rgba_bytes(over(px, bg))
                parts.append(v)
            body = b"".join(parts)
        canvas = Canvas.from_rgba(src.width, src.height, body).scaled(s)
        y_off = self.baseline - f.baseline * s
        res = (canvas, y_off, g.advance * s)
        self._cache[key] = res
        if len(self._cache) > _CACHE_MAX:
            self._cache.popitem(last=False)
        return res

    def draw(self, canvas: Canvas, x: int, y: int, text: str, fg: RGBA, bg: RGBA) -> int:
        """Draw ``text`` with its line box's top-left at (x, y), over solid ``bg``.

        The caller has filled the line box with ``bg`` already. Glyph pixels
        that would fall outside the line box are clipped, so a fallback glyph
        can never paint over the row above or below. Returns the width drawn."""
        pen = x
        top, bottom = y, y + self.line_height
        for ch in self._prep(text):
            img, y_off, adv = self._composed(ord(ch), fg, bg)
            gy = y + y_off
            if gy < top or gy + img.height > bottom:
                cy0 = max(0, top - gy)
                cy1 = min(img.height, bottom - gy)
                if cy1 > cy0:
                    canvas.blit(img.crop(0, cy0, img.width, cy1 - cy0), pen, gy + cy0)
            else:
                canvas.blit(img, pen, gy)
            pen += adv
        return pen - x

    def render(self, text: str, fg: RGBA, bg: RGBA, pad: int = 0) -> Canvas:
        """``text`` as a standalone strip: its own canvas filled with ``bg``."""
        c = Canvas(self.measure(text) + 2 * pad, self.line_height + 2 * pad, bg)
        self.draw(c, pad, pad, text, fg, bg)
        return c
