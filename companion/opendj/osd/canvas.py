"""An RGBA canvas, plus the ``NC01`` icon format the goggles' menu hook reads.

Pixels are straight (non-premultiplied) 8-bit RGBA, row-major, in a
``bytearray``. Everything is clipped to the canvas, so callers never index out
of range. The fast operations copy whole rows (``fill_rect``, ``blit``); the
per-pixel ``blit_over`` is the slow path, kept for composing preview frames.
Text rendering avoids it by pre-composing each glyph over its known background
(see :mod:`opendj.osd.text`).

``NC01`` (:func:`encode_nc01`) is the icon file ``hook_menu.so`` loads for an
entry in the goggles' own menu: ``b"NC01"``, ``u32 width``, ``u32 height`` (each
1..256, little-endian), then ``width*height`` RGBA pixels. A missing or bad file
makes the hook draw a grey 64x48 placeholder instead. Derived from the
bundled binary; see RE.md §8.
"""
from __future__ import annotations

import struct
from typing import Tuple

from . import png

RGBA = Tuple[int, int, int, int]

NC01_MAGIC = b"NC01"
NC01_MAX_SIDE = 256


def rgba_bytes(c: RGBA) -> bytes:
    return bytes((c[0] & 255, c[1] & 255, c[2] & 255, c[3] & 255))


