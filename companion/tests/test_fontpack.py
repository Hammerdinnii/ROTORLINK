"""Font packs: format validation, safe import, integrity, fallback, text drawing."""
import json
import os
import zipfile

import pytest

from opendj.osd import fontpack as fp
from opendj.osd import png
from opendj.osd.canvas import Canvas
from opendj.osd.fontpack import FontPackError
from opendj.osd.fonts import STOCK_ID, FontStore
from opendj.osd.stockfont import stock_font
from opendj.osd.text import ELLIPSIS, TextRenderer

CW, CH = 8, 12
INK = (255, 255, 255, 255)


def sheet(columns, rows, ink_cells, color=INK):
    """A sheet of CWxCH cells; cells listed in ink_cells get a 2x2 dot (or a full block)."""
    c = Canvas(columns * CW, rows * CH)
    for i in ink_cells:
        x, y = (i % columns) * CW, (i // columns) * CH
        c.fill_rect(x + 1, y + 2, 4, 6, color)
    return c


def make_pack(root, manifest_over=None, ink=range(0, 26), columns=8, rows=4, first=65, extra=None):
    root.mkdir(parents=True, exist_ok=True)
    (root / "glyphs.png").write_bytes(sheet(columns, rows, ink).to_png())
    m = {"format": fp.FORMAT, "id": "test-pack", "name": "Test Pack", "kind": "mask",
         "cell": [CW, CH], "baseline": 9, "spacing": 1,
         "sheets": [{"file": "glyphs.png", "columns": columns, "first": first}]}
    m.update(manifest_over or {})
    (root / "font.json").write_text(json.dumps(m), encoding="utf-8")
    for name, data in (extra or {}).items():
        (root / name).write_bytes(data)
    return root


# -- loading + validation ----------------------------------------------------- #
def test_load_sheet_pack_maps_cells_to_codepoints(tmp_path):
    f = fp.load(make_pack(tmp_path / "p"), verify=False)
    assert f.id == "test-pack" and f.kind == "mask"
    assert f.has(ord("A")) and f.has(ord("Z"))
    assert not f.has(ord("[")), "a fully transparent cell is not a glyph"
    g = f.glyph(ord("A"))
    assert (g.canvas.width, g.canvas.height) == (CW, CH) and g.advance == CW + 1
    assert g.canvas.pixel(2, 3) == (255, 255, 255, 255)


def test_luma_mask_and_colour_kinds(tmp_path):
    root = tmp_path / "p"
    make_pack(root, {"mask_from": "luma"})
    opaque = sheet(8, 4, range(26))
    opaque.buf[3::4] = b"\xff" * (len(opaque.buf) // 4)       # white glyphs on opaque black
    (root / "glyphs.png").write_bytes(opaque.to_png())
    f = fp.load(root, verify=False)
    assert f.glyph(ord("A")).canvas.pixel(0, 0)[3] == 0       # black -> no coverage
    assert f.glyph(ord("A")).canvas.pixel(2, 3)[3] > 250
    make_pack(root, {"kind": "color"})
    assert fp.load(root, verify=False).glyph(ord("A")).canvas.pixel(2, 3) == INK


def test_single_glyph_files_override_and_advance(tmp_path):
    dot = Canvas(5, 5, INK)
    root = make_pack(tmp_path / "p", {"glyphs": {"U+2713": "check.png", "A": "check.png"},
                                      "advance": {"B": 3}},
                     extra={"check.png": dot.to_png()})
    f = fp.load(root, verify=False)
    assert f.glyph(0x2713).canvas.width == 5
    assert f.glyph(ord("A")).canvas.width == 5               # file beats the sheet
    assert f.glyph(ord("B")).advance == 3 + 1


@pytest.mark.parametrize("over,needle", [
    ({"format": "nope"}, "format"),
    ({"id": "Bad Id"}, "'id'"),
    ({"id": "stock"}, "'id'"),
    ({"cell": [2, 12]}, "'cell'"),
    ({"cell": [8]}, "'cell'"),
    ({"kind": "rainbow"}, "'kind'"),
    ({"baseline": 99}, "'baseline'"),
    ({"sheets": [], "glyphs": {}}, "nothing to draw"),
    ({"sheets": [{"file": "../glyphs.png", "columns": 8}]}, "not allowed"),
    ({"sheets": [{"file": "/etc/passwd.png", "columns": 8}]}, "not allowed"),
    ({"sheets": [{"file": "sub\\x.png", "columns": 8}]}, "not allowed"),
    ({"sheets": [{"file": "missing.png", "columns": 8}]}, "missing"),
    ({"sheets": [{"file": "glyphs.png", "columns": 7}]}, "not 7 columns"),
    ({"glyphs": {"U+0007": "glyphs.png"}}, "printable"),
])
def test_invalid_manifests_are_refused_with_a_reason(tmp_path, over, needle):
    root = make_pack(tmp_path / "p", over)
    with pytest.raises(FontPackError) as ei:
        fp.load(root, verify=False)
    assert needle in ei.value.message
    assert ei.value.hint


def test_symlinked_glyph_file_is_refused(tmp_path):
    outside = tmp_path / "outside.png"
    outside.write_bytes(sheet(8, 4, range(26)).to_png())
    root = make_pack(tmp_path / "p")
    (root / "glyphs.png").unlink()
    try:
        os.symlink(outside, root / "glyphs.png")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    with pytest.raises(FontPackError, match="plain file"):
        fp.load(root, verify=False)


def test_guess_sheet_layouts():
    assert fp.guess_sheet_layout(16 * 24, 16 * 36) == (24, 36, 16, 0)
    assert fp.guess_sheet_layout(24, 36 * 256) == (24, 36, 1, 0)
    assert fp.guess_sheet_layout(24, 36 * 512) == (24, 36, 1, 0)
    assert fp.guess_sheet_layout(100, 37) is None


# -- the store ---------------------------------------------------------------- #
@pytest.fixture
def store(tmp_path):
    return FontStore(tmp_path / "fonts")


def test_import_folder_writes_sums_and_loads(store, tmp_path):
    info = store.import_path(make_pack(tmp_path / "src", extra={"LICENSE": b"CC0"}))
    assert info.ok and info.id == "test-pack"
    dest = store.root / "test-pack"
    assert sorted(p.name for p in dest.iterdir()) == ["LICENSE", "SHA256SUMS.txt", "font.json", "glyphs.png"]
    assert store.load("test-pack").has(ord("Q"))
    assert [p.id for p in store.list()] == [STOCK_ID, "test-pack"]


def test_tampered_pack_falls_back_to_stock_with_a_reason(store, tmp_path):
    store.import_path(make_pack(tmp_path / "src"))
    store.load("test-pack")                                  # cached
    (store.root / "test-pack" / "glyphs.png").write_bytes(sheet(8, 4, [0]).to_png())
    font, warn = store.resolve("test-pack")
    assert font is stock_font() and "changed or is damaged" in warn
    row = [p for p in store.list() if p.id == "test-pack"][0]
    assert not row.ok and "changed" in row.detail


def test_resolve_unknown_or_stock(store):
    assert store.resolve(STOCK_ID) == (stock_font(), None)
    assert store.resolve("") == (stock_font(), None)
    font, warn = store.resolve("nope")
    assert font is stock_font() and "not installed" in warn


def test_failed_import_leaves_nothing_and_keeps_the_old_pack(store, tmp_path):
    store.import_path(make_pack(tmp_path / "good"))
    bad = make_pack(tmp_path / "bad", {"cell": [8, 13]})     # sheet no longer a whole number of cells
    with pytest.raises(FontPackError):
        store.import_path(bad)
    assert store.ids() == ["test-pack"] and store.load("test-pack").has(ord("A"))
    assert not [p for p in store.root.iterdir() if p.name.startswith(".")]


def test_import_zip_with_top_folder(store, tmp_path):
    src = make_pack(tmp_path / "src")
    z = tmp_path / "pack.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for p in src.iterdir():
            zf.write(p, f"Test Pack/{p.name}")
    assert store.import_path(z).id == "test-pack"


@pytest.mark.parametrize("entry", ["../evil.png", "/abs/font.json", "C:/x/font.json", "a\\b.png"])
def test_zip_with_unsafe_paths_is_refused(store, tmp_path, entry):
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr(entry, b"x")
    with pytest.raises(FontPackError, match="unsafe path"):
        store.import_path(z)
    assert not (tmp_path / "evil.png").exists()


def test_zip_with_a_link_is_refused(store, tmp_path):
    z = tmp_path / "link.zip"
    with zipfile.ZipFile(z, "w") as zf:
        info = zipfile.ZipInfo("font.json")
        info.external_attr = 0o120777 << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(FontPackError, match="link"):
        store.import_path(z)


def test_zip_size_cap(store, tmp_path, monkeypatch):
    import opendj.osd.fonts as fonts_mod
    monkeypatch.setattr(fonts_mod, "MAX_ZIP_BYTES", 1000)
    z = tmp_path / "big.zip"
    with zipfile.ZipFile(z, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("font.json", b"0" * 5000)
    with pytest.raises(FontPackError, match="unpacks to more"):
        store.import_path(z)


def test_import_lone_sheet_guesses_a_16x16_grid(store, tmp_path):
    s = sheet(16, 16, [65, 66, 0x41 + 25])
    s.fill_rect(0, 0, 2, 2, (0, 0, 0, 255))                  # a black outline pixel -> colour kind
    p = tmp_path / "Europa HD.png"
    p.write_bytes(s.to_png())
    info = store.import_path(p)
    assert info.id == "europa-hd"
    f = store.load("europa-hd")
    assert f.kind == "color" and f.has(ord("A")) and f.has(ord("Z"))   # index == code


def test_import_lone_sheet_needs_a_cell_size_when_unguessable(store, tmp_path):
    p = tmp_path / "odd.png"
    p.write_bytes(png.encode(30, 7, b"\xff" * 30 * 7 * 4))
    with pytest.raises(FontPackError) as ei:
        store.import_path(p)
    assert "cell size" in ei.value.hint


def test_remove_and_stock_is_permanent(store, tmp_path):
    store.import_path(make_pack(tmp_path / "src"))
    store.remove("test-pack")
    assert store.ids() == []
    with pytest.raises(FontPackError):
        store.remove(STOCK_ID)


# -- text rendering ------------------------------------------------------------ #
def test_text_falls_back_per_glyph_and_measures(tmp_path):
    f = fp.load(make_pack(tmp_path / "p", ink=range(0, 3)), verify=False)    # only A, B, C
    r = TextRenderer(f, scale=2)
    assert r.measure("AB") == 2 * (CW + 1) * 2
    w_stock = r.measure("Z")
    assert w_stock == stock_font().glyph(ord("Z")).advance * r.fb_scale
    bg = (10, 10, 10, 255)
    c = Canvas(200, r.line_height, bg)
    width = r.draw(c, 0, 0, "AZ", (255, 0, 0, 255), bg)
    assert width == r.measure("AZ")
    reds = [c.pixel(x, y) for y in range(c.height) for x in range(c.width) if c.pixel(x, y)[0] > 200]
    assert reds, "both the pack glyph and the stock fallback drew ink"
    assert all(px[3] == 255 for px in reds)


def test_fit_adds_an_ellipsis_and_uppercase_only(tmp_path):
    r = TextRenderer(stock_font(), scale=1)
    assert r.fit("short", 100) == "short"
    cut = r.fit("a very long label indeed", 60)
    assert cut.endswith(ELLIPSIS) and r.measure(cut) <= 60
    f = fp.load(make_pack(tmp_path / "p", {"uppercase_only": True}), verify=False)
    r2 = TextRenderer(f)
    assert r2.measure("abc") == r2.measure("ABC")


def test_for_height_picks_the_nearest_integer_scale():
    assert TextRenderer.for_height(stock_font(), 36).scale == 4
    assert TextRenderer.for_height(stock_font(), 3).scale == 1
