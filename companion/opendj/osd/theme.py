"""Menu colours and styles: built-in themes, accent colours, opacity, size.

A :class:`MenuTheme` is a palette; :class:`MenuStyle` is geometry (panel width,
text size, side, opacity). Both are chosen in the menu itself (Style submenu) or
in the Companion, persisted in ``config.json`` (``osd`` section) and captured by
pilot profiles. Unknown names fall back to the defaults, so a hand-edited
config can never break drawing.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Dict, Tuple

from .canvas import RGBA


@dataclass(frozen=True)
class MenuTheme:
    id: str
    name: str
    panel: RGBA          # panel background
    header: RGBA         # title bar background
    text: RGBA
    dim: RGBA            # disabled items, hints
    accent: RGBA         # selection bar, edge line
    accent_text: RGBA    # text on the selection bar
    value: RGBA          # values (ON, 100 fps, ...)

    def with_accent(self, accent: RGBA, accent_text: RGBA = None) -> "MenuTheme":
        if accent_text is None:      # dark text on light accents, light on dark ones
            lum = accent[0] * 0.299 + accent[1] * 0.587 + accent[2] * 0.114
            accent_text = (12, 14, 18, 255) if lum > 150 else (255, 255, 255, 255)
        return replace(self, accent=accent, accent_text=accent_text)

    def with_opacity(self, percent: int) -> "MenuTheme":
        a = max(0, min(255, round(255 * max(0, min(100, percent)) / 100)))
        return replace(self, panel=self.panel[:3] + (a,), header=self.header[:3] + (a,))


THEMES: Dict[str, MenuTheme] = {t.id: t for t in (
    MenuTheme("midnight", "Midnight", panel=(14, 17, 22, 255), header=(22, 27, 34, 255),
              text=(230, 237, 243, 255), dim=(120, 132, 146, 255), accent=(78, 161, 255, 255),
              accent_text=(8, 16, 28, 255), value=(126, 231, 196, 255)),
    MenuTheme("daylight", "Daylight", panel=(244, 246, 248, 255), header=(222, 227, 233, 255),
              text=(20, 24, 30, 255), dim=(110, 118, 128, 255), accent=(33, 104, 230, 255),
              accent_text=(255, 255, 255, 255), value=(10, 120, 80, 255)),
    MenuTheme("classic", "Classic OSD", panel=(0, 0, 0, 255), header=(0, 0, 0, 255),
              text=(255, 255, 255, 255), dim=(150, 150, 150, 255), accent=(255, 255, 255, 255),
              accent_text=(0, 0, 0, 255), value=(255, 255, 255, 255)),
    MenuTheme("amber", "Night Amber", panel=(18, 10, 2, 255), header=(30, 17, 4, 255),
              text=(255, 176, 64, 255), dim=(150, 96, 30, 255), accent=(255, 140, 0, 255),
              accent_text=(18, 10, 2, 255), value=(255, 210, 120, 255)),
    MenuTheme("contrast", "High Contrast", panel=(0, 0, 0, 255), header=(30, 30, 0, 255),
              text=(255, 255, 0, 255), dim=(170, 170, 90, 255), accent=(255, 255, 0, 255),
              accent_text=(0, 0, 0, 255), value=(0, 255, 255, 255)),
)}
DEFAULT_THEME = "midnight"

ACCENTS: Dict[str, Tuple[str, RGBA]] = {
    "blue": ("Blue", (78, 161, 255, 255)),
    "teal": ("Teal", (57, 208, 163, 255)),
    "green": ("Green", (120, 220, 90, 255)),
    "amber": ("Amber", (255, 170, 30, 255)),
    "red": ("Red", (242, 107, 107, 255)),
    "magenta": ("Magenta", (220, 110, 240, 255)),
    "white": ("White", (240, 240, 240, 255)),
}

#: Text size choices: label -> line height in px on the 1080p panel.
TEXT_SIZES = {"S": 30, "M": 36, "L": 44, "XL": 54}
SIDES = ("right", "left")


@dataclass(frozen=True)
class MenuStyle:
    width: int = 560            # panel width, px on the 1080p panel
    text_px: int = 36           # target line height
    side: str = "right"
    margin: int = 40            # gap to the frame edge
    opacity: int = 92           # panel opacity, percent


def theme_for(theme_id: str, accent: str = "", opacity: int = 100) -> MenuTheme:
    t = THEMES.get(theme_id) or THEMES[DEFAULT_THEME]
    if accent in ACCENTS:
        t = t.with_accent(ACCENTS[accent][1])
    return t.with_opacity(opacity)


def style_from(prefs) -> Tuple[MenuTheme, MenuStyle]:
    """Theme + style from the config's ``osd`` section (any object with the fields)."""
    side = prefs.menu_side if prefs.menu_side in SIDES else "right"
    style = MenuStyle(width=prefs.menu_width, text_px=prefs.text_px, side=side, opacity=prefs.opacity)
    return theme_for(prefs.theme, prefs.accent, prefs.opacity), style
