"""Third-party plugins: find them, run none until trusted, load them safely.

OPENDJ is a plugin platform: its own features are plugins, and anyone can add
more. A third-party plugin comes from one of two places:

- a **folder** in the plugins folder (``opendj plugins folder`` prints it)::

      plugins/flight_timer/
          plugin.json        {"id": "flight_timer", "name": ..., "entry": "plugin:FlightTimer", "api": 1}
          plugin.py          class FlightTimer(Plugin): ...

  ``opendj plugins new ID`` writes a working one to start from;

- an installed **Python package** that declares an entry point in the
  ``opendj.plugins`` group (``pip install opendj-something``).

Nothing a plugin contains runs until you **trust** it
(``opendj plugins trust ID``). Trust is pinned to the folder's contents (a hash
of every file) or to the package's name and version; if either changes, the
plugin goes back to "not trusted" until you look again. Your own plugins can
be trusted unpinned while you work on them (``opendj plugins new`` does that).

A plugin that is not trusted, fails to load, or was written for another
:data:`~opendj.plugins.base.API_VERSION` still appears in every list, greyed
out with the reason, so nothing disappears silently. A broken plugin never
stops OPENDJ from starting.

Third-party plugins get a :class:`PluginScope` instead of the shared
:class:`~opendj.plugins.context.PluginContext`: the same services, but goggles
access goes through :class:`~opendj.plugins.guard.GuardedAdb`, and they get
their own data folder.
"""
from __future__ import annotations

import dataclasses
import hashlib
import importlib
import importlib.machinery
import importlib.util
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..core.config import write_json_atomic
from ..core.errors import OpendjError
from .base import API_VERSION, Plugin, PluginInfo, PluginStatus
from .guard import GuardedAdb

MANIFEST = "plugin.json"
ENTRY_POINT_GROUP = "rotorlink.plugins"
LEGACY_ENTRY_POINT_GROUP = "opendj.plugins"
ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
ENTRY_RE = re.compile(r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$")
MATURITIES = ("stable", "prototype", "scaffold", "research")
_SKIP_DIRS = {"__pycache__", ".git", ".hg", ".svn", ".venv", "venv", "node_modules"}
_MAX_FILES = 2000


class PluginLoadError(OpendjError):
    pass


@dataclass
class Manifest:
    id: str
    name: str
    summary: str = ""
    version: str = ""
    author: str = ""
    api: int = API_VERSION
    entry: str = ""
    maturity: str = "prototype"
    order: int = 100
    requires: Tuple[str, ...] = ()
    pc_only: bool = False
    source: str = "folder"               # folder | package
    path: Optional[Path] = None          # folder plugins
    package: str = ""                    # package plugins: "dist==version"
    problems: List[str] = field(default_factory=list)

    def info(self, maturity: Optional[str] = None) -> PluginInfo:
        return PluginInfo(id=self.id, name=self.name, summary=self.summary, order=self.order,
                          requires=self.requires, maturity=maturity or self.maturity,
                          pc_only=self.pc_only, version=self.version, author=self.author)

    @property
    def where(self) -> str:
        # a package's place is its name; the version is part of the trust fingerprint
        return str(self.path) if self.source == "folder" else f"package {self.package.split('==')[0]}"


# --------------------------------------------------------------------------- #
# discovery (reads files; runs nothing)
# --------------------------------------------------------------------------- #
def plugins_dir(paths) -> Path:
    return Path(paths.data) / "plugins"


def read_manifest(folder: Path) -> Manifest:
    """Parse and check ``plugin.json``. Problems are collected, not raised, so
    the plugin can still be listed with what is wrong."""
    folder = Path(folder)
    m = Manifest(id=folder.name, name=folder.name, path=folder)
    try:
        data = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError) as exc:
        m.problems.append(f"{MANIFEST} cannot be read: {exc}")
        return m
    m.id = str(data.get("id", ""))
    m.name = str(data.get("name") or m.id)[:60]
    m.summary = str(data.get("summary", ""))[:200]
    m.version = str(data.get("version", ""))[:20]
    m.author = str(data.get("author", ""))[:60]
    m.entry = str(data.get("entry", ""))
    m.maturity = data.get("maturity", "prototype") if data.get("maturity") in MATURITIES else "prototype"
    m.pc_only = bool(data.get("pc_only", False))
    try:
        m.api = int(data.get("api", 0))
        m.order = int(data.get("order", 100))
    except (TypeError, ValueError):
        m.problems.append("'api' and 'order' must be whole numbers")
    req = data.get("requires", [])
    m.requires = tuple(str(r) for r in req) if isinstance(req, list) else ()
    if not ID_RE.match(m.id):
        m.problems.append("'id' must be 2-40 characters: a-z, 0-9 and _, starting with a letter")
        m.id = re.sub(r"[^a-z0-9_]", "_", folder.name.lower())[:40] or "invalid"
    elif m.id != folder.name:
        m.problems.append(f"the folder must be named after the id ('{m.id}')")
    if not ENTRY_RE.match(m.entry):
        m.problems.append("'entry' must look like \"module:ClassName\", e.g. \"plugin:MyPlugin\"")
    if m.api != API_VERSION:
        m.problems.append(f"written for plugin API {m.api}; this ROTORLINK has API {API_VERSION}")
    return m


