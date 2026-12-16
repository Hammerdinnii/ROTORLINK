"""A small, dependency-free PNG codec (standard library only).

OPENDJ's engine, CLI and tests run on a bare Python install, so font packs are
read without Pillow or Qt. This decodes the PNG variants font sheets actually
use and refuses the rest with a clear reason:

- colour types 0 (grey), 2 (RGB), 3 (palette), 4 (grey + alpha), 6 (RGBA);
- bit depths 1/2/4/8 for grey and palette, 8 or 16 for the others
  (16-bit samples keep their high byte);
- ``tRNS`` transparency for palette, grey and RGB images;
- **not** Adam7 interlacing (re-save the image without it).

Everything decodes to straight (non-premultiplied) 8-bit RGBA, row-major.
Chunk CRCs are checked, and the image size and the inflated data are capped, so
a hostile or broken file costs a bounded amount of memory and is refused rather
than half-read.

:func:`encode` writes RGBA (colour type 6) for previews and exports.
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

SIGNATURE = b"\x89PNG\r\n\x1a\n"

#: Refuse images larger than this on either side, or with more pixels in all.
MAX_SIDE = 8192
MAX_PIXELS = 16 * 1024 * 1024


class PngError(ValueError):
    """The data is not a PNG this decoder accepts (the message says why)."""


@dataclass(frozen=True)
class Image:
    width: int
    height: int
    rgba: bytes          # width * height * 4 bytes, straight alpha

    def __post_init__(self):
        if len(self.rgba) != self.width * self.height * 4:
            raise PngError("pixel data does not match the image size")


# --------------------------------------------------------------------------- #
# Decoding
# --------------------------------------------------------------------------- #
def _chunks(data: bytes):
    if not data.startswith(SIGNATURE):
        raise PngError("not a PNG file (bad signature)")
    pos = len(SIGNATURE)
    n = len(data)
    while pos + 12 <= n:
        length, ctype = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + length
        if end + 4 > n:
            raise PngError("truncated PNG chunk %r" % ctype)
        body = data[pos + 8:end]
        (crc,) = struct.unpack_from(">I", data, end)
        if zlib.crc32(ctype + body) & 0xFFFFFFFF != crc:
            raise PngError("PNG chunk %r failed its CRC check (damaged file)" % ctype)
        yield ctype, body
        if ctype == b"IEND":
            return
        pos = end + 4
    raise PngError("PNG has no IEND chunk (truncated file)")


def _unfilter(raw: bytes, height: int, stride: int, bpp: int) -> bytearray:
    """Undo the per-row PNG filters. ``bpp`` is bytes per complete pixel (>= 1)."""
    if len(raw) < height * (stride + 1):
        raise PngError("PNG image data is shorter than the image size")
    out = bytearray(height * stride)
    prev = bytearray(stride)
    mask7 = int.from_bytes(b"\x7f" * stride, "big") if stride else 0
    mask8 = int.from_bytes(b"\x80" * stride, "big") if stride else 0
    src = 0
    for y in range(height):
        ftype = raw[src]
        row = bytearray(raw[src + 1:src + 1 + stride])
        src += stride + 1
        if ftype == 0:
            pass
        elif ftype == 1:                                   # Sub
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:                                   # Up: bytewise add, no carries (SWAR)
            a = int.from_bytes(row, "big")
            b = int.from_bytes(prev, "big")
            s = ((a & mask7) + (b & mask7)) ^ ((a ^ b) & mask8)
            row = bytearray(s.to_bytes(stride, "big"))
        elif ftype == 3:                                   # Average
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:                                   # Paeth
            for i in range(stride):
                if i >= bpp:
                    a, c = row[i - bpp], prev[i - bpp]
                else:
                    a = c = 0
                b = prev[i]
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                if pa <= pb and pa <= pc:
                    pred = a
                elif pb <= pc:
                    pred = b
                else:
                    pred = c
                row[i] = (row[i] + pred) & 0xFF
        else:
            raise PngError("unknown PNG row filter %d" % ftype)
        out[y * stride:(y + 1) * stride] = row
        prev = row
    return out


def _unpack_bits(rows: bytearray, width: int, height: int, stride: int, depth: int) -> bytearray:
    """Expand 1/2/4-bit samples to one byte each (values stay 0..2**depth-1)."""
    out = bytearray(width * height)
    per = 8 // depth
    mask = (1 << depth) - 1
    o = 0
    for y in range(height):
        base = y * stride
        for x in range(width):
            byte = rows[base + x // per]
            shift = 8 - depth * (x % per + 1)
            out[o] = (byte >> shift) & mask
            o += 1
    return out


def decode(data: bytes) -> Image:
    """Decode PNG bytes to :class:`Image`. Raises :class:`PngError`."""
    ihdr = None
    palette = b""
    trns = b""
    idat = []
    for ctype, body in _chunks(data):
        if ctype == b"IHDR":
            if len(body) != 13:
                raise PngError("bad IHDR chunk")
            ihdr = struct.unpack(">IIBBBBB", body)
        elif ctype == b"PLTE":
            palette = body
        elif ctype == b"tRNS":
            trns = body
        elif ctype == b"IDAT":
            idat.append(body)
    if ihdr is None:
        raise PngError("PNG has no IHDR chunk")
    width, height, depth, ctype, comp, filt, interlace = ihdr
    if not (1 <= width <= MAX_SIDE and 1 <= height <= MAX_SIDE) or width * height > MAX_PIXELS:
        raise PngError("PNG is %dx%d; OPENDJ accepts up to %d px a side and %d px in all"
                       % (width, height, MAX_SIDE, MAX_PIXELS))
    if comp != 0 or filt != 0:
        raise PngError("unsupported PNG compression/filter method")
    if interlace != 0:
        raise PngError("interlaced PNGs are not supported; save the image without interlacing")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if channels is None:
        raise PngError("unknown PNG colour type %d" % ctype)
    allowed = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}[ctype]
    if depth not in allowed:
        raise PngError("PNG colour type %d with bit depth %d is invalid" % (ctype, depth))
    if ctype == 3 and (not palette or len(palette) % 3):
        raise PngError("palette PNG without a valid PLTE chunk")

    bits_pp = channels * depth
    stride = (width * bits_pp + 7) // 8
    bpp = max(1, bits_pp // 8)
    expected = height * (stride + 1)
    d = zlib.decompressobj()
    try:
        raw = d.decompress(b"".join(idat), expected + 1)
    except zlib.error as exc:
        raise PngError("PNG image data is corrupt (%s)" % exc) from exc
    if len(raw) > expected:
        raise PngError("PNG image data is larger than its stated size")
    rows = _unfilter(raw, height, stride, bpp)

    # Samples -> 8 bits per channel.
    if depth == 16:
        samples = rows[0::2]                         # high byte of each big-endian sample
    elif depth < 8:
        samples = _unpack_bits(rows, width, height, stride, depth)
        if ctype == 0:                               # scale grey to 0..255
            scale = 255 // ((1 << depth) - 1)
            samples = bytearray(v * scale for v in samples)
    else:
        samples = rows
    n = width * height
    out = bytearray(n * 4)

    if ctype == 6:
        out[:] = samples[:n * 4]
    elif ctype == 2:
        out[0::4] = samples[0::3]
        out[1::4] = samples[1::3]
        out[2::4] = samples[2::3]
        out[3::4] = b"\xff" * n
        if len(trns) == 6:                           # one fully transparent RGB colour
            # three big-endian u16 samples: the low byte at depth 8, the high one at 16
            off = 0 if depth == 16 else 1
            key = bytes((trns[off], trns[2 + off], trns[4 + off]))
            for i in range(n):
                if out[i * 4:i * 4 + 3] == key:
                    out[i * 4 + 3] = 0
    elif ctype == 0:
        g = bytes(samples[:n])
        out[0::4] = g
        out[1::4] = g
        out[2::4] = g
        out[3::4] = b"\xff" * n
        if len(trns) == 2:
            key = struct.unpack(">H", trns)[0]
            key = key >> 8 if depth == 16 else (key * (255 // ((1 << depth) - 1)) if depth < 8 else key)
            for i in range(n):
                if g[i] == key:
                    out[i * 4 + 3] = 0
    elif ctype == 4:
        out[0::4] = samples[0::2]
        out[1::4] = samples[0::2]
        out[2::4] = samples[0::2]
        out[3::4] = samples[1::2]
    else:                                            # palette
        entries = len(palette) // 3
        lut = []
        for i in range(256):
            if i < entries:
                a = trns[i] if i < len(trns) else 255
                lut.append(bytes((palette[3 * i], palette[3 * i + 1], palette[3 * i + 2], a)))
            else:
                lut.append(None)
        try:
            out = bytearray(b"".join(lut[v] for v in samples[:n]))
        except TypeError:
            raise PngError("PNG pixel refers to a colour missing from its palette") from None
    return Image(width, height, bytes(out))


def read(path) -> Image:
    with open(path, "rb") as f:
        return decode(f.read())


# --------------------------------------------------------------------------- #
# Encoding
# --------------------------------------------------------------------------- #
def _chunk(ctype: bytes, body: bytes) -> bytes:
    return (struct.pack(">I", len(body)) + ctype + body
            + struct.pack(">I", zlib.crc32(ctype + body) & 0xFFFFFFFF))


def encode(width: int, height: int, rgba: bytes, level: int = 6) -> bytes:
    """RGBA bytes -> PNG bytes (colour type 6, filter 0 on every row)."""
    if len(rgba) != width * height * 4:
        raise PngError("pixel data does not match the image size")
    stride = width * 4
    raw = b"".join(b"\x00" + rgba[y * stride:(y + 1) * stride] for y in range(height))
    return (SIGNATURE
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(raw, level))
            + _chunk(b"IEND", b""))
