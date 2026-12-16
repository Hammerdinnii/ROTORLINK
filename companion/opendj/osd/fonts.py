"""The font pack store: the pack manager's engine (GUI, CLI and dashboard use it).

Packs live on the PC, in ``<data>/fonts/<id>/`` (see :mod:`.fontpack` for the
format). Importing never trusts the source: the pack is copied into a fresh
temporary folder, validated there, hashed (``SHA256SUMS.txt``), and only then
moved into place, so a failed import leaves nothing behind and an existing pack
is replaced only by one that loads. Every later load re-checks the hashes.

:meth:`FontStore.resolve` is the one call renderers use. It **never fails**: it
returns the requested pack, or the stock font plus a warning saying why, so a
broken or missing pack can never stop the menu or the OSD from drawing.

Nothing here touches the goggles. Removing a pack deletes its folder; removing
``<data>/fonts`` removes them all.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from . import fontpack as fp
from . import png
from .fontpack import Font, FontPackError
from .stockfont import stock_font

STOCK_ID = "stock"

MAX_ZIP_ENTRIES = 200
MAX_ZIP_BYTES = 32 * 1024 * 1024
_EXTRA_FILES = ("LICENSE", "LICENSE.txt", "LICENSE.md", "README", "README.txt", "README.md")
_EXTRA_MAX = 256 * 1024

Log = Callable[[str], None]


@dataclass
class PackInfo:
    """One row of the pack manager."""
    id: str
    name: str
    ok: bool
    detail: str             # summary when ok, else the reason it cannot be used
    builtin: bool = False
    author: str = ""
    license: str = ""

    def as_dict(self) -> dict:
        return dict(id=self.id, name=self.name, ok=self.ok, detail=self.detail,
                    builtin=self.builtin, author=self.author, license=self.license)


class FontStore:
    def __init__(self, root: Path, log: Optional[Log] = None):
        self.root = Path(root)
        self._log = log or (lambda m: None)
        self._lock = threading.RLock()
        self._cache: Dict[str, Tuple[str, Font]] = {}   # id -> (sums digest, font)

    # -- listing ------------------------------------------------------------
    def ids(self) -> List[str]:
        if not self.root.is_dir():
            return []
        return sorted(p.name for p in self.root.iterdir()
                      if p.is_dir() and fp.ID_RE.match(p.name) and p.name != STOCK_ID)

    def list(self) -> List[PackInfo]:
        st = stock_font()
        out = [PackInfo(STOCK_ID, st.name, True, "built-in fallback, always available",
                        builtin=True, author=st.author, license=st.license)]
        for pid in self.ids():
            try:
                f = self.load(pid)
                out.append(PackInfo(pid, f.name, True, f.summary(), author=f.author, license=f.license))
            except FontPackError as exc:
                out.append(PackInfo(pid, pid, False, exc.message))
        return out

    # -- loading ------------------------------------------------------------
    def load(self, pack_id: str) -> Font:
        """Load a pack (cached while its files are unchanged). Raises FontPackError."""
        if pack_id == STOCK_ID:
            return stock_font()
        if not fp.ID_RE.match(pack_id or ""):
            raise FontPackError(f"'{pack_id}' is not a font pack id.")
        root = self.root / pack_id
        if not root.is_dir():
            raise FontPackError(f"Font pack '{pack_id}' is not installed.",
                                hint="Import it in the font manager, or pick another pack.")
        with self._lock:
            try:
                digest = fp.verify_sums(root, pack_id)
            except FontPackError:
                self._cache.pop(pack_id, None)
                raise
            hit = self._cache.get(pack_id)
            if hit and hit[0] == digest:
                return hit[1]
            font = fp.load(root, verify=False)      # sums were checked just above
            font.sha256 = digest
            if font.id != pack_id:
                raise FontPackError(f"Font pack folder '{pack_id}' holds pack id '{font.id}'.",
                                    hint="Import the pack again.")
            self._cache[pack_id] = (digest, font)
            return font

    def resolve(self, pack_id: str) -> Tuple[Font, Optional[str]]:
        """The font to draw with: the pack, or stock + why. Never raises."""
        if not pack_id or pack_id == STOCK_ID:
            return stock_font(), None
        try:
            return self.load(pack_id), None
        except FontPackError as exc:
            return stock_font(), f"{exc.message} Using the stock font."
        except Exception as exc:  # noqa: BLE001 - a renderer must always get a font
            return stock_font(), f"Font pack '{pack_id}' failed to load ({exc}). Using the stock font."

    # -- import -------------------------------------------------------------
    def import_path(self, src, *, cell: Optional[Tuple[int, int]] = None, columns: Optional[int] = None,
                    first: Optional[int] = None, kind: Optional[str] = None, name: str = "",
                    pack_id: str = "", uppercase_only: bool = False, replace: bool = True) -> PackInfo:
        """Import a pack folder, a ``.zip`` of one, or a single glyph-sheet PNG.

        For a PNG, ``cell`` (and optionally ``columns``/``first``/``kind``) say
        how to slice it; common OSD layouts are guessed when omitted."""
        src = Path(src)
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".import-", dir=self.root) as tmp:
            stage = Path(tmp) / "pack"
            stage.mkdir()
            if src.is_dir():
                self._stage_dir(src, stage)
            elif src.suffix.lower() == ".zip":
                self._stage_zip(src, stage, Path(tmp) / "unzipped")
            elif src.suffix.lower() == ".png":
                self._stage_sheet(src, stage, cell=cell, columns=columns, first=first, kind=kind,
                                  name=name, pack_id=pack_id, uppercase_only=uppercase_only)
            else:
                raise FontPackError(f"'{src.name}' is not a font pack.",
                                    hint="Choose a pack folder, a .zip of one, or a PNG glyph sheet.")
            font = fp.load(stage, verify=False)        # full validation before anything moves
            m = fp.read_manifest(stage)
            fp.write_sums(stage, m.files())
            dest = self.root / font.id
            with self._lock:
                if dest.exists():
                    if not replace:
                        raise FontPackError(f"A font pack with id '{font.id}' is already installed.",
                                            hint="Remove it first, or import with replace.")
                    old = Path(tmp) / "old"
                    dest.rename(old)                   # removed with the temp dir
                stage.rename(dest)
                self._cache.pop(font.id, None)
        self._log(f"font pack '{font.id}' imported: {font.summary()}")
        return PackInfo(font.id, font.name, True, font.summary(), author=font.author, license=font.license)

    def _stage_dir(self, src: Path, stage: Path) -> None:
        m = fp.read_manifest(src)
        for name in m.files():
            shutil.copyfile(fp.safe_member(src, name, m.id), stage / name)
        shutil.copyfile(src / fp.MANIFEST, stage / fp.MANIFEST)
        for extra in _EXTRA_FILES:
            p = src / extra
            if p.is_file() and not p.is_symlink() and p.stat().st_size <= _EXTRA_MAX:
                shutil.copyfile(p, stage / extra)

    def _stage_zip(self, src: Path, stage: Path, unz: Path) -> None:
        try:
            zf = zipfile.ZipFile(src)
        except (OSError, zipfile.BadZipFile) as exc:
            raise FontPackError(f"'{src.name}' is not a readable zip file ({exc}).") from None
        with zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise FontPackError(f"'{src.name}' has more than {MAX_ZIP_ENTRIES} entries.")
            total = 0
            unz.mkdir()
            for info in infos:
                name = info.filename
                parts = Path(name).parts
                if (name.startswith(("/", "\\")) or "\\" in name or ".." in parts
                        or (parts and ":" in parts[0])):
                    raise FontPackError(f"'{src.name}' contains an unsafe path: {name!r}.")
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise FontPackError(f"'{src.name}' contains a link ({name!r}); links are not allowed.")
                if info.is_dir():
                    continue
                total += info.file_size
                if total > MAX_ZIP_BYTES:
                    raise FontPackError(f"'{src.name}' unpacks to more than {MAX_ZIP_BYTES // 2**20} MB.")
                target = unz.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as fin, open(target, "wb") as fout:
                    left = info.file_size + 1
                    while True:
                        block = fin.read(min(1 << 16, left))
                        if not block:
                            break
                        left -= len(block)
                        if left <= 0:
                            raise FontPackError(f"'{src.name}' has an entry larger than it declares.")
                        fout.write(block)
        root = unz
        if not (root / fp.MANIFEST).is_file():
            subs = [p for p in root.iterdir() if p.is_dir()]
            if len(subs) == 1 and (subs[0] / fp.MANIFEST).is_file():
                root = subs[0]
            else:
                raise FontPackError(f"'{src.name}' has no font.json at its top level.")
        self._stage_dir(root, stage)

    def _stage_sheet(self, src: Path, stage: Path, *, cell, columns, first, kind, name, pack_id,
                     uppercase_only) -> None:
        try:
            if src.stat().st_size > fp.MAX_PNG_BYTES:
                raise FontPackError(f"'{src.name}' is larger than {fp.MAX_PNG_BYTES // 2**20} MB.")
            img = png.read(src)
        except OSError as exc:
            raise FontPackError(f"'{src.name}' could not be read ({exc}).") from None
        except png.PngError as exc:
            raise FontPackError(f"'{src.name}': {exc}.") from None
        guess = fp.guess_sheet_layout(img.width, img.height)
        if cell is None:
            if guess is None:
                raise FontPackError(
                    f"OPENDJ cannot tell the glyph size of the {img.width}x{img.height} sheet "
                    f"'{src.name}'.", hint="Give the cell size (width x height of one glyph).")
            cell = guess[:2]
            columns = columns or guess[2]
            first = guess[3] if first is None else first
        if columns is None:
            columns = img.width // cell[0] if cell[0] else 0
        if first is None:
            first = 32
        if kind is None:   # a sheet with any partial alpha / colour is drawn as it is
            kind = "color" if _has_colour(img.rgba) else "mask"
        pid = pack_id or fp.slug(name or src.stem)
        manifest = fp.sheet_manifest(pid, name or src.stem, "glyphs.png", cell, columns,
                                     first=first, kind=kind, uppercase_only=uppercase_only)
        fp.parse_manifest(manifest, pack_hint=pid)
        shutil.copyfile(src, stage / "glyphs.png")
        (stage / fp.MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # -- removal ------------------------------------------------------------
    def remove(self, pack_id: str) -> None:
        if pack_id == STOCK_ID:
            raise FontPackError("The stock font is built in and cannot be removed.", hint="")
        if not fp.ID_RE.match(pack_id or ""):
            raise FontPackError(f"'{pack_id}' is not a font pack id.")
        root = self.root / pack_id
        with self._lock:
            self._cache.pop(pack_id, None)
            if root.is_dir():
                shutil.rmtree(root)
        self._log(f"font pack '{pack_id}' removed")


def _has_colour(rgba: bytes) -> bool:
    """True if any visible pixel is not white (outlines, colour)."""
    for i in range(0, len(rgba), 4):
        if rgba[i + 3] and (rgba[i] < 250 or rgba[i + 1] < 250 or rgba[i + 2] < 250):
            return True
    return False