def folder_digest(folder: Path) -> str:
    """SHA-256 over every file's relative path and contents (caches skipped)."""
    h = hashlib.sha256()
    files = []
    for p in sorted(Path(folder).rglob("*")):
        rel = p.relative_to(folder)
        if any(part in _SKIP_DIRS for part in rel.parts) or p.suffix in (".pyc", ".pyo"):
            continue
        if p.is_file():
            files.append((rel.as_posix(), p))
    if len(files) > _MAX_FILES:
        raise PluginLoadError(f"{folder} has more than {_MAX_FILES} files.")
    for rel, p in files:
        h.update(rel.encode("utf-8") + b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def _entry_points():
    try:
        from importlib.metadata import entry_points
        eps = entry_points()
        out = []
        for grp in (ENTRY_POINT_GROUP, LEGACY_ENTRY_POINT_GROUP):
            if hasattr(eps, "select"):
                out.extend(eps.select(group=grp))
            else:
                out.extend(eps.get(grp, []))                  # Python 3.9
        return out
    except Exception:  # noqa: BLE001 - broken metadata must not stop the app
        return []


def discover(paths, entry_points=None) -> List[Manifest]:
    out: List[Manifest] = []
    root = plugins_dir(paths)
    if root.is_dir():
        for folder in sorted(root.iterdir()):
            if folder.is_dir() and not folder.name.startswith((".", "_")):
                out.append(read_manifest(folder))
    for ep in (_entry_points() if entry_points is None else entry_points):
        dist = getattr(ep, "dist", None)
        pkg = f"{getattr(dist, 'name', '?')}=={getattr(dist, 'version', '?')}"
        meta = getattr(dist, "metadata", None)
        m = Manifest(id=ep.name, name=ep.name, entry=ep.value, source="package", package=pkg,
                     summary=(meta.get("Summary", "") if meta else "")[:200],
                     version=getattr(dist, "version", "") or "",
                     author=(meta.get("Author", "") if meta else "")[:60])
        if not ID_RE.match(m.id):
            m.problems.append("the entry point's name is not a valid plugin id")
        if not ENTRY_RE.match(m.entry):
            m.problems.append("the entry point must name a class (module:ClassName)")
        m._ep = ep                                            # noqa: SLF001 - loaded on trust only
        out.append(m)
    return out


# --------------------------------------------------------------------------- #
# trust
# --------------------------------------------------------------------------- #
class TrustStore:
    """``trusted_plugins.json``: which third-party plugins may run."""

    def __init__(self, paths):
        self.path = Path(paths.data) / "trusted_plugins.json"

    def _load(self) -> Dict[str, dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def fingerprint(self, m: Manifest) -> str:
        return f"pkg:{m.package}" if m.source == "package" else folder_digest(m.path)

    def trust(self, m: Manifest, pinned: bool = True) -> None:
        data = self._load()
        data[m.id] = {"source": m.source, "where": m.where, "name": m.name,
                      "fingerprint": self.fingerprint(m) if pinned else "",
                      "pinned": pinned, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(self.path, data)

    def untrust(self, plugin_id: str) -> bool:
        data = self._load()
        if data.pop(plugin_id, None) is None:
            return False
        write_json_atomic(self.path, data)
        return True

    def state(self, m: Manifest) -> Tuple[bool, str]:
        """``(trusted, why_not)``."""
        rec = self._load().get(m.id)
        if not rec:
            return False, "not trusted yet"
        if rec.get("source") != m.source or rec.get("where") != m.where:
            return False, f"trusted from another place ({rec.get('where')})"
        if not rec.get("pinned", True):
            return True, ""
        try:
            now = self.fingerprint(m)
        except (OSError, PluginLoadError) as exc:
            return False, str(exc)
        if now != rec.get("fingerprint"):
            what = "its files changed" if m.source == "folder" else "the package changed version"
            return False, f"{what} since you trusted it"
        return True, ""


# --------------------------------------------------------------------------- #
# loading (runs the plugin's code: trusted plugins only)
# --------------------------------------------------------------------------- #
def _forget_modules(prefix: str) -> None:
    for name in [n for n in sys.modules if n == prefix or n.startswith(prefix + ".")]:
        del sys.modules[name]


def _import_entry(m: Manifest):
    module_name, cls_name = m.entry.split(":", 1)
    if m.source == "package":
        return m._ep.load()                                   # noqa: SLF001
    pkg = f"opendj_plugin_{m.id}"
    _forget_modules(pkg)
    spec = importlib.machinery.ModuleSpec(pkg, None, is_package=True)
    spec.submodule_search_locations = [str(m.path)]
    sys.modules[pkg] = importlib.util.module_from_spec(spec)
    mod = importlib.import_module(f"{pkg}.{module_name}")
    try:
        return getattr(mod, cls_name)
    except AttributeError:
        raise PluginLoadError(f"{module_name}.py has no class {cls_name}") from None


def load(m: Manifest) -> Plugin:
    """Import and build the plugin. Raises :class:`PluginLoadError` with the reason."""
    if m.problems:
        raise PluginLoadError("; ".join(m.problems))
    try:
        obj = _import_entry(m)
    except PluginLoadError:
        raise
    except Exception as exc:  # noqa: BLE001 - a plugin's import error is its problem
        raise PluginLoadError(f"could not import it: {type(exc).__name__}: {exc}") from exc
    try:
        plugin = obj() if isinstance(obj, type) else obj
    except Exception as exc:  # noqa: BLE001
        raise PluginLoadError(f"could not create it: {type(exc).__name__}: {exc}") from exc
    if not isinstance(plugin, Plugin):
        raise PluginLoadError(f"{m.entry} is not an opendj Plugin")
    info = getattr(plugin, "info", None)
    if not isinstance(info, PluginInfo) or info.id != m.id:
        raise PluginLoadError(f"its info.id must be '{m.id}'")
    if (m.version and not info.version) or (m.author and not info.author):
        # plugin.json is where a plugin's version and author are declared
        plugin.info = dataclasses.replace(info, version=info.version or m.version,
                                          author=info.author or m.author)
    plugin.origin = "third-party"
    plugin.manifest = m
    return plugin


class _Placeholder(Plugin):
    """Stands in for a third-party plugin that is not running: listed, greyed
    out, with the reason. It runs none of the plugin's code."""

    origin = "third-party"

    def __init__(self, m: Manifest, reason: str, maturity: str):
        self.manifest, self.reason = m, reason
        self.info = m.info(maturity)

    def available(self):
        return False, self.reason

    def status(self, ctx) -> PluginStatus:
        return PluginStatus(installed=ctx.is_recorded_installed(self.info.id), available=False,
                            detail=self.reason)

    def install(self, ctx, progress) -> None:
        raise OpendjError(f"{self.info.name} cannot run.", hint=self.reason)

    def uninstall(self, ctx, progress, allow_unverified_firmware: bool = False) -> None:
        if ctx.is_recorded_installed(self.info.id):
            raise OpendjError(f"{self.info.name} cannot run, so it cannot remove itself.",
                              hint=self.reason)


def untrusted(m: Manifest, why: str) -> Plugin:
    hint = (f"Third-party ({m.where}){', by ' + m.author if m.author else ''}: {why}. "
            f"Nothing in it has run. Read it, then: opendj plugins trust {m.id}")
    return _Placeholder(m, hint, "untrusted")


def broken(m: Manifest, error: str) -> Plugin:
    return _Placeholder(m, f"Third-party ({m.where}) cannot load: {error}", "broken")


def _load_or_placeholder(m: Manifest, store: TrustStore, log) -> Plugin:
    if m.problems:
        return broken(m, "; ".join(m.problems))
    ok, why = store.state(m)
    if not ok:
        return untrusted(m, why)
    try:
        plugin = load(m)
        log(f"loaded third-party plugin '{m.id}' {m.version} ({m.where})")
        return plugin
    except PluginLoadError as exc:
        log(f"third-party plugin '{m.id}' failed to load: {exc.message}")
        return broken(m, exc.message)


def load_all(paths, reserved_ids, log=lambda _m: None, entry_points=None) -> List[Plugin]:
    """Every third-party plugin: loaded if trusted, else a placeholder. Never raises."""
    store = TrustStore(paths)
    out: List[Plugin] = []
    seen = set(reserved_ids)
    for m in discover(paths, entry_points):
        if m.id in seen:
            log(f"third-party plugin '{m.id}' ({m.where}) is ignored: that id is already taken")
            continue
        seen.add(m.id)
        out.append(_load_or_placeholder(m, store, log))
    return out


def load_one(paths, plugin_id: str, reserved_ids=(), log=lambda _m: None,
             entry_points=None) -> Optional[Plugin]:
    """The third-party plugin ``plugin_id`` as :func:`load_all` would give it
    (loaded, or a placeholder), or None if there is none. Never raises."""
    if plugin_id in set(reserved_ids):
        return None
    for m in discover(paths, entry_points):
        if m.id == plugin_id:                 # folders come first, as in load_all
            return _load_or_placeholder(m, TrustStore(paths), log)
    return None


# --------------------------------------------------------------------------- #
# what a third-party plugin is handed
# --------------------------------------------------------------------------- #
def layer_prefix(plugin_id: str) -> str:
    return f"plugin:{plugin_id}:"


class ScopedOverlay:
    """The overlay as one third-party plugin sees it: it can show and hide its
    own layers (ids are prefixed ``plugin:<id>:``), never the menu, the OSD
    readouts, the PiP or another plugin's."""

    def __init__(self, hub, plugin_id: str):
        self._hub, self._prefix = hub, layer_prefix(plugin_id)

    def _id(self, layer_id: str) -> str:
        return layer_id if layer_id.startswith(self._prefix) else self._prefix + layer_id

    def show(self, layer) -> None:
        self._hub.show(dataclasses.replace(layer, id=self._id(layer.id)))

    def hide(self, layer_id: str) -> None:
        self._hub.hide(self._id(layer_id))

    def hide_all(self) -> None:
        self._hub.hide_prefix(self._prefix)

    def layers(self) -> list:
        return [layer for layer in self._hub.layers() if layer.id.startswith(self._prefix)]

    def viewport(self):
        return self._hub.viewport()

    @property
    def presenting(self) -> bool:
        return self._hub.presenting


class PluginScope:
    """The shared context as one third-party plugin sees it: every service of
    :class:`~opendj.plugins.context.PluginContext`, but goggles access is
    guarded, overlay layers are its own, and it gets its own folders."""

    def __init__(self, ctx, plugin_id: str):
        object.__setattr__(self, "_ctx", ctx)
        object.__setattr__(self, "plugin_id", plugin_id)
        object.__setattr__(self, "overlay", ScopedOverlay(ctx.overlay, plugin_id))

    def __getattr__(self, name):
        return getattr(self._ctx, name)

    def __setattr__(self, name, value):
        raise AttributeError(f"plugins cannot replace the shared context's '{name}'")

    def open_goggles(self, log=None, state=None) -> GuardedAdb:
        log = log or self._ctx.logger(self.plugin_id)
        return GuardedAdb(self._ctx.open_goggles(log=log, state=state), self.plugin_id, log)

    def adb_for(self, state) -> GuardedAdb:
        return GuardedAdb(self._ctx.adb_for(state), self.plugin_id, self._ctx.logger(self.plugin_id))

    @property
    def data_dir(self) -> Path:
        """This plugin's own folder on the PC (settings, caches). Created on use."""
        d = Path(self._ctx.paths.data) / "plugin-data" / self.plugin_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def goggles_dir(self) -> str:
        """The one place on the goggles this plugin may write files."""
        from .guard import scratch_dir
        return scratch_dir(self.plugin_id)
