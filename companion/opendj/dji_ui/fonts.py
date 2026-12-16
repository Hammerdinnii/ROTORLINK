"""7-gate SFNT (.ttf / .otf / .ttc) font validator, built-in FPV TrueType builder & store.

Safety model:
- Every built-in or user-imported font must pass 7 strict SFNT checks before it is
  accepted into ``DjiFontStore`` or synced to ``/data/opendj/dji_ui/fonts/``:
  1. Regular file (symlinks refused).
  2. Bounded file size (512 B .. 16 MiB) so corrupt 0-byte or oversized files can
     never starve ``dji_glasses`` of memory.
  3. Valid SFNT/TTC magic (``0x00010000``, ``OTTO``, ``true``, or ``ttcf``).
  4. Bounded table directory (4..64 tables within file size).
  5. Required tables (``head``, ``hhea``, ``maxp``, ``cmap``) present and strictly
     in-bounds with non-zero length.
  6. Official TrueType/OpenType ``head.magicNumber == 0x5F0F3CF5``.
  7. SHA-256 digest recorded and verified on sync.
- On the goggles, ``hook_dji_theme.so`` re-runs the same 7 checks via raw ARM64
  syscalls in RAM and NEVER touches ``/system`` (``dm-verity`` stays intact).
"""
from __future__ import annotations

import hashlib
import re
import shutil
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from ..core.errors import OpendjError
from ..osd.stockfont import BASELINE, CELL_W, GLYPH_ROWS

SFNT_MIN_BYTES = 512
SFNT_MAX_BYTES = 16 * 1024 * 1024
SFNT_VALID_TAGS = (0x00010000, 0x4F54544F, 0x74727565)  # TrueType, 'OTTO', 'true'
TTC_TAG = 0x74746366                                     # 'ttcf'
HEAD_MAGIC = 0x5F0F3CF5
STOCK_DJI_FONT = "stock"

BUILTIN_DJI_FONTS: Tuple[Tuple[str, str, str], ...] = (
    (
        "rotorlink-tactical",
        "ROTORLINK Tactical HUD",
        "Crisp angular fighter-HUD TrueType vector font built for micro-OLED clarity.",
    ),
    (
        "rotorlink-mono",
        "ROTORLINK Telemetry Mono",
        "Fixed-width tabular telemetry font so live voltage, bitrate & latency numbers never jitter.",
    ),
    (
        "rotorlink-bold",
        "ROTORLINK High-Vis Bold",
        "Heavy high-contrast strokes for effortless peripheral reading in bright daylight.",
    ),
)


@dataclass(frozen=True)
class DjiFontInfo:
    id: str
    name: str
    builtin: bool
    path: Optional[Path]
    size_bytes: int = 0
    sha256: str = ""
    description: str = ""


