#!/usr/bin/env python3
"""Build the example font pack in docs/examples/fontpack-outline/.

It is a template for pack authors. It shows the ``opendj-font/1`` format with
one colour glyph sheet: a 16-column grid starting at U+0020, plus one
single-file glyph. The glyphs are OPENDJ's stock 5x7 font at twice the size,
with a dark outline and a warm gradient, so the pack reads on any background.

    python tools/make_example_fontpack.py            # writes the folder
    python tools/make_example_fontpack.py --check    # fails if it is out of date

Import it in the Companion (Font packs... > Import folder...) or with
``opendj fonts import docs/examples/fontpack-outline``.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "companion"))

from opendj.osd.canvas import Canvas  # noqa: E402
from opendj.osd.stockfont import stock_font  # noqa: E402

OUT = ROOT / "docs" / "examples" / "fontpack-outline"
SCALE = 2
FIRST, COUNT, COLUMNS = 0x20, 96, 16          # ASCII 0x20-0x7F
TOP, BOTTOM = (255, 214, 102), (255, 128, 32)  # gradient, top to bottom
EDGE = (16, 12, 8, 255)


def outlined(mask: Canvas) -> Canvas:
    """mask (white, alpha = ink) -> a colour glyph: gradient ink, 1 px dark edge."""
    w, h = mask.width + 2, mask.height + 2
    ink = [[mask.pixel(x, y)[3] > 127 for x in range(mask.width)] for y in range(mask.height)]

    def at(x, y):
        return 0 <= x < mask.width and 0 <= y < mask.height and ink[y][x]

    out = Canvas(w, h)
    for y in range(h):
        t = y / max(1, h - 1)
        col = tuple(round(TOP[i] + (BOTTOM[i] - TOP[i]) * t) for i in range(3)) + (255,)
        for x in range(w):
            if at(x - 1, y - 1):
                out.fill_rect(x, y, 1, 1, col)
            elif any(at(x - 1 + dx, y - 1 + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
                out.fill_rect(x, y, 1, 1, EDGE)
    return out


def build() -> dict:
    stock = stock_font()
    cell_w, cell_h = stock.cell_w * SCALE + 2, stock.cell_h * SCALE + 2
    rows = (COUNT + COLUMNS - 1) // COLUMNS
    sheet = Canvas(COLUMNS * cell_w, rows * cell_h)
    for i in range(COUNT):
        g = stock.glyph(FIRST + i)
        if g is None or FIRST + i == 0x7F:
            continue
        sheet.blit(outlined(g.canvas.scaled(SCALE)), (i % COLUMNS) * cell_w, (i // COLUMNS) * cell_h)
    degree = outlined(stock.glyph(0x00B0).canvas.scaled(SCALE))
    manifest = {
        "format": "opendj-font/1",
        "id": "opendj-outline",
        "name": "OPENDJ Outline (example)",
        "kind": "color",
        "cell": [cell_w, cell_h],
        "baseline": stock.baseline * SCALE + 1,
        "line_height": stock.line_height * SCALE + 2,
        "spacing": 0,
        "sheets": [{"file": "ascii.png", "columns": COLUMNS, "first": "U+0020", "count": COUNT}],
        "glyphs": {"U+00B0": "degree.png"},
        "author": "OPENDJ",
        "license": "CC0-1.0",
        "description": "Example colour pack: OPENDJ's stock font, outlined. A template for pack authors.",
    }
    return {"font.json": (json.dumps(manifest, indent=2) + "\n").encode("utf-8"),
            "ascii.png": sheet.to_png(), "degree.png": degree.to_png()}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="fail if the committed pack is stale")
    args = ap.parse_args()
    files = build()
    if args.check:
        stale = [n for n, data in files.items()
                 if not (OUT / n).is_file() or (OUT / n).read_bytes() != data]
        if stale:
            print("out of date:", ", ".join(stale))
            return 1
        print("example font pack is up to date")
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (OUT / name).write_bytes(data)
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
