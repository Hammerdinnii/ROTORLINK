"""The plugin contract.

A plugin is a small object with a stable identity and a predictable lifecycle::

    available()  -> (bool, reason)   # can this build even offer it?
    status(ctx)  -> PluginStatus     # installed? running? one-line detail
    install(ctx, progress)           # put it on the goggles (idempotent)
    uninstall(ctx, progress)         # remove it, leave the device clean
    start(ctx)   / stop(ctx)         # optional runtime (e.g. streaming)
    menu_items(ctx) -> [Item]        # optional: lines on the on-goggles menu
    telemetry(ctx)  -> dict          # optional: live numbers (OSD, dashboard)
    osd_lines(ctx)  -> [str]         # optional: short lines in the OSD readouts box

Install/uninstall must be **idempotent** and **reversible**: installing twice is
a no-op-ish refresh; uninstalling always returns the device to stock. Plugins
never touch ``/system`` and never widen their own permissions.

OPENDJ's own features (Sim Display, the menu, the font engine, PiP...) are
plugins written against this same contract. Third-party plugins use it too;
:mod:`opendj.plugins.external` loads them and docs/legacy/PLUGINS.md explains how to
write one. :data:`API_VERSION` is the contract's version: a plugin built for
another version is not loaded.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Tuple

if TYPE_CHECKING:  # avoid a runtime import cycle; only for type hints
    from ..core.events import ProgressReporter
    from ..osd.menu import Item
    from .context import PluginContext


#: Version of the plugin contract (this module, PluginContext, the menu items).
#: Raised only when a change would break existing plugins.
API_VERSION = 1


@dataclass(frozen=True)
class PluginInfo:
    """Static description shown in the GUI/dashboard/CLI."""
    id: str
    name: str
    summary: str
    order: int = 100               # feature priority (lower shows first)
    requires: Tuple[str, ...] = ()  # ids of plugins that must be installed first
    maturity: str = "stable"       # stable | prototype | scaffold | research
    pc_only: bool = False          # install/uninstall change nothing on the goggles
    version: str = ""              # the plugin's own version (third-party plugins)
    author: str = ""


@dataclass
class PluginStatus:
    """Live state of one plugin."""
    installed: bool = False
    running: bool = False
    available: bool = True
    detail: str = ""
    data: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return dict(installed=self.installed, running=self.running,
                    available=self.available, detail=self.detail, data=self.data)


class Plugin:
    """Base class for every feature. Subclasses set :attr:`info` and override methods."""

    info: PluginInfo

    #: "built-in" for OPENDJ's own plugins, "third-party" for ones loaded by
    #: :mod:`opendj.plugins.external` (set by the loader, not by the plugin).
    origin = "built-in"

    # -- capability ---------------------------------------------------------
    def available(self) -> Tuple[bool, str]:
        """``(True, "")`` if this build can offer the plugin, else ``(False, reason)``."""
        return True, ""

    # -- state --------------------------------------------------------------
    def status(self, ctx: "PluginContext") -> PluginStatus:
        raise NotImplementedError

    # -- lifecycle ----------------------------------------------------------
    def install(self, ctx: "PluginContext", progress: "ProgressReporter") -> None:
        raise NotImplementedError

    def uninstall(self, ctx: "PluginContext", progress: "ProgressReporter",
                  allow_unverified_firmware: bool = False) -> None:
        """Remove the plugin. ``allow_unverified_firmware``: the user agreed to a
        removal step that OPENDJ has not verified on this firmware."""
        raise NotImplementedError

    # -- optional runtime ---------------------------------------------------
    def start(self, ctx: "PluginContext") -> None:
        """Begin the plugin's runtime (e.g. streaming). Default: nothing to run."""
        raise NotImplementedError(f"{self.info.id} has no runtime to start")

    def stop(self, ctx: "PluginContext") -> None:
        """Stop the plugin's runtime. Default: nothing to stop."""
        return None

    def is_running(self) -> bool:
        """Cheap "is the runtime up?" for the menu. No device access. Default: False."""
        return False

    #: Start this plugin's runtime when the app starts, if it is installed.
    #: Only for runtimes that change nothing on the goggles (the menu's reader).
    autostart = False

    # -- optional: the on-goggles menu and the OSD ---------------------------
    def menu_items(self, ctx: "PluginContext") -> List["Item"]:
        """Extra lines for this plugin's page in the on-goggles menu
        (:mod:`opendj.osd.menu` items). Runtime switches only: the menu never
        installs or uninstalls anything. Default: none."""
        return []

    def telemetry(self, ctx: "PluginContext") -> Dict:
        """Live numbers for the OSD readouts (see :mod:`opendj.osd.readouts`).
        Default: none."""
        return {}

    def osd_lines(self, ctx: "PluginContext") -> List[str]:
        """Up to two short lines (24 characters) to add to the OSD readouts box
        while it shows, e.g. ``["TIMER 03:12"]``. Called about once a second:
        keep it cheap. Default: none."""
        return []

    # -- convenience --------------------------------------------------------
    @property
    def id(self) -> str:
        return self.info.id

    def __repr__(self) -> str:
        return f"<Plugin {self.info.id} ({self.info.maturity})>"


class ScaffoldPlugin(Plugin):
    """A feature on the roadmap that this build does not implement yet.

    It appears in the UI (so the roadmap is visible) but refuses install with a
    clear reason. Research/planned features subclass this and set ``info``.
    """

    reason = "Not implemented in this build yet."

    def available(self) -> Tuple[bool, str]:
        return False, self.reason

    def status(self, ctx: "PluginContext") -> PluginStatus:
        return PluginStatus(installed=False, running=False, available=False, detail=self.reason)

    def install(self, ctx: "PluginContext", progress: "ProgressReporter") -> None:
        from ..core.errors import OpendjError
        raise OpendjError(f"{self.info.name} is not available yet.", hint=self.reason)

    def uninstall(self, ctx: "PluginContext", progress: "ProgressReporter",
                  allow_unverified_firmware: bool = False) -> None:
        return None
