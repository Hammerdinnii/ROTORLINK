"""On-goggles Menu: a joystick menu drawn by the PC into the Sim Display stream.

While Sim Display streams the PC desktop, a double-press of Back opens a panel drawn on
the PC, which reaches the goggles inside the stream. It holds what needs the PC: plugins,
pilot profiles, stream settings. The goggles' own menu (no PC needed) is the ROTORLINK
platform's ``core.menu``, part of every install made with the ROTORLINK app.

::

    goggles buttons ──adb getevent (read-only)──► ButtonReader
                                                       │ InputEvent
    GUI / dashboard / CLI keys ──────────────────►  MenuController ◄── tree.build_root(ctx)
                                                       │ Layer("menu")
                                                       ▼
                                   ctx.overlay (OverlayHub) ──► GUI overlay window
                                                       ──► captured by Sim Display ──► goggles

Install and uninstall change nothing on the goggles: they switch the PC-drawn menu on or
off. The learned button map in ``<data>/buttons.json`` is kept for a re-install and can be
reset with ``rotorlink buttons --reset``. The runtime (the button reader) starts with the
app when the plugin is installed.
"""
from __future__ import annotations

import threading
from typing import List, Optional

from ...core.errors import OpendjError
from ...core.events import ProgressReporter, StatusEvent
from ...device.adb import find_adb
from ...device.buttons import ButtonReader
from ...osd.controller import MenuController
from ...osd.input import InputEvent
from ...osd.menu import Info, Item
from ..base import Plugin, PluginInfo, PluginStatus
from ..context import PluginContext
from .tree import build_root

READER_DETAIL = {
    "waiting": "waiting for the goggles (Sim Display installed and connected)",
    "reading": "listening to the goggles' buttons: double-press Back to open",
    "unavailable": "cannot read the goggles' buttons",
}


class OsdMenuPlugin(Plugin):
    info = PluginInfo(
        id="osd_menu",
        name="On-goggles Menu",
        summary="Joystick menu in the goggles' view while Sim Display streams the desktop: "
                "plugins, pilot profiles and stream settings, opened with a double-press of Back.",
        order=2,
        maturity="prototype",
        pc_only=True,
    )
    install_steps = 1
    uninstall_steps = 1
    autostart = True

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._controller: Optional[MenuController] = None
        self._reader: Optional[ButtonReader] = None
        self._unsub = None
        self._ctx: Optional[PluginContext] = None

    # -- the controller (always available: the GUI and CLI preview it) -----
    def controller(self, ctx: PluginContext) -> MenuController:
        with self._lock:
            if self._controller is None:
                self._ctx = ctx
                self._controller = MenuController(
                    ctx.bus, ctx.overlay, ctx.fonts, prefs=ctx.osd_prefs,
                    root=lambda: build_root(ctx), keymap=ctx.keymaps.load())
            return self._controller

    def reload_keymap(self, ctx: PluginContext) -> None:
        """``buttons.json`` changed (learned or reset): use it from now on."""
        self.controller(ctx).set_keymap(ctx.keymaps.load())

    # -- state --------------------------------------------------------------
    def is_running(self) -> bool:
        r = self._reader
        return bool(r and r.running)

    def status(self, ctx: PluginContext) -> PluginStatus:
        installed = ctx.is_recorded_installed(self.id)
        r = self._reader
        running = bool(r and r.running)
        ctl = self._controller
        if not installed:
            detail = "PC-side; changes nothing on the goggles"
        elif r is None or r.state == "stopped":
            detail = "installed: press Start for the PC-drawn menu in the Sim Display stream"
        else:
            detail = READER_DETAIL.get(r.state, r.state)
            if r.state == "unavailable" and r.detail:
                detail += f": {r.detail}"
        keymap = ctx.keymaps.load()
        return PluginStatus(installed=installed, running=running, available=True, detail=detail,
                            data=dict(menu_open=bool(ctl and ctl.is_open),
                                      reader=(r.state if r else "stopped"),
                                      button_events=(r.events if r else 0),
                                      buttons_learned=keymap.learned))

    # -- install / uninstall: this PC only --------------------------------------
    def install(self, ctx: PluginContext, progress: ProgressReporter) -> None:
        ctx.paths.ensure()
        ctx.fonts.root.mkdir(parents=True, exist_ok=True)
        progress.step("Enabled the PC-drawn menu (nothing changes on the goggles)")

    def uninstall(self, ctx: PluginContext, progress: ProgressReporter,
                  allow_unverified_firmware: bool = False) -> None:
        progress.step("Switching the menu off")
        self.stop(ctx)

    # -- runtime: the button reader ----------------------------------------
    def start(self, ctx: PluginContext) -> None:
        if not ctx.is_recorded_installed(self.id):
            raise OpendjError("The On-goggles Menu is not installed.", hint="Install it first.")
        self.controller(ctx)
        adb = find_adb(ctx.config.adb_path())
        with self._lock:
            if self._reader is not None and self._reader.running:
                return
            self._reader = ButtonReader(adb, serial=lambda: self._ready_serial(ctx),
                                        on_event=self._feed, log=ctx.logger("menu"))
            if self._unsub is None:
                self._unsub = ctx.bus.subscribe(self._on_event)
            reader = self._reader
        reader.start()
        ctx.bus.status(f"plugin:{self.id}", "running", "listening to the goggles' buttons")

    def stop(self, ctx: PluginContext) -> None:
        with self._lock:
            reader, self._reader = self._reader, None
            unsub, self._unsub = self._unsub, None
            ctl = self._controller
        if reader is not None:
            reader.stop()
        if unsub is not None:
            unsub()
        if ctl is not None:
            ctl.close()

    @staticmethod
    def _ready_serial(ctx: PluginContext) -> Optional[str]:
        """The serial of an adb-ready Goggles 3 (detect() applied the model gate), else None.
        Read-only: never enters service mode."""
        st = ctx.detect(max_age=2.0)
        return st.serial if st.adb_ready else None

    def _streaming(self) -> bool:
        ctx = self._ctx
        if ctx is None or ctx.registry is None:
            return False
        try:
            # The menu is drawn into the captured desktop: a capture-device
            # stream would never show it, so the buttons stay the goggles' own.
            return ctx.registry.get("sim_display").shows_desktop()
        except Exception:  # noqa: BLE001
            return False

    def _feed(self, ev: InputEvent) -> None:
        ctl = self._controller
        if ctl is None:
            return
        # The pilot only sees the menu inside the stream: with no stream, the
        # buttons belong to the goggles alone.
        if not ctl.is_open and not self._streaming():
            return
        ctl.feed(ev)

    def _on_event(self, ev) -> None:
        if isinstance(ev, StatusEvent) and ev.scope == "stream" and ev.state == "stopped":
            ctl = self._controller
            if ctl is not None:
                ctl.close()            # the picture is gone; never leave the menu up blind

    # -- this plugin's own page in the menu --------------------------------
    def menu_items(self, ctx: PluginContext) -> List[Item]:
        keymap = ctx.keymaps.load()
        r = self._reader
        return [
            Info("Buttons", value="learned" if keymap.learned else "default codes",
                 hint="Learn them in the Companion: rotorlink buttons --learn"),
            Info("Presses seen", value=lambda: str(r.events if r else 0)),
            Info("Switch off", value="in the Companion",
                 hint="The menu cannot switch itself off"),
        ]