def over(src: RGBA, dst: RGBA) -> RGBA:
    """Straight-alpha ``src`` over ``dst``."""
    sa = src[3]
    if sa == 255:
        return src
    if sa == 0:
        return dst
    da = dst[3]
    oa = sa + da * (255 - sa) // 255
    if oa == 0:
        return (0, 0, 0, 0)
    return tuple((src[i] * sa + dst[i] * da * (255 - sa) // 255) // oa for i in range(3)) + (oa,)


class Canvas:
    __slots__ = ("width", "height", "buf")

    def __init__(self, width: int, height: int, fill: RGBA = (0, 0, 0, 0)):
        if width < 0 or height < 0:
            raise ValueError("canvas size must not be negative")
        self.width, self.height = width, height
        self.buf = bytearray(rgba_bytes(fill) * (width * height))

    # -- construction -------------------------------------------------------
    @classmethod
    def from_rgba(cls, width: int, height: int, data) -> "Canvas":
        if len(data) != width * height * 4:
            raise ValueError("pixel data does not match the canvas size")
        c = cls(0, 0)
        c.width, c.height, c.buf = width, height, bytearray(data)
        return c

    @classmethod
    def from_png(cls, data: bytes) -> "Canvas":
        img = png.decode(data)
        return cls.from_rgba(img.width, img.height, img.rgba)

    def copy(self) -> "Canvas":
        return Canvas.from_rgba(self.width, self.height, self.buf)

    # -- pixels -------------------------------------------------------------
    def pixel(self, x: int, y: int) -> RGBA:
        i = (y * self.width + x) * 4
        b = self.buf
        return (b[i], b[i + 1], b[i + 2], b[i + 3])

    def _clip(self, x: int, y: int, w: int, h: int):
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(self.width, x + w), min(self.height, y + h)
        return x0, y0, x1, y1

    def fill_rect(self, x: int, y: int, w: int, h: int, color: RGBA) -> None:
        """Set a rectangle to ``color`` (a replace, not a blend)."""
        x0, y0, x1, y1 = self._clip(x, y, w, h)
        if x1 <= x0 or y1 <= y0:
            return
        row = rgba_bytes(color) * (x1 - x0)
        stride = self.width * 4
        for yy in range(y0, y1):
            i = yy * stride + x0 * 4
            self.buf[i:i + len(row)] = row

    def blit(self, src: "Canvas", x: int, y: int) -> None:
        """Copy ``src`` at (x, y), replacing what is there (clipped)."""
        x0, y0, x1, y1 = self._clip(x, y, src.width, src.height)
        if x1 <= x0 or y1 <= y0:
            return
        n = (x1 - x0) * 4
        sx = (x0 - x) * 4
        dst_stride, src_stride = self.width * 4, src.width * 4
        for yy in range(y0, y1):
            si = (yy - y) * src_stride + sx
            di = yy * dst_stride + x0 * 4
            self.buf[di:di + n] = src.buf[si:si + n]

    def blit_over(self, src: "Canvas", x: int, y: int) -> None:
        """Alpha-composite ``src`` over this canvas at (x, y). Per pixel: slow."""
        x0, y0, x1, y1 = self._clip(x, y, src.width, src.height)
        if x1 <= x0 or y1 <= y0:
            return
        b, s = self.buf, src.buf
        n = x1 - x0
        opaque, clear = b"\xff" * n, bytes(n)
        for yy in range(y0, y1):
            si0 = ((yy - y) * src.width + (x0 - x)) * 4
            alphas = s[si0 + 3:si0 + n * 4:4]
            if alphas == clear:                      # whole row transparent
                continue
            if alphas == opaque:                     # whole row opaque: a plain copy
                di0 = (yy * self.width + x0) * 4
                b[di0:di0 + n * 4] = s[si0:si0 + n * 4]
                continue
            for xx in range(x0, x1):
                si = ((yy - y) * src.width + (xx - x)) * 4
                sa = s[si + 3]
                if sa == 0:
                    continue
                di = (yy * self.width + xx) * 4
                if sa == 255:
                    b[di:di + 4] = s[si:si + 4]
                else:
                    b[di:di + 4] = bytes(over(tuple(s[si:si + 4]), tuple(b[di:di + 4])))

    def crop(self, x: int, y: int, w: int, h: int) -> "Canvas":
        out = Canvas(w, h)
        out.blit(self, -x, -y)
        return out

    def scaled(self, factor: int) -> "Canvas":
        """Integer nearest-neighbour upscale (pixel fonts stay crisp)."""
        if factor <= 1:
            return self.copy()
        w, h = self.width * factor, self.height * factor
        out = bytearray()
        stride = self.width * 4
        for y in range(self.height):
            src = self.buf[y * stride:(y + 1) * stride]
            row = b"".join(bytes(src[i:i + 4]) * factor for i in range(0, stride, 4))
            out += row * factor
        return Canvas.from_rgba(w, h, out)

    # -- export -------------------------------------------------------------
    def to_png(self) -> bytes:
        return png.encode(self.width, self.height, bytes(self.buf))

    def __eq__(self, other) -> bool:
        return (isinstance(other, Canvas) and self.width == other.width
                and self.height == other.height and self.buf == other.buf)

    def __repr__(self) -> str:
        return f"<Canvas {self.width}x{self.height}>"


# --------------------------------------------------------------------------- #
# NC01: the goggles menu hook's icon file
# --------------------------------------------------------------------------- #
def encode_nc01(canvas: Canvas) -> bytes:
    """Canvas -> ``NC01`` icon bytes for ``hook_menu.so`` (1..256 px a side)."""
    if not (1 <= canvas.width <= NC01_MAX_SIDE and 1 <= canvas.height <= NC01_MAX_SIDE):
        raise ValueError("an NC01 icon must be 1..%d px a side, not %dx%d"
                         % (NC01_MAX_SIDE, canvas.width, canvas.height))
    return NC01_MAGIC + struct.pack("<II", canvas.width, canvas.height) + bytes(canvas.buf)


def decode_nc01(data: bytes) -> Canvas:
    if len(data) < 12 or data[:4] != NC01_MAGIC:
        raise ValueError("not an NC01 icon")
    w, h = struct.unpack_from("<II", data, 4)
    if not (1 <= w <= NC01_MAX_SIDE and 1 <= h <= NC01_MAX_SIDE):
        raise ValueError("NC01 icon size %dx%d is out of range" % (w, h))
    body = data[12:12 + w * h * 4]
    if len(body) != w * h * 4:
        raise ValueError("NC01 icon is truncated")
    return Canvas.from_rgba(w, h, body)
