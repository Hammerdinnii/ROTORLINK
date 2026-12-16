"""Write ROTORLINK's Windows icon (``companion/packaging/windows/rotorlink.ico``).

    python tools/make_app_icon.py [out.ico]

The icon is drawn by :func:`opendj.gui.icons.paint_app_icon`, the same code the
window uses, at every size Windows asks for. Sizes up to 64 px are stored as
32-bit bitmaps and larger ones as PNG: the mix every Windows version, the
PyInstaller build and the Inno Setup installer all read. Needs PySide6.
"""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "companion"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
OUT = REPO / "companion" / "packaging" / "windows" / "rotorlink.ico"


def _bmp_entry(img) -> bytes:
    """A 32-bit BGRA DIB, bottom-up, with an empty AND mask (alpha does the work)."""
    from PySide6.QtGui import QImage

    img = img.convertToFormat(QImage.Format_ARGB32)    # BGRA in memory on little-endian
    w, h = img.width(), img.height()
    rows = [bytes(img.constScanLine(y))[: w * 4] for y in range(h)]
    pixels = b"".join(reversed(rows))
    mask_row = ((w + 31) // 32) * 4
    header = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, len(pixels), 0, 0, 0, 0)
    return header + pixels + b"\0" * (mask_row * h)


def _png_entry(img) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice

    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(data)


def build_ico() -> bytes:
    from PySide6.QtGui import QGuiApplication

    from opendj.gui.icons import app_icon_image

    _app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841 - fonts/painting need one
    images = [(s, (_png_entry if s > 64 else _bmp_entry)(app_icon_image(s))) for s in SIZES]
    head = struct.pack("<HHH", 0, 1, len(images))
    offset = len(head) + 16 * len(images)
    entries, blobs = b"", b""
    for size, blob in images:
        dim = 0 if size >= 256 else size                   # 0 means 256 in an ICO directory
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(blob), offset)
        blobs += blob
        offset += len(blob)
    return head + entries + blobs


def main(argv=None) -> int:
    out = Path((argv or sys.argv[1:] or [str(OUT)])[0])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(build_ico())
    print(f"wrote {out} ({out.stat().st_size} bytes, sizes {', '.join(map(str, SIZES))})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
