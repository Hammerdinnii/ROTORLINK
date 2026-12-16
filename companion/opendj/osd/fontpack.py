"""The OPENDJ font pack format: PNG glyphs + a JSON metrics file.

A pack is a folder::

    europa/
      font.json          # metrics + where each glyph is (required)
      glyphs.png         # one or more glyph sheets and/or single-glyph PNGs
      SHA256SUMS.txt     # written by OPENDJ on import; checked on every load
      LICENSE            # optional, kept with the pack

``font.json`` (version 1)::

    {
      "format": "opendj-font/1",
      "id": "europa",                     # [a-z0-9][a-z0-9_-]{0,39}
      "name": "Europa",
      "author": "…", "license": "CC-BY-4.0", "description": "…",   # optional
      "kind": "mask",                     # "mask": coverage, tinted by the theme
                                          # "color": RGBA glyphs drawn as they are
      "mask_from": "alpha",               # mask packs: coverage from "alpha" or "luma"
      "cell": [24, 36],                   # glyph cell (px) used to slice sheets
      "baseline": 28,                     # optional: px from the cell top (default 80 %)
      "line_height": 40,                  # optional: default = cell height
      "spacing": 2,                       # optional: extra px after each glyph
      "uppercase_only": false,            # e.g. Betaflight-style sheets
      "sheets": [
        {"file": "glyphs.png", "columns": 16, "first": 32},   # cell i -> first + i ("U+0020" too)
        {"file": "arrows.png", "columns": 4, "codepoints": ["U+25B6", "▼"]}
      ],
      "glyphs":  {"U+2713": "check.png"}, # optional single-glyph PNGs (override sheets)
      "advance": {"I": 14}                # optional per-glyph advance (proportional fonts)
    }

Rules the loader enforces (it fails closed with a :class:`FontPackError` that
says what is wrong and how to fix it):

- every referenced file is a plain relative name inside the pack: no absolute
  paths, ``..``, backslashes or links out of the folder;
- sizes are bounded (cell 4..128 px, at most 2048 glyphs, 64 files, 8 MB per
  PNG, 16 Mpx decoded in all), so a hostile pack costs bounded memory;
- a sheet's size must be a whole number of cells;
- a cell that is fully transparent is **not** a glyph (the stock font draws that
  character instead), except the space characters.

Codepoints are written ``"U+0041"`` or as the character itself (``"A"``).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from ..core.errors import OpendjError
from . import png
from .canvas import Canvas

FORMAT = "opendj-font/1"
MANIFEST = "font.json"
SUMS = "SHA256SUMS.txt"

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,79}\.png$")

MIN_CELL, MAX_CELL = 4, 128
MAX_GLYPHS = 2048
MAX_FILES = 64
MAX_PNG_BYTES = 8 * 1024 * 1024
MAX_TOTAL_PIXELS = 16 * 1024 * 1024
MAX_MANIFEST_BYTES = 256 * 1024
BLANK_OK = {0x20, 0xA0, 0x3000}          # characters that are blank on purpose


class FontPackError(OpendjError):
    """A font pack is invalid, damaged, or could not be imported."""
    default_hint = ("Fix the pack (see docs/legacy/MENU_AND_FONTS.md, 'Font pack format') or pick "
                    "another one. OPENDJ draws text with its stock font meanwhile.")


@dataclass
class Glyph:
    canvas: Canvas        # mask fonts: white RGB, alpha = coverage; colour fonts: RGBA
    advance: int          # px to the next glyph (already includes the pack's spacing)


@dataclass
class Font:
    """A loaded, validated font. Read-only once built."""
    id: str
    name: str
    kind: str                       # "mask" | "color"
    cell_w: int
    cell_h: int
    baseline: int
    line_height: int
    spacing: int
    glyphs: Dict[int, Glyph] = field(default_factory=dict)
    uppercase_only: bool = False
    author: str = ""
    license: str = ""
    description: str = ""
    source: str = ""                # folder it was loaded from, or "built-in"
    sha256: str = ""                # hash of the pack's SHA256SUMS (identity of this exact pack)

    def glyph(self, cp: int) -> Optional[Glyph]:
        return self.glyphs.get(cp)

    def has(self, cp: int) -> bool:
        return cp in self.glyphs

    def summary(self) -> str:
        return f"{self.name} ({self.kind}, {self.cell_w}x{self.cell_h}, {len(self.glyphs)} glyphs)"


# --------------------------------------------------------------------------- #
# Small parsers
# --------------------------------------------------------------------------- #
def parse_codepoint(key) -> int:
    """``"U+0041"`` / ``"A"`` / ``65`` -> 65. Raises ValueError."""
    if isinstance(key, int) and not isinstance(key, bool):
        cp = key
    elif isinstance(key, str) and re.fullmatch(r"[Uu]\+[0-9A-Fa-f]{1,6}", key):
        cp = int(key[2:], 16)
    elif isinstance(key, str) and len(key) == 1:
        cp = ord(key)
    else:
        raise ValueError(f"{key!r} is not a codepoint (write 'U+0041' or the character)")
    if not (0x20 <= cp <= 0x10FFFF) or 0x7F <= cp <= 0x9F or 0xD800 <= cp <= 0xDFFF:
        raise ValueError(f"U+{cp:04X} is not a printable character")
    return cp


def _err(pack: str, msg: str, hint: Optional[str] = None) -> FontPackError:
    return FontPackError(f"Font pack '{pack}': {msg}", hint)


def safe_member(root: Path, name, pack: str) -> Path:
    """Resolve a file named by the manifest, refusing anything outside ``root``."""
    if not isinstance(name, str) or not FILE_RE.match(name) or ".." in name:
        raise _err(pack, f"file name {name!r} is not allowed",
                   "Use a plain PNG file name inside the pack folder, e.g. 'glyphs.png'.")
    p = root / name
    try:
        resolved = p.resolve(strict=True)
    except OSError:
        raise _err(pack, f"file '{name}' is missing") from None
    if resolved.parent != root.resolve() or not resolved.is_file() or p.is_symlink():
        raise _err(pack, f"file '{name}' is not a plain file inside the pack")
    if resolved.stat().st_size > MAX_PNG_BYTES:
        raise _err(pack, f"file '{name}' is larger than {MAX_PNG_BYTES // (1024 * 1024)} MB")
    return resolved


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 16), b""):
            h.update(block)
    return h.hexdigest()


def read_sums(root: Path) -> Dict[str, str]:
    sums = {}
    for line in (root / SUMS).read_text(encoding="utf-8").splitlines():
        t = line.split()
        if len(t) == 2:
            sums[t[1].lstrip("*")] = t[0].lower()
    return sums


def write_sums(root: Path, names: Iterable[str]) -> str:
    """Write ``SHA256SUMS.txt`` for ``names`` (plus font.json); return its own hash."""
    names = sorted(set(names) | {MANIFEST})
    text = "".join(f"{sha256_file(root / n)} *{n}\n" for n in names)
    (root / SUMS).write_text(text, encoding="utf-8")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def verify_sums(root: Path, pack: str) -> str:
    """Check every file against ``SHA256SUMS.txt``; return the list's own hash."""
    try:
        text = (root / SUMS).read_text(encoding="utf-8")
        sums = read_sums(root)
    except OSError:
        raise _err(pack, "its SHA256SUMS.txt is missing",
                   "Import the pack again from its original download.") from None
    if MANIFEST not in sums:
        raise _err(pack, "its SHA256SUMS.txt does not list font.json")
    for name, want in sums.items():
        path = root / name
        if not path.is_file() or sha256_file(path) != want:
            raise _err(pack, f"'{name}' changed or is damaged since it was imported",
                       "Import the pack again from its original download.")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Manifest
