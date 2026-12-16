"""Add, review and remove third-party plugin folders: the Companion's "Add plugin".

The command line has ``opendj plugins new | trust | untrust``. The window adds
a plugin someone shared with you, as a folder or a ``.zip``, in three steps.
None of them runs any of the plugin's code:

1. :func:`stage` copies it into a temporary folder named after its id and reads
   its ``plugin.json`` there, so the review shows exactly the files that will be
   added;
2. the person looks at it (name, author, version, files) and agrees;
3. :func:`add` puts that copy in the plugins folder and trusts it, pinned to
   those files.

The registry then loads it (:meth:`~opendj.plugins.registry.Registry.reload_third_party`).
:func:`remove` deletes a plugin's folder and its trust. It refuses while the
plugin is installed, so nothing is left on the goggles without the code that
removes it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Iterable, List, Optional

from ..core.errors import OpendjError
from . import external

#: Largest unpacked size of a ``.zip`` plugin. A plugin is code, not a video.
MAX_UNPACKED_BYTES = 64 * 1024 * 1024
_IGNORED = {"__MACOSX", ".DS_Store", "Thumbs.db"}


@dataclass
class StagedPlugin:
    """A plugin ready to be reviewed: its manifest, and the files it holds."""
    manifest: external.Manifest
    folder: Optional[Path]                 # the copy that :func:`add` puts in place
    source: str                            # what the person picked, for the review
    files: List[str] = field(default_factory=list)       # paths relative to the folder
    total_bytes: int = 0
    replaces: Optional[external.Manifest] = None          # an added plugin with this id
    _tmp: Optional[str] = None

    @property
    def problems(self) -> List[str]:
        return self.manifest.problems

    def discard(self) -> None:
        """Delete the temporary copy (safe to call more than once)."""
        if self._tmp:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None


# --------------------------------------------------------------------------- #
# staging: copy it somewhere private and read it; run nothing
# --------------------------------------------------------------------------- #
def stage(paths, source, reserved_ids: Iterable[str] = ()) -> StagedPlugin:
    """Copy the plugin in ``source`` (a folder or a ``.zip``) to a temporary
    folder and describe it. ``reserved_ids``: ids built into OPENDJ.

    Raises :class:`OpendjError` when ``source`` holds no plugin, or more than
    one, or an unsafe ``.zip``. A plugin with a bad ``plugin.json`` is staged
    anyway, with its problems listed, so the review can say what is wrong."""
    source = Path(source)
    tmp = tempfile.mkdtemp(prefix="opendj-plugin-")
    try:
        if source.is_dir():
            root = _plugin_root(source, source.name)
        elif source.is_file() and zipfile.is_zipfile(source):
            unpacked = Path(tmp) / "unpacked"
            _unzip(source, unpacked)
            root = _plugin_root(unpacked, source.name)
        else:
            raise OpendjError(f"{source.name} is not a plugin folder or a .zip file.",
                              hint="Pick the folder that holds plugin.json, or a .zip of it.")
        pid = _declared_id(root, name=source.stem if root.parent == Path(tmp) else root.name)
        folder = Path(tmp) / "staged" / pid
        _copy_plugin(root, folder)
        m = external.read_manifest(folder)
        files, total = _inventory(folder)
        staged = StagedPlugin(manifest=m, folder=folder, source=str(source), files=files,
                              total_bytes=total, _tmp=tmp)
        _check_id(paths, staged, set(reserved_ids))
        return staged
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def inspect(paths, plugin_id: str) -> StagedPlugin:
    """Describe a third-party plugin that is already in the plugins folder (or
    an installed package), for the "Review and trust" window. Copies nothing."""
    for m in external.discover(paths):
        if m.id != plugin_id:
            continue
        if m.source == "folder" and m.path is not None:
            files, total = _inventory(m.path)
            return StagedPlugin(manifest=m, folder=m.path, source=str(m.path), files=files,
                                total_bytes=total)
        return StagedPlugin(manifest=m, folder=None, source=m.where)
    raise OpendjError(f"No third-party plugin '{plugin_id}'.")


def _check_id(paths, staged: StagedPlugin, reserved: set) -> None:
    m = staged.manifest
    if m.id in reserved:
        m.problems.append(f"the id '{m.id}' belongs to a plugin built into ROTORLINK")
        return
    for other in external.discover(paths):
        if other.id != m.id:
            continue
        if other.source == "package":
            m.problems.append(f"the id '{m.id}' is taken by the installed package {other.where}")
        else:
            staged.replaces = other
        return


def _declared_id(root: Path, name: str) -> str:
    """The id from ``plugin.json`` when it is a valid one; else ``name`` made
    safe, and :func:`external.read_manifest` then says what is wrong."""
    try:
        data = json.loads((root / external.MANIFEST).read_text(encoding="utf-8"))
        pid = str(data.get("id", "")) if isinstance(data, dict) else ""
    except (OSError, ValueError):
        pid = ""
    if external.ID_RE.match(pid):
        return pid
    safe = re.sub(r"[^a-z0-9_]", "_", name.lower()).strip("_")[:40]
    return safe or "plugin"


def _plugin_root(folder: Path, label: str) -> Path:
    """The folder that holds ``plugin.json``: ``folder`` itself, or the one
    folder inside it (a zip usually wraps its files in one)."""
    if (folder / external.MANIFEST).is_file():
        return folder
    found = set()
    for pattern in (f"*/{external.MANIFEST}", f"*/*/{external.MANIFEST}"):
        for p in folder.glob(pattern):
            rel = p.relative_to(folder).parts
            if not any(part in external._SKIP_DIRS or part in _IGNORED for part in rel):
                found.add(p.parent)
    if not found:
        raise OpendjError(f"{label} holds no plugin: there is no {external.MANIFEST} in it.",
                          hint="A plugin is a folder with plugin.json and its code (docs/legacy/PLUGINS.md).")
    if len(found) > 1:
        names = ", ".join(sorted(p.name for p in found))
        raise OpendjError(f"{label} holds more than one plugin ({names}).",
                          hint="Add them one at a time.")
    return found.pop()


def _skip(name: str) -> bool:
    return (name in external._SKIP_DIRS or name in _IGNORED
            or name.endswith((".pyc", ".pyo")))


def _copy_plugin(src: Path, dst: Path) -> None:
    """Copy a plugin folder, leaving out caches and links (a link could point
    anywhere on this PC)."""
    def ignore(directory, names):
        return [n for n in names if _skip(n) or os.path.islink(os.path.join(directory, n))]

    shutil.copytree(src, dst, ignore=ignore)
    count = sum(1 for p in dst.rglob("*") if p.is_file())
    if count > external._MAX_FILES:
        raise OpendjError(f"{src.name} has more than {external._MAX_FILES} files; "
                          "that is not a plugin.")


def _unzip(archive: Path, dest: Path) -> None:
    """Unpack ``archive`` into ``dest``, refusing anything that could write
    outside it (absolute paths, ``..``, drive letters, links) and anything
    larger than :data:`MAX_UNPACKED_BYTES`, whatever the zip claims."""
    dest.mkdir(parents=True, exist_ok=True)
    total = 0
    try:
        with zipfile.ZipFile(archive) as zf:
            infos = zf.infolist()
            if len(infos) > external._MAX_FILES:
                raise OpendjError(f"{archive.name} has more than {external._MAX_FILES} files.")
            for info in infos:
                rel = PurePosixPath(info.filename.replace("\\", "/"))
                parts = [p for p in rel.parts if p not in ("", ".")]
                if (rel.is_absolute() or ".." in parts or (parts and ":" in parts[0])):
                    raise OpendjError(f"{archive.name} is unsafe: it would write to {info.filename}.")
                if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    raise OpendjError(f"{archive.name} holds a link ({info.filename}); "
                                      "plugins cannot contain links.")
                if info.is_dir() or not parts or any(_skip(p) for p in parts):
                    continue
                target = dest.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as out:
                    while True:
                        chunk = src.read(1 << 16)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_UNPACKED_BYTES:
                            raise OpendjError(
                                f"{archive.name} unpacks to more than "
                                f"{MAX_UNPACKED_BYTES // (1024 * 1024)} MB; that is not a plugin.")
                        out.write(chunk)
    except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
        # RuntimeError: an encrypted zip; OSError: a damaged one
        raise OpendjError(f"{archive.name} cannot be read: {exc}") from exc


def _inventory(folder: Path):
    files, total = [], 0
    for p in sorted(Path(folder).rglob("*")):
        rel = p.relative_to(folder)
        if any(_skip(part) for part in rel.parts) or not p.is_file():
            continue
        files.append(rel.as_posix())
        total += p.stat().st_size
    return files, total


# --------------------------------------------------------------------------- #
# adding, trusting, removing
# --------------------------------------------------------------------------- #
def add(paths, staged: StagedPlugin, replace: bool = False) -> external.Manifest:
    """Put a staged plugin in the plugins folder and trust it, pinned to its
    files. ``replace``: the person agreed to replace the one added before."""
    m = staged.manifest
    if m.problems:
        raise OpendjError(f"{m.name} cannot be added.", hint="; ".join(m.problems))
    if staged.folder is None or staged._tmp is None:
        raise OpendjError(f"{m.name} is not a staged copy.")
    dest = external.plugins_dir(paths) / m.id
    if dest.exists():
        if not replace:
            raise OpendjError(f"A plugin with the id '{m.id}' is already added.",
                              hint="Replace it, or remove it first.")
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(staged.folder, dest)
    staged.discard()
    final = external.read_manifest(dest)
    external.TrustStore(paths).trust(final, pinned=True)
    return final


def trust(paths, plugin_id: str) -> external.Manifest:
    """Trust a plugin already in the plugins folder, pinned to its files."""
    staged = inspect(paths, plugin_id)
    if staged.problems:
        raise OpendjError(f"{staged.manifest.name} cannot load.", hint="; ".join(staged.problems))
    external.TrustStore(paths).trust(staged.manifest, pinned=True)
    return staged.manifest


def remove(paths, plugin_id: str, installed: bool) -> None:
    """Delete a third-party plugin's folder and forget its trust. Its data
    folder (``plugin-data/<id>``) is kept: it holds what the plugin saved."""
    if installed:
        raise OpendjError(f"Uninstall '{plugin_id}' first.",
                          hint="Its uninstall is what removes it from the goggles; "
                               "without its files nothing could.")
    if not external.ID_RE.match(plugin_id):
        raise OpendjError(f"'{plugin_id}' is not a plugin id.")
    folder = external.plugins_dir(paths) / plugin_id
    if not folder.is_dir():
        raise OpendjError(f"'{plugin_id}' is not a plugin folder OPENDJ can remove.",
                          hint="A plugin installed as a Python package is removed with pip.")
    shutil.rmtree(folder)
    external.TrustStore(paths).untrust(plugin_id)