def _slugify(raw: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", (raw or "").strip()).strip("-").lower()
    return (slug[:40] or "custom-font")


def validate_sfnt_bytes(data: bytes, label: str = "font") -> None:
    """Enforce the 7-gate SFNT (.ttf / .otf / .ttc) safety checks on ``data``."""
    size = len(data)
    if size < SFNT_MIN_BYTES:
        raise OpendjError(
            f"Refusing {label}: file is too small ({size} B) to be a valid TrueType/OpenType font.",
            hint="Choose a real .ttf or .otf font file (at least 512 bytes).",
        )
    if size > SFNT_MAX_BYTES:
        raise OpendjError(
            f"Refusing {label}: font file is {size // (1024 * 1024)} MiB (safety limit is 16 MiB).",
            hint="Use a standard desktop/UI .ttf or .otf font under 16 MiB so goggles RAM stays safe.",
        )

    sfnt_off = 0
    (tag,) = struct.unpack_from(">I", data, 0)
    if tag == TTC_TAG:
        if size < 16:
            raise OpendjError(f"Refusing {label}: truncated TrueType Collection header.")
        num_fonts, first_off = struct.unpack_from(">II", data, 8)
        if not (1 <= num_fonts <= 32) or first_off < 16 or first_off + 12 > size:
            raise OpendjError(f"Refusing {label}: invalid TrueType Collection directory.")
        sfnt_off = first_off
        (tag,) = struct.unpack_from(">I", data, sfnt_off)

    if tag not in SFNT_VALID_TAGS:
        raise OpendjError(
            f"Refusing {label}: unrecognized font header (0x{tag:08X}).",
            hint="Only validated TrueType (.ttf) and OpenType (.otf) SFNT fonts are allowed.",
        )

    (num_tables,) = struct.unpack_from(">H", data, sfnt_off + 4)
    if not (4 <= num_tables <= 64):
        raise OpendjError(f"Refusing {label}: invalid SFNT table count ({num_tables}).")
    dir_end = sfnt_off + 12 + num_tables * 16
    if dir_end > size:
        raise OpendjError(f"Refusing {label}: truncated SFNT table directory.")

    tables: Dict[bytes, Tuple[int, int]] = {}
    for i in range(num_tables):
        ent_off = sfnt_off + 12 + i * 16
        t_tag = data[ent_off : ent_off + 4]
        _csum, t_off, t_len = struct.unpack_from(">III", data, ent_off + 4)
        if t_len == 0:
            continue
        if t_off + t_len > size:
            raise OpendjError(
                f"Refusing {label}: SFNT table {t_tag.decode('latin1', 'replace')!r} "
                "extends past end of file (corrupt or truncated font)."
            )
        tables[t_tag] = (t_off, t_len)

    for req, min_len in ((b"head", 54), (b"hhea", 36), (b"maxp", 6), (b"cmap", 4)):
        if req not in tables or tables[req][1] < min_len:
            raise OpendjError(
                f"Refusing {label}: missing or truncated required SFNT table {req.decode('ascii')!r}."
            )

    head_off, _ = tables[b"head"]
    (magic,) = struct.unpack_from(">I", data, head_off + 12)
    if magic != HEAD_MAGIC:
        raise OpendjError(
            f"Refusing {label}: invalid SFNT head magic (0x{magic:08X} != 0x5F0F3CF5).",
            hint="The font file appears damaged. Export or download a clean .ttf / .otf copy.",
        )


def validate_sfnt_file(path: Path) -> bytes:
    """Validate ``path`` on disk (refusing symlinks) and return its verified bytes."""
    p = Path(path)
    if p.is_symlink():
        raise OpendjError(
            f"Refusing font '{p.name}': symbolic links are blocked for safety.",
            hint="Select a real .ttf or .otf file on disk.",
        )
    if not p.is_file():
        raise OpendjError(f"Font file not found: {p}")
    try:
        st_size = p.stat().st_size
    except OSError as exc:
        raise OpendjError(f"Cannot read font file '{p.name}': {exc}") from exc
    if st_size > SFNT_MAX_BYTES:
        raise OpendjError(
            f"Refusing '{p.name}': font file is {st_size // (1024 * 1024)} MiB (limit is 16 MiB)."
        )
    data = p.read_bytes()
    validate_sfnt_bytes(data, label=p.name)
    return data


# --------------------------------------------------------------------------- #
# Pure-Python deterministic TrueType (.ttf) SFNT builder for built-in fonts
# --------------------------------------------------------------------------- #
def _sfnt_checksum(block: bytes) -> int:
    padded = block + b"\x00" * ((4 - (len(block) & 3)) & 3)
    total = 0
    for (word,) in struct.iter_unpack(">I", padded):
        total = (total + word) & 0xFFFFFFFF
    return total


def _encode_glyf_contours(contours: List[List[Tuple[int, int]]]) -> bytes:
    if not contours:
        return b""
    xs = [pt[0] for c in contours for pt in c]
    ys = [pt[1] for c in contours for pt in c]
    xmin, ymin, xmax, ymax = min(xs), min(ys), max(xs), max(ys)

    end_pts: List[int] = []
    pts: List[Tuple[int, int]] = []
    for c in contours:
        pts.extend(c)
        end_pts.append(len(pts) - 1)

    out = bytearray(struct.pack(">hhhhh", len(contours), xmin, ymin, xmax, ymax))
    for ep in end_pts:
        out += struct.pack(">H", ep)
    out += struct.pack(">H", 0)  # zero hinting instructions
    out += b"\x01" * len(pts)    # flag bit 0 = on-curve point

    prev_x = 0
    for x, _ in pts:
        out += struct.pack(">h", x - prev_x)
        prev_x = x
    prev_y = 0
    for _, y in pts:
        out += struct.pack(">h", y - prev_y)
        prev_y = y

    if len(out) & 1:
        out += b"\x00"
    return bytes(out)


def _bitmap_to_contours(
    rows_str: Tuple[str, ...],
    cell_x: int,
    cell_y: int,
    pad_w: int,
    pad_h: int,
    slant: int,
    x_offset: int,
) -> List[List[Tuple[int, int]]]:
    """Convert a 5x9 glyph string matrix into clockwise TrueType filled rectangles."""
    contours: List[List[Tuple[int, int]]] = []
    for ry, row in enumerate(rows_str):
        if "#" not in row:
            continue
        y_top = (BASELINE - ry) * cell_y + pad_h
        y_bot = (BASELINE - 1 - ry) * cell_y - pad_h
        shear = ((BASELINE - ry) * slant) // max(1, BASELINE)
        col = 0
        while col < CELL_W:
            if row[col] != "#":
                col += 1
                continue
            c0 = col
            while col < CELL_W and row[col] == "#":
                col += 1
            c1 = col
            x0 = x_offset + c0 * cell_x - pad_w + shear
            x1 = x_offset + c1 * cell_x + pad_w + shear
            # Clockwise winding = filled exterior contour in TrueType non-zero rule
            contours.append([(x0, y_bot), (x0, y_top), (x1, y_top), (x1, y_bot)])
    return contours


def build_builtin_ttf(style_id: str) -> bytes:
    """Deterministically build one of ROTORLINK's 3 pre-tested AGPL-3.0 FPV .ttf fonts."""
    if style_id == "rotorlink-mono":
        family = "ROTORLINK Telemetry Mono"
        cell_x, cell_y, pad_w, pad_h, slant, adv, x_off = 104, 108, 3, 3, 0, 620, 50
        fixed_pitch = 1
        weight_class = 500
    elif style_id == "rotorlink-bold":
        family = "ROTORLINK High-Vis Bold"
        cell_x, cell_y, pad_w, pad_h, slant, adv, x_off = 108, 110, 20, 12, 0, 660, 54
        fixed_pitch = 0
        weight_class = 700
    else:
        family = "ROTORLINK Tactical HUD"
        cell_x, cell_y, pad_w, pad_h, slant, adv, x_off = 104, 108, 8, 5, 34, 620, 48
        fixed_pitch = 0
        weight_class = 600

    # Codepoints: .notdef (gid 0), ASCII 0x20..0x7E, plus telemetry symbols (° • ▲ ▼ ◀ ▶ ✓ › ‹)
    extra_cps = [0x00B0, 0x2022, 0x2039, 0x203A, 0x25B2, 0x25B6, 0x25BC, 0x25C0, 0x2713]
    codepoints = list(range(0x20, 0x7F)) + [cp for cp in extra_cps if cp in GLYPH_ROWS]
    codepoints.sort()

    glyf_chunks: List[bytes] = []
    loca_offsets: List[int] = [0]
    hmtx_entries: List[bytes] = []
    max_pts = 0
    max_contours = 0
    g_xmin, g_ymin, g_xmax, g_ymax = 0, -240, adv, 860

    # GID 0: .notdef box
    notdef_contours = [
        [(60, 0), (60, 740), (460, 740), (460, 0)],
        [(130, 70), (390, 70), (390, 670), (130, 670)],  # counter-clockwise inner cutout
    ]
    g0 = _encode_glyf_contours(notdef_contours)
    if len(g0) & 3:
        g0 += b"\x00" * (4 - (len(g0) & 3))
    glyf_chunks.append(g0)
    loca_offsets.append(len(g0))
    hmtx_entries.append(struct.pack(">HH", adv, 60))
    max_pts = 8
    max_contours = 2

    cp_to_gid: Dict[int, int] = {}
    for cp in codepoints:
        gid = len(hmtx_entries)
        cp_to_gid[cp] = gid
        rows_str = GLYPH_ROWS.get(cp, ())
        contours = _bitmap_to_contours(rows_str, cell_x, cell_y, pad_w, pad_h, slant, x_off)
        if not contours:
            glyf_chunks.append(b"")
            loca_offsets.append(loca_offsets[-1])
            hmtx_entries.append(struct.pack(">HH", adv if fixed_pitch or cp == 0x20 else adv // 2, 0))
            continue
        pts_count = sum(len(c) for c in contours)
        if pts_count > max_pts:
            max_pts = pts_count
        if len(contours) > max_contours:
            max_contours = len(contours)
        xs = [pt[0] for c in contours for pt in c]
        ys = [pt[1] for c in contours for pt in c]
        lsb = min(xs)
        g_xmin = min(g_xmin, min(xs))
        g_ymin = min(g_ymin, min(ys))
        g_xmax = max(g_xmax, max(xs))
        g_ymax = max(g_ymax, max(ys))
        glyph_adv = adv if fixed_pitch else max(340, min(adv + 40, max(xs) + x_off))
        g_blob = _encode_glyf_contours(contours)
        if len(g_blob) & 3:
            g_blob += b"\x00" * (4 - (len(g_blob) & 3))
        glyf_chunks.append(g_blob)
        loca_offsets.append(loca_offsets[-1] + len(g_blob))
        hmtx_entries.append(struct.pack(">Hh", glyph_adv, lsb))

    num_glyphs = len(hmtx_entries)
    glyf_table = b"".join(glyf_chunks)
    loca_table = b"".join(struct.pack(">I", off) for off in loca_offsets)
    hmtx_table = b"".join(hmtx_entries)

    # cmap format 4 (one segment per contiguous run + 0xFFFF sentinel)
    segs: List[Tuple[int, int, int]] = []
    i = 0
    while i < len(codepoints):
        s_cp = codepoints[i]
        s_gid = cp_to_gid[s_cp]
        e_cp = s_cp
        while (
            i + 1 < len(codepoints)
            and codepoints[i + 1] == e_cp + 1
            and cp_to_gid[codepoints[i + 1]] == s_gid + (e_cp + 1 - s_cp)
        ):
            i += 1
            e_cp = codepoints[i]
        segs.append((s_cp, e_cp, (s_gid - s_cp) & 0xFFFF))
        i += 1
    segs.append((0xFFFF, 0xFFFF, 1))
    seg_count = len(segs)
    search_range = 2 * (1 << (seg_count.bit_length() - 1))
    entry_sel = seg_count.bit_length() - 1
    range_shift = 2 * seg_count - search_range

    sub4 = bytearray(struct.pack(
        ">HHHHHHH",
        4,
        16 + 8 * seg_count,
        0,
        seg_count * 2,
        search_range,
        entry_sel,
        range_shift,
    ))
    for _, e_cp, _ in segs:
        sub4 += struct.pack(">H", e_cp)
    sub4 += struct.pack(">H", 0)
    for s_cp, _, _ in segs:
        sub4 += struct.pack(">H", s_cp)
    for _, _, delta in segs:
        sub4 += struct.pack(">H", delta)
    for _ in segs:
        sub4 += struct.pack(">H", 0)

    cmap_table = (
        struct.pack(">HH", 0, 2)
        + struct.pack(">HHI", 0, 3, 20)   # Unicode BMP
        + struct.pack(">HHI", 3, 1, 20)   # Windows Unicode BMP
        + bytes(sub4)
    )

    head_table = struct.pack(
        ">IIIIHHQQhhhhHHhhh",
        0x00010000,         # version 1.0
        0x00010000,         # fontRevision 1.0
        0,                  # checkSumAdjustment (filled after assembling SFNT)
        HEAD_MAGIC,         # 0x5F0F3CF5
        0x000B,             # flags
        1024,               # unitsPerEm
        0, 0,               # created, modified
        g_xmin, g_ymin, g_xmax, g_ymax,
        0x0001 if weight_class >= 700 else 0,
        8,                  # lowestRecPPEM
        2,                  # fontDirectionHint
        1,                  # indexToLocFormat = 1 (32-bit loca)
        0,                  # glyphDataFormat
    )

    hhea_table = struct.pack(
        ">IhhhHhhhhhhhhhhhH",
        0x00010000,
        860,                # ascender
        -220,               # descender
        64,                 # lineGap
        adv + 40,           # advanceWidthMax
        g_xmin,
        g_xmin,
        g_xmax,
        1, 0, 0,            # caretSlopeRise, Run, Offset
        0, 0, 0, 0,
        0,
        num_glyphs,
    )

    maxp_table = struct.pack(
        ">IH" + "H" * 13,
        0x00010000,
        num_glyphs,
        max_pts,
        max_contours,
        0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,
    )

    os2_table = struct.pack(
        ">HhHHHHhhhhhhhhhh10sIIII4sHHHhhhHHII",
        1,                  # version 1 (86 bytes)
        adv,
        weight_class,
        5,                  # usWidthClass = Medium
        0,                  # fsType = Installable
        600, 650, 0, 140,
        600, 650, 0, 480,
        50, 300,
        0,
        b"\x02\x0b\x06\x04\x02\x02\x02\x02\x02\x04" if not fixed_pitch
        else b"\x02\x0b\x06\x09\x02\x02\x02\x02\x02\x04",
        0x00000003, 0, 0, 0,
        b"RTRL",
        0x0020 if weight_class >= 700 else 0x0040,
        0x0020, 0x2713,
        860, -220, 64,
        880, 220,
        0x00000001, 0,
    )

    post_table = struct.pack(
        ">IIhhIIIII",
        0x00030000,         # format 3.0 (no PostScript glyph name bloat)
        0,
        -100, 50,
        fixed_pitch,
        0, 0, 0, 0,
    )

    ps_name = re.sub(r"[^A-Za-z0-9-]+", "", family)
    name_records_src = [
        (0, "Copyright (c) Hammerdinnii · ROTORLINK (AGPL-3.0-or-later)"),
        (1, family),
        (2, "Bold" if weight_class >= 700 else "Regular"),
        (3, f"ROTORLINK:{ps_name}:1.0"),
        (4, family),
        (5, "Version 1.0"),
        (6, ps_name),
    ]
    str_storage = bytearray()
    nrecs = bytearray()
    for name_id, text in name_records_src:
        enc = text.encode("utf-16-be")
        off = len(str_storage)
        str_storage += enc
        nrecs += struct.pack(">HHHHHH", 3, 1, 0x0409, name_id, len(enc), off)
    name_hdr = struct.pack(">HHH", 0, len(name_records_src), 6 + len(nrecs))
    name_table = name_hdr + bytes(nrecs) + bytes(str_storage)

    raw_tables: Dict[bytes, bytes] = {
        b"OS/2": os2_table,
        b"cmap": cmap_table,
        b"glyf": glyf_table,
        b"head": head_table,
        b"hhea": hhea_table,
        b"hmtx": hmtx_table,
        b"loca": loca_table,
        b"maxp": maxp_table,
        b"name": name_table,
        b"post": post_table,
    }

    sorted_tags = sorted(raw_tables.keys())
    nt = len(sorted_tags)
    sr = 16 * (1 << (nt.bit_length() - 1))
    es = nt.bit_length() - 1
    rs = nt * 16 - sr
    sfnt_hdr = struct.pack(">IHHHH", 0x00010000, nt, sr, es, rs)

    offset = 12 + 16 * nt
    dir_entries = bytearray()
    body = bytearray()
    head_body_pos = 0
    for tag in sorted_tags:
        tbl = raw_tables[tag]
        csum = _sfnt_checksum(tbl)
        dir_entries += tag + struct.pack(">III", csum, offset, len(tbl))
        if tag == b"head":
            head_body_pos = 12 + 16 * nt + len(body)
        padded = tbl + b"\x00" * ((4 - (len(tbl) & 3)) & 3)
        body += padded
        offset += len(padded)

    full = bytearray(sfnt_hdr + dir_entries + body)
    adj = (0xB1B0AFBA - _sfnt_checksum(bytes(full))) & 0xFFFFFFFF
    struct.pack_into(">I", full, head_body_pos + 8, adj)
    result = bytes(full)
    validate_sfnt_bytes(result, label=family)
    return result


# --------------------------------------------------------------------------- #
# PC-side Base DJI UI Font Store (<data>/dji_ui_fonts/)
# --------------------------------------------------------------------------- #
class DjiFontStore:
    """Manages pre-tested built-in FPV .ttf fonts and user-imported .ttf / .otf fonts."""

    def __init__(self, root: Path, log: Callable[[str], None] = lambda _m: None):
        self.root = Path(root)
        self._log = log

    def ensure_builtins(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        for fid, _name, _desc in BUILTIN_DJI_FONTS:
            dest = self.root / f"{fid}.ttf"
            if not dest.is_file():
                blob = build_builtin_ttf(fid)
                tmp = dest.with_suffix(".ttf.tmp")
                tmp.write_bytes(blob)
                tmp.replace(dest)

    def list(self) -> List[DjiFontInfo]:
        self.ensure_builtins()
        out: List[DjiFontInfo] = [
            DjiFontInfo(
                id=STOCK_DJI_FONT,
                name="Stock DJI (Untouched)",
                builtin=True,
                path=None,
                description="DJI's built-in factory UI font (zero font redirect).",
            )
        ]
        builtin_map = {fid: (name, desc) for fid, name, desc in BUILTIN_DJI_FONTS}
        for fid, name, desc in BUILTIN_DJI_FONTS:
            fp = self.root / f"{fid}.ttf"
            raw = fp.read_bytes()
            out.append(
                DjiFontInfo(
                    id=fid,
                    name=name,
                    builtin=True,
                    path=fp,
                    size_bytes=len(raw),
                    sha256=hashlib.sha256(raw).hexdigest(),
                    description=desc,
                )
            )
        for item in sorted(self.root.iterdir()):
            if not item.is_file() or item.is_symlink():
                continue
            if item.suffix.lower() not in (".ttf", ".otf", ".ttc"):
                continue
            stem = item.stem
            if stem in builtin_map or stem == STOCK_DJI_FONT:
                continue
            try:
                raw = validate_sfnt_file(item)
            except OpendjError as exc:
                self._log(f"skipping invalid DJI UI font {item.name}: {exc}")
                continue
            out.append(
                DjiFontInfo(
                    id=stem,
                    name=stem.replace("-", " ").replace("_", " ").title(),
                    builtin=False,
                    path=item,
                    size_bytes=len(raw),
                    sha256=hashlib.sha256(raw).hexdigest(),
                    description=(
                        f"User-imported {item.suffix.upper().lstrip('.')} font (7-gate SFNT verified)."
                    ),
                )
            )
        return out

    def resolve(self, font_id: str) -> DjiFontInfo:
        wanted = (font_id or STOCK_DJI_FONT).strip()
        items = self.list()
        for info in items:
            if info.id.lower() == wanted.lower():
                return info
        return items[0]

    def import_file(self, src: Path, font_id: Optional[str] = None) -> DjiFontInfo:
        """7-gate validate ``src`` (.ttf / .otf / .ttc) and copy atomically into store."""
        p = Path(src)
        ext = p.suffix.lower()
        if ext not in (".ttf", ".otf", ".ttc"):
            raise OpendjError(
                f"Unsupported font extension '{p.suffix or '(none)'}'.",
                hint="Choose a TrueType (.ttf) or OpenType (.otf) font file.",
            )
        raw = validate_sfnt_file(p)
        fid = _slugify(font_id or p.stem)
        reserved = {STOCK_DJI_FONT, *(b[0] for b in BUILTIN_DJI_FONTS)}
        if fid in reserved:
            fid = f"custom-{fid}"

        self.ensure_builtins()
        # Remove any previous file with same stem and different extension
        for old_ext in (".ttf", ".otf", ".ttc"):
            cand = self.root / f"{fid}{old_ext}"
            if cand.exists():
                cand.unlink()

        dest = self.root / f"{fid}{ext}"
        tmp = self.root / f".{fid}{ext}.tmp"
        tmp.write_bytes(raw)
        tmp.replace(dest)
        self._log(f"imported verified DJI UI font '{fid}' ({len(raw)} bytes)")
        return self.resolve(fid)

    def remove(self, font_id: str) -> None:
        fid = (font_id or "").strip().lower()
        reserved = {STOCK_DJI_FONT, *(b[0] for b in BUILTIN_DJI_FONTS)}
        if fid in reserved:
            raise OpendjError(
                f"Built-in font '{font_id}' cannot be deleted.",
                hint="Switch back to 'Stock DJI' instead if you want DJI's factory font.",
            )
        removed = False
        if self.root.is_dir():
            for item in list(self.root.iterdir()):
                if item.is_file() and item.stem.lower() == fid:
                    item.unlink()
                    removed = True
        if not removed:
            raise OpendjError(f"Custom font '{font_id}' was not found.")

    def export_to_dir(self, dest_fonts_dir: Path) -> int:
        """Copy all validated non-stock fonts to ``dest_fonts_dir`` (e.g. microSD export)."""
        dest_fonts_dir.mkdir(parents=True, exist_ok=True)
        count = 0
        for info in self.list():
            if info.path is None or not info.path.is_file():
                continue
            shutil.copy2(info.path, dest_fonts_dir / info.path.name)
            count += 1
        return count
