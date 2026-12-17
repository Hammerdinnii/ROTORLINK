#!/usr/bin/env python3
# Render the UI fonts into small glyph atlases (.tgf) the goggles read with no
# font engine. Run after changing sizes or glyphs; the outputs are committed:
#   python3 device/lib/ui/font/gen_font.py
# Needs Pillow. Fonts: Atkinson Hyperlegible and Atkinson Hyperlegible Mono for text, Saira for the console's
# titles, wordmark and labels, read from the web app's subset so both draw it alike (SIL OFL 1.1, see OFL.txt).
#
# .tgf, little-endian:
#   "TGF1", u16 size_px, u16 line_h, u16 ascent, u16 count, u32 reserved
#   count x { u32 codepoint, u16 w, u16 h, i16 xoff, i16 yoff, u16 advance, u16 0, u32 offset }
#   8-bit coverage rows of every glyph (offset is relative to the end of the table)
# xoff/yoff place the glyph box relative to the pen position at the top of the line.
import struct
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
SAIRA = HERE.parents[3] / "host/web/src/lib/fonts/saira.woff2"
# face -> (file, a variable font's named instance or [weight, width] axes, or None)
FACES = {"regular": ("AtkinsonHyperlegible-Regular.ttf", None), "bold": ("AtkinsonHyperlegible-Bold.ttf", None),
         "mono": ("AtkinsonHyperlegibleMono.ttf", b"Regular"),
         "saira-title": (SAIRA, [600, 112]), "saira-brand": (SAIRA, [640, 125]), "saira-label": (SAIRA, [620, 112])}
EXTRA = "·…–—‹›°×"
CHARS = [chr(c) for c in range(32, 127)] + list(EXTRA)
CAPS = [c for c in CHARS if not c.islower()]
# name -> (face, size in px, extra advance in px: letter spacing for the small capitals, characters).
# The wordmark and the labels (drawn in capitals) leave out what they never show: each Saira atlas
# is 20 to 100 KB of the bundle's size budget.
FONTS = {"body": ("regular", 34, 0, CHARS), "strong": ("bold", 34, 0, CHARS), "small": ("regular", 26, 0, CHARS),
         "title": ("bold", 52, 0, CHARS), "mono": ("mono", 26, 0, CHARS), "display": ("saira-title", 52, 0, CHARS),
         "brand": ("saira-brand", 40, 1, list(" ?ABCDEFGHIJKLMNOPQRSTUVWXYZ")), "label": ("saira-label", 24, 2, CAPS)}


def build(face: str, px: int, tracking: int, chars: list[str]) -> bytes:
    file, instance = FACES[face]
    font = ImageFont.truetype(str(HERE / file), px)
    if isinstance(instance, bytes):
        font.set_variation_by_name(instance)
    elif instance:
        font.set_variation_by_axes(instance)
    ascent, descent = font.getmetrics()
    table, data = [], bytearray()
    for ch in chars:
        x0, y0, x1, y1 = font.getbbox(ch)
        w, h = max(0, x1 - x0), max(0, y1 - y0)
        adv = round(font.getlength(ch)) + tracking
        img = Image.new("L", (max(w, 1), max(h, 1)), 0)
        if w and h:
            ImageDraw.Draw(img).text((-x0, -y0), ch, font=font, fill=255)
        table.append((ord(ch), w, h, x0, y0, adv, len(data)))
        if w and h:
            data += img.tobytes()
    head = b"TGF1" + struct.pack("<HHHHI", px, ascent + descent + px // 6, ascent, len(table), 0)
    tab = b"".join(struct.pack("<IHHhhHHI", cp, w, h, xo, yo, adv, 0, off) for cp, w, h, xo, yo, adv, off in table)
    return head + tab + bytes(data)


def main() -> int:
    for name, (face, px, tracking, chars) in FONTS.items():
        out = HERE / f"{name}.tgf"
        blob = build(face, px, tracking, chars)
        out.write_bytes(blob)
        print(f"{out.name}: {len(blob)} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
