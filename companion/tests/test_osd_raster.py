"""PNG codec, RGBA canvas, NC01 icons, and the stock font."""
import struct
import zlib

import pytest

from opendj.osd import png
from opendj.osd.canvas import Canvas, decode_nc01, encode_nc01, over
from opendj.osd.stockfont import GLYPH_ROWS, MISSING, stock_font


# -- a reference PNG writer with every filter and colour type ---------------- #
def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else (b if pb <= pc else c)


def _filter_row(ftype, row, prev, bpp):
    out = bytearray()
    for i, x in enumerate(row):
        a = row[i - bpp] if i >= bpp else 0
        b = prev[i]
        c = prev[i - bpp] if i >= bpp else 0
        pred = {0: 0, 1: a, 2: b, 3: (a + b) >> 1, 4: _paeth(a, b, c)}[ftype]
        out.append((x - pred) & 0xFF)
    return bytes(out)


def make_png(width, height, ctype, depth, rows, filters=(0,), plte=b"", trns=b"", interlace=0):
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    bpp = max(1, channels * depth // 8)
    stride = (width * channels * depth + 7) // 8
    raw, prev = b"", bytes(stride)
    for y, row in enumerate(rows):
        assert len(row) == stride
        f = filters[y % len(filters)]
        raw += bytes([f]) + _filter_row(f, row, prev, bpp)
        prev = row

    def chunk(t, body):
        return struct.pack(">I", len(body)) + t + body + struct.pack(">I", zlib.crc32(t + body))

    ihdr = struct.pack(">IIBBBBB", width, height, depth, ctype, 0, 0, interlace)
    out = png.SIGNATURE + chunk(b"IHDR", ihdr)
    if plte:
        out += chunk(b"PLTE", plte)
    if trns:
        out += chunk(b"tRNS", trns)
    return out + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


@pytest.mark.parametrize("ftype", [0, 1, 2, 3, 4])
def test_rgba_every_filter_roundtrips(ftype):
    w, h = 7, 5
    rgba = bytes((x * 37 + y * 11 + c * 50) & 0xFF for y in range(h) for x in range(w) for c in range(4))
    rows = [rgba[y * w * 4:(y + 1) * w * 4] for y in range(h)]
    img = png.decode(make_png(w, h, 6, 8, rows, filters=(ftype,)))
    assert (img.width, img.height, img.rgba) == (w, h, rgba)


def test_mixed_filters_rgb_grey_and_grey_alpha():
    rgb_rows = [bytes([10, 20, 30, 200, 100, 0]), bytes([1, 2, 3, 4, 5, 6])]
    img = png.decode(make_png(2, 2, 2, 8, rgb_rows, filters=(4, 3)))
    assert img.rgba == bytes([10, 20, 30, 255, 200, 100, 0, 255, 1, 2, 3, 255, 4, 5, 6, 255])
    img = png.decode(make_png(3, 1, 0, 8, [bytes([0, 128, 255])], filters=(1,)))
    assert img.rgba[0::4] == bytes([0, 128, 255]) and img.rgba[3::4] == b"\xff" * 3
    img = png.decode(make_png(2, 1, 4, 8, [bytes([200, 0, 50, 255])], filters=(2,)))
    assert img.rgba == bytes([200, 200, 200, 0, 50, 50, 50, 255])


def test_palette_low_bit_depths_and_trns():
    plte = bytes([0, 0, 0, 255, 255, 255, 255, 0, 0])
    # 2-bit indices: 0 1 2 1  -> one byte 0b00_01_10_01
    img = png.decode(make_png(4, 1, 3, 2, [bytes([0b00011001])], plte=plte, trns=bytes([0])))
    px = [tuple(img.rgba[i:i + 4]) for i in range(0, 16, 4)]
    assert px == [(0, 0, 0, 0), (255, 255, 255, 255), (255, 0, 0, 255), (255, 255, 255, 255)]
    # 1-bit grey, scaled to 0/255
    img = png.decode(make_png(8, 1, 0, 1, [bytes([0b10100000])]))
    assert img.rgba[0::4] == bytes([255, 0, 255, 0, 0, 0, 0, 0])


def test_sixteen_bit_keeps_high_byte_and_rgb_trns():
    row = struct.pack(">8H", 0x1234, 0xFF00, 0x0001, 0xFFFF, 0, 0, 0, 0)
    img = png.decode(make_png(2, 1, 6, 16, [row]))
    assert img.rgba == bytes([0x12, 0xFF, 0x00, 0xFF, 0, 0, 0, 0])
    img = png.decode(make_png(2, 1, 2, 8, [bytes([1, 2, 3, 9, 9, 9])], trns=struct.pack(">3H", 1, 2, 3)))
    assert img.rgba[3] == 0 and img.rgba[7] == 255


@pytest.mark.parametrize("mutate,why", [
    (lambda d: d[:20], "truncated"),
    (lambda d: b"GIF89a" + d[6:], "signature"),
    (lambda d: d[:30] + bytes([d[30] ^ 0xFF]) + d[31:], "CRC"),
])
def test_damaged_png_is_refused(mutate, why):
    good = png.encode(2, 2, b"\x00" * 16)
    with pytest.raises(png.PngError):
        png.decode(mutate(good))


def test_interlaced_and_oversized_are_refused():
    with pytest.raises(png.PngError, match="interlac"):
        png.decode(make_png(1, 1, 6, 8, [b"\0\0\0\0"], interlace=1))

    def chunk(t, body):
        return struct.pack(">I", len(body)) + t + body + struct.pack(">I", zlib.crc32(t + body))
    huge = (png.SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", 100000, 1, 8, 6, 0, 0, 0))
            + chunk(b"IEND", b""))
    with pytest.raises(png.PngError, match="accepts up to"):
        png.decode(huge)


def test_matches_pillow_when_available():
    Image = pytest.importorskip("PIL.Image")
    import io
    for mode in ("RGBA", "RGB", "L", "LA", "P", "1"):
        im = Image.new("RGBA", (9, 6))
        im.putdata([(x * 28, y * 40, (x * y) % 255, 255 - x * 20) for y in range(6) for x in range(9)])
        im = im.convert(mode)
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=True)
        ours = png.decode(buf.getvalue())
        assert ours.rgba == im.convert("RGBA").tobytes(), mode


