"""Turn a :class:`~opendj.osd.menu.MenuView` (and OSD readouts) into layers.

The menu is a panel on the right of the goggles' view (or the left, by
choice): a title bar with the breadcrumb, one row per item with its value
right-aligned, a selection bar in the accent colour, and a footer with the
selected item's hint (or a confirmation prompt / result message). When more
items exist than fit, the list scrolls around the cursor and ▲/▼ show that.

Rendering is pure: same view + font + theme + style -> same pixels. All text
is drawn over solid row colours (see :mod:`.text`), so a redraw is fast.
"""
from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

from .canvas import Canvas
from .fontpack import Font
from .menu import MenuView, Row
from .surface import Layer, Viewport
from .text import TextRenderer
from .theme import MenuStyle, MenuTheme

UP_MARK, DOWN_MARK = "▲", "▼"
BUSY_MARK = "…"


class MenuRenderer:
    def __init__(self, font: Font, theme: MenuTheme, style: MenuStyle):
        self.theme, self.style = theme, style
        self.text = TextRenderer.for_height(font, style.text_px)
        self.small = TextRenderer.for_height(font, round(style.text_px * 0.8))
        L = self.text.line_height
        self.pad_x = max(8, round(L * 0.45))
        self.row_pad = max(3, round(L * 0.18))
        self.row_h = L + 2 * self.row_pad
        self.header_h = L + 2 * max(4, round(L * 0.3))
        self.footer_h = self.small.line_height + 2 * max(4, round(L * 0.25))
        self.edge = max(3, L // 9)

    # -- layout -------------------------------------------------------------
    def rows_that_fit(self, viewport: Viewport) -> int:
        max_h = viewport.h - 2 * self.style.margin
        return max(1, (max_h - self.header_h - self.footer_h) // self.row_h)

    @staticmethod
    def window(n: int, cursor: int, fit: int) -> Tuple[int, int]:
        """First and one-past-last visible row: the cursor kept near the middle."""
        if n <= fit:
            return 0, n
        start = max(0, min(cursor - fit // 2, n - fit))
        return start, start + fit

    def _value_text(self, row: Row) -> str:
        if row.kind == "choice" and row.selected:
            return "‹ " + row.value + " ›"
        return row.value

    # -- drawing ------------------------------------------------------------
    def render(self, view: MenuView, viewport: Viewport) -> Layer:
        t, s = self.theme, self.style
        width = max(200, min(s.width, viewport.w - 2 * s.margin))
        fit = self.rows_that_fit(viewport)
        start, end = self.window(len(view.rows), view.cursor, fit)
        shown = view.rows[start:end]
        height = self.header_h + max(1, len(shown)) * self.row_h + self.footer_h
        c = Canvas(width, height, t.panel)

        # title bar
        c.fill_rect(0, 0, width, self.header_h, t.header)
        ty = (self.header_h - self.text.line_height) // 2
        right = UP_MARK if start > 0 else ""
        mark_w = self.text.measure(right + " ") if right else 0
        title = view.title + (" " + BUSY_MARK if view.busy else "")
        title = self.text.fit(title, width - 2 * self.pad_x - mark_w)
        self.text.draw(c, self.pad_x, ty, title, t.text, t.header)
        if right:
            self.text.draw(c, width - self.pad_x - self.text.measure(right), ty, right, t.dim, t.header)

        # rows
        y = self.header_h
        if not shown:
            self.text.draw(c, self.pad_x, y + self.row_pad, "(empty)", t.dim, t.panel)
        for row in shown:
            self._row(c, row, y, width)
            y += self.row_h
        y = self.header_h + max(1, len(shown)) * self.row_h

        # footer: hint / message, and ▼ when more rows are below
        fy = y + (self.footer_h - self.small.line_height) // 2
        more = DOWN_MARK if end < len(view.rows) else ""
        more_w = self.small.measure(" " + more) if more else 0
        colour = t.text if view.message else t.dim
        self.small.draw(c, self.pad_x, fy, self.small.fit(view.hint, width - 2 * self.pad_x - more_w),
                        colour, t.panel)
        if more:
            self.small.draw(c, width - self.pad_x - self.small.measure(more), fy, more, t.dim, t.panel)

        # accent edge on the side facing the picture
        ex = 0 if s.side == "right" else width - self.edge
        c.fill_rect(ex, 0, self.edge, height, t.accent)

        x = (viewport.x + viewport.w - s.margin - width) if s.side == "right" else viewport.x + s.margin
        y0 = viewport.y + (viewport.h - height) // 2
        return Layer("menu", c, x, y0)

    def _row(self, c: Canvas, row: Row, y: int, width: int) -> None:
        t = self.theme
        bg = t.accent if row.selected else t.panel
        if row.selected:
            c.fill_rect(0, y, width, self.row_h, bg)
        if row.selected:
            fg = vfg = t.accent_text
        elif not row.enabled:
            fg = vfg = t.dim
        else:
            fg = t.text
            vfg = t.dim if (row.kind == "toggle" and row.value.upper() == "OFF") or row.kind == "submenu" \
                else t.value
        ty = y + self.row_pad
        label, value = self.split(row, width)
        self.text.draw(c, self.pad_x, ty, label, fg, bg)
        if value:
            self.text.draw(c, width - self.pad_x - self.text.measure(value), ty, value, vfg, bg)

    def split(self, row: Row, width: int) -> Tuple[str, str]:
        """Label and value fitted to the row. The label keeps up to ~55 % of the
        row; a selected choice drops its ‹ › before its value is cut short."""
        space = width - 2 * self.pad_x
        gap = self.pad_x
        value = self._value_text(row)
        if not value:
            return self.text.fit(row.label, space), ""
        lw = self.text.measure(row.label)
        if lw + gap + self.text.measure(value) <= space:
            return row.label, value
        label_space = min(lw, max(space * 55 // 100, space - gap - self.text.measure(value)))
        value_space = space - gap - label_space
        if self.text.measure(value) > value_space and value != row.value:
            value = row.value                                  # drop the ‹ › first
            if lw + gap + self.text.measure(value) <= space:
                return row.label, value
            label_space = min(lw, max(space * 55 // 100, space - gap - self.text.measure(value)))
            value_space = space - gap - label_space
        return self.text.fit(row.label, label_space), self.text.fit(value, max(0, value_space))


class OsdRenderer:
    """Small readout boxes (stream fps, bitrate, link) for the OSD layer."""

    def __init__(self, font: Font, theme: MenuTheme, text_px: int = 30):
        self.theme = theme
        self.text = TextRenderer.for_height(font, text_px)
        self.pad = max(6, self.text.line_height // 4)

    def render(self, readouts: Sequence[str], viewport: Viewport, corner: str = "top-left",
               margin: int = 28, layer_id: str = "osd:stats") -> Optional[Layer]:
        items: List[str] = [r for r in readouts if r]
        if not items:
            return None
        t = self.theme
        line = "   ".join(items)
        w = self.text.measure(line) + 2 * self.pad
        h = self.text.line_height + 2 * self.pad
        c = Canvas(w, h, t.panel)
        c.fill_rect(0, 0, max(2, self.pad // 3), h, t.accent)
        self.text.draw(c, self.pad, self.pad, line, t.text, t.panel)
        x = viewport.x + margin if "left" in corner else viewport.x + viewport.w - margin - w
        y = viewport.y + margin if "top" in corner else viewport.y + viewport.h - margin - h
        return Layer(layer_id, c, x, y)