# --------------------------------------------------------------------------- #
@dataclass
class Manifest:
    id: str
    name: str
    kind: str
    mask_from: str
    cell_w: int
    cell_h: int
    baseline: int
    line_height: int
    spacing: int
    uppercase_only: bool
    sheets: List[dict]
    glyph_files: Dict[int, str]
    advance: Dict[int, int]
    author: str = ""
    license: str = ""
    description: str = ""

    def files(self) -> List[str]:
        return sorted({s["file"] for s in self.sheets} | set(self.glyph_files.values()))


def _int(raw: dict, key: str, lo: int, hi: int, pack: str, default=None) -> int:
    v = raw.get(key, default)
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        raise _err(pack, f"'{key}' must be a whole number from {lo} to {hi}")
    return v


def _text(raw: dict, key: str, pack: str, limit: int = 200) -> str:
    v = raw.get(key, "")
    if not isinstance(v, str) or len(v) > limit:
        raise _err(pack, f"'{key}' must be text of at most {limit} characters")
    return v


def parse_manifest(raw, pack_hint: str = "?") -> Manifest:
    """Validate a decoded ``font.json``. Raises :class:`FontPackError`."""
    if not isinstance(raw, dict):
        raise _err(pack_hint, "font.json must contain a JSON object")
    if raw.get("format") != FORMAT:
        raise _err(pack_hint, f"font.json 'format' must be \"{FORMAT}\"")
    pid = raw.get("id")
    if not isinstance(pid, str) or not ID_RE.match(pid) or pid == "stock":
        raise _err(pack_hint, "'id' must be 1-40 lowercase letters, digits, '-' or '_' (not 'stock')")
    pack = pid
    name = _text(raw, "name", pack, 60) or pid
    kind = raw.get("kind", "mask")
    if kind not in ("mask", "color"):
        raise _err(pack, "'kind' must be \"mask\" or \"color\"")
    mask_from = raw.get("mask_from", "alpha")
    if mask_from not in ("alpha", "luma"):
        raise _err(pack, "'mask_from' must be \"alpha\" or \"luma\"")
    cell = raw.get("cell")
    if (not isinstance(cell, list) or len(cell) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in cell)
            or not all(MIN_CELL <= v <= MAX_CELL for v in cell)):
        raise _err(pack, f"'cell' must be [width, height], each {MIN_CELL}..{MAX_CELL} px")
    cw, ch = cell
    baseline = _int(raw, "baseline", 1, ch, pack, default=max(1, round(ch * 0.8)))
    line_height = _int(raw, "line_height", ch, 2 * MAX_CELL, pack, default=ch)
    spacing = _int(raw, "spacing", -cw // 2, MAX_CELL, pack, default=0)
    upper = raw.get("uppercase_only", False)
    if not isinstance(upper, bool):
        raise _err(pack, "'uppercase_only' must be true or false")

    sheets_raw = raw.get("sheets", [])
    if not isinstance(sheets_raw, list):
        raise _err(pack, "'sheets' must be a list")
    sheets = []
    for i, s in enumerate(sheets_raw):
        if not isinstance(s, dict) or not isinstance(s.get("file"), str):
            raise _err(pack, f"sheet #{i + 1} needs a 'file'")
        cols = _int(s, "columns", 1, 256, pack)
        entry = {"file": s["file"], "columns": cols}
        if "codepoints" in s:
            cps = s["codepoints"]
            if not isinstance(cps, list) or not cps or len(cps) > MAX_GLYPHS:
                raise _err(pack, f"sheet #{i + 1}: 'codepoints' must be a non-empty list")
            try:
                entry["codepoints"] = [parse_codepoint(c) for c in cps]
            except ValueError as exc:
                raise _err(pack, f"sheet #{i + 1}: {exc}") from None
        else:
            first = s.get("first", 32)
            if isinstance(first, str):           # "U+0020" reads better in a manifest
                m = re.fullmatch(r"[Uu]\+([0-9A-Fa-f]{1,6})", first.strip())
                if not m or int(m.group(1), 16) > 0x10FFFF:
                    raise _err(pack, f"sheet #{i + 1}: 'first' must be a number or U+XXXX")
                entry["first"] = int(m.group(1), 16)
            else:
                entry["first"] = _int(s, "first", 0, 0x10FFFF, pack, default=32)
            if "count" in s:
                entry["count"] = _int(s, "count", 1, MAX_GLYPHS, pack)
        sheets.append(entry)

    glyph_files: Dict[int, str] = {}
    graw = raw.get("glyphs", {})
    if not isinstance(graw, dict):
        raise _err(pack, "'glyphs' must map codepoints to PNG file names")
    for k, v in graw.items():
        try:
            glyph_files[parse_codepoint(k)] = v
        except ValueError as exc:
            raise _err(pack, f"'glyphs': {exc}") from None
    advance: Dict[int, int] = {}
    araw = raw.get("advance", {})
    if not isinstance(araw, dict):
        raise _err(pack, "'advance' must map codepoints to widths in px")
    for k, v in araw.items():
        try:
            cp = parse_codepoint(k)
        except ValueError as exc:
            raise _err(pack, f"'advance': {exc}") from None
        if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 2 * MAX_CELL:
            raise _err(pack, f"'advance' for U+{cp:04X} must be 0..{2 * MAX_CELL} px")
        advance[cp] = v
    if not sheets and not glyph_files:
        raise _err(pack, "it has no 'sheets' and no 'glyphs': there is nothing to draw")
    m = Manifest(id=pid, name=name, kind=kind, mask_from=mask_from, cell_w=cw, cell_h=ch,
                 baseline=baseline, line_height=line_height, spacing=spacing, uppercase_only=upper,
                 sheets=sheets, glyph_files=glyph_files, advance=advance,
                 author=_text(raw, "author", pack), license=_text(raw, "license", pack),
                 description=_text(raw, "description", pack, 500))
    if len(m.files()) > MAX_FILES:
        raise _err(pack, f"it references more than {MAX_FILES} files")
    return m


def read_manifest(root: Path) -> Manifest:
    root = Path(root)
    path = root / MANIFEST
    try:
        if path.stat().st_size > MAX_MANIFEST_BYTES:
            raise _err(root.name, "font.json is too large")
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise _err(root.name, "there is no font.json in the folder",
                   "A font pack is a folder with font.json and PNG files; to use a single "
                   "glyph sheet, import the PNG and give its cell size.") from None
    except (OSError, ValueError) as exc:
        raise _err(root.name, f"font.json could not be read ({exc})") from None
    return parse_manifest(raw, pack_hint=root.name)


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def _normalise(cell: Canvas, kind: str, mask_from: str) -> Tuple[Canvas, bool]:
    """Mask glyphs -> white + coverage alpha. Returns (canvas, has_ink)."""
    buf = cell.buf
    if kind == "color":
        return cell, any(buf[3::4])
    if mask_from == "alpha":
        cov = bytes(buf[3::4])
    else:   # luma, scaled by alpha (a white glyph on black, or on transparent)
        cov = bytes((r * 54 + g * 183 + b * 19) * a // (256 * 255)
                    for r, g, b, a in zip(buf[0::4], buf[1::4], buf[2::4], buf[3::4]))
    out = bytearray(b"\xff" * len(buf))
    out[3::4] = cov
    return Canvas.from_rgba(cell.width, cell.height, out), any(cov)


def load(root, verify: bool = True) -> Font:
    """Load and validate the pack in ``root``. Raises :class:`FontPackError`.

    ``verify`` checks ``SHA256SUMS.txt`` first (always on for packs in the
    store; off only while importing a pack that has no list yet)."""
    root = Path(root)
    m = read_manifest(root)
    digest = verify_sums(root, m.id) if verify else ""
    glyphs: Dict[int, Glyph] = {}
    pixels = 0

    def img_of(name: str) -> Canvas:
        nonlocal pixels
        path = safe_member(root, name, m.id)
        try:
            img = png.read(path)
        except png.PngError as exc:
            raise _err(m.id, f"'{name}': {exc}") from None
        pixels += img.width * img.height
        if pixels > MAX_TOTAL_PIXELS:
            raise _err(m.id, "its images are too large in total")
        return Canvas.from_rgba(img.width, img.height, img.rgba)

    def put(cp: int, cell: Canvas) -> None:
        canvas, ink = _normalise(cell, m.kind, m.mask_from)
        if not ink and cp not in BLANK_OK:
            return                                   # empty cell: the stock font covers it
        adv = m.advance.get(cp, canvas.width) + m.spacing
        glyphs[cp] = Glyph(canvas, max(0, adv))
        if len(glyphs) > MAX_GLYPHS:
            raise _err(m.id, f"it has more than {MAX_GLYPHS} glyphs")

    for i, s in enumerate(m.sheets):
        sheet = img_of(s["file"])
        cols = s["columns"]
        if sheet.width != cols * m.cell_w or sheet.height % m.cell_h:
            raise _err(m.id, f"sheet '{s['file']}' is {sheet.width}x{sheet.height}, which is not "
                             f"{cols} columns of {m.cell_w}x{m.cell_h} cells",
                       "Check 'cell' and 'columns' in font.json against the image.")
        cells = cols * (sheet.height // m.cell_h)
        cps = s.get("codepoints")
        if cps is not None:
            if len(cps) > cells:
                raise _err(m.id, f"sheet '{s['file']}' lists {len(cps)} codepoints but has {cells} cells")
        else:
            n = min(cells, s.get("count", cells))
            cps = []
            for k in range(n):
                cp = s["first"] + k
                if 0x20 <= cp <= 0x10FFFF and not (0x7F <= cp <= 0x9F) and not (0xD800 <= cp <= 0xDFFF):
                    cps.append(cp)
                else:
                    cps.append(None)                 # control slots in index==code sheets
        for k, cp in enumerate(cps):
            if cp is None:
                continue
            x, y = (k % cols) * m.cell_w, (k // cols) * m.cell_h
            put(cp, sheet.crop(x, y, m.cell_w, m.cell_h))

    for cp, name in sorted(m.glyph_files.items()):
        img = img_of(name)
        if not (1 <= img.width <= MAX_CELL and 1 <= img.height <= MAX_CELL):
            raise _err(m.id, f"glyph '{name}' must be at most {MAX_CELL} px a side")
        glyphs.pop(cp, None)
        put(cp, img)

    if not glyphs:
        raise _err(m.id, "none of its cells contain a glyph")
    return Font(id=m.id, name=m.name, kind=m.kind, cell_w=m.cell_w, cell_h=m.cell_h,
                baseline=m.baseline, line_height=m.line_height, spacing=m.spacing, glyphs=glyphs,
                uppercase_only=m.uppercase_only, author=m.author, license=m.license,
                description=m.description, source=str(root), sha256=digest)


# --------------------------------------------------------------------------- #
# A manifest for a lone glyph sheet
# --------------------------------------------------------------------------- #
def guess_sheet_layout(width: int, height: int) -> Optional[Tuple[int, int, int, int]]:
    """Guess ``(cell_w, cell_h, columns, first)`` for a common OSD sheet layout:
    a 16x16 grid (index == character code, ``first`` 0), or a single column of
    256 or 512 glyphs (index == code). None when no layout fits."""
    if width % 16 == 0 and height % 16 == 0 and MIN_CELL <= width // 16 <= MAX_CELL \
            and MIN_CELL <= height // 16 <= MAX_CELL:
        return width // 16, height // 16, 16, 0
    # A single column fits 256 or 512 glyphs alike when the height allows both:
    # OSD glyph cells are about 2:3 (12x18, 24x36, 36x54), so take the closer one.
    fits = [height // count for count in (256, 512)
            if height % count == 0 and MIN_CELL <= width <= MAX_CELL
            and MIN_CELL <= height // count <= MAX_CELL]
    if fits:
        ch = min(fits, key=lambda h: abs(h / width - 1.5))
        return width, ch, 1, 0
    return None


def sheet_manifest(pack_id: str, name: str, file: str, cell: Tuple[int, int], columns: int,
                   first: int = 32, kind: str = "color", uppercase_only: bool = False) -> dict:
    return {"format": FORMAT, "id": pack_id, "name": name, "kind": kind,
            "mask_from": "alpha", "cell": [int(cell[0]), int(cell[1])],
            "uppercase_only": bool(uppercase_only),
            "sheets": [{"file": file, "columns": int(columns), "first": int(first)}]}


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9_-]+", "-", text.lower()).strip("-_")[:40]
    if not s or not s[0].isalnum():
        s = ("pack-" + s)[:40].rstrip("-_") or "pack"
    return "pack" if s == "stock" else s