# -- canvas ---------------------------------------------------------------- #
def test_canvas_fill_blit_crop_scale_clip():
    c = Canvas(4, 3, (0, 0, 0, 255))
    c.fill_rect(-2, 1, 4, 10, (255, 0, 0, 255))           # clipped
    assert c.pixel(0, 1) == (255, 0, 0, 255) and c.pixel(2, 1) == (0, 0, 0, 255)
    s = Canvas(2, 2, (0, 255, 0, 255))
    c.blit(s, 3, 2)                                        # only one pixel lands
    assert c.pixel(3, 2) == (0, 255, 0, 255) and c.pixel(3, 1) == (0, 0, 0, 255)
    assert c.crop(3, 2, 2, 2).pixel(0, 0) == (0, 255, 0, 255)
    big = s.scaled(3)
    assert (big.width, big.height) == (6, 6) and big.pixel(5, 5) == (0, 255, 0, 255)
    assert Canvas.from_png(c.to_png()) == c


def test_over_compositing():
    assert over((255, 0, 0, 255), (0, 0, 255, 255)) == (255, 0, 0, 255)
    assert over((255, 0, 0, 0), (0, 0, 255, 255)) == (0, 0, 255, 255)
    r, g, b, a = over((255, 0, 0, 128), (0, 0, 255, 255))
    assert a == 255 and 120 <= r <= 135 and 120 <= b <= 135


def test_nc01_matches_the_menu_hook_layout():
    c = Canvas(3, 2, (1, 2, 3, 4))
    data = encode_nc01(c)
    assert data[:4] == b"NC01" and struct.unpack_from("<II", data, 4) == (3, 2)
    assert len(data) == 12 + 3 * 2 * 4
    assert decode_nc01(data) == c
    with pytest.raises(ValueError):
        encode_nc01(Canvas(257, 1))
    with pytest.raises(ValueError):
        decode_nc01(data[:-1])


# -- stock font ------------------------------------------------------------ #
def test_stock_font_covers_printable_ascii_and_menu_symbols():
    f = stock_font()
    for cp in range(0x20, 0x7F):
        assert f.has(cp), chr(cp)
    for ch in "▶◀▲▼✓●○…‹›°":
        assert f.has(ord(ch)), ch
    assert f.has(MISSING)
    assert all(len(rows) <= 9 for rows in GLYPH_ROWS.values())
    assert f.glyph(ord("A")).canvas.pixel(0, 1)[3] == 255      # '#' is ink, '.' is not
    assert f.glyph(ord("A")).canvas.pixel(0, 0)[3] == 0
