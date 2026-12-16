"""OSD / Font Engine: PNG font packs for the menu and the OSD readouts.

A font pack is a folder of PNG glyph sheets plus a ``font.json`` of metrics
(:mod:`opendj.osd.fontpack`, format ``opendj-font/1``). Packs are kept on this
PC in ``<data>/fonts``, each with a ``SHA256SUMS.txt``. A pack that is missing,
changed or broken is never drawn: the built-in stock font is used instead and
the reason is logged. The stock font is always there.

The text is drawn on the PC into overlay layers (:mod:`opendj.osd.render`), which
reach the goggles inside the Sim Display stream. No font file is sent to the goggles:
fonts the goggles draw themselves belong to the ``osd_fonts`` mod of the ROTORLINK
platform, set up in the ROTORLINK app.

- **Install** switches font packs and the readout box on for this PC. Nothing
  changes on the goggles.
- **Uninstall** switches them off. The menu goes back to the stock font and the
  readout box is hidden. Imported packs stay in ``<data>/fonts`` (they are the
  pilot's files); remove them in the font manager or with
  ``rotorlink fonts remove``.
- **Runtime** draws the readout box (fps, bitrate, link, ...) while Sim Display
  streams and readouts are switched on (``osd.readouts``). It starts with the
  app when the plugin is installed.
"""
from __future__ import annotations

import threading
from typing import List, Optional

from ...core.errors import OpendjError
from ...core.events import ProgressReporter
from ...osd.menu import Choice, Item, Toggle
from ...osd.readouts import LAYER, Readouts, parse_items
from ..base import Plugin, PluginInfo, PluginStatus
from ..context import PluginContext

CORNERS = (("top-left", "Top left"), ("top-right", "Top right"),
           ("bottom-left", "Bottom left"), ("bottom-right", "Bottom right"))

#: Readout sets offered on the goggles (any list can be set in config.json).
READOUT_SETS = (
    ("fps,bitrate,link", "fps · Mbit · ms"),
    ("fps,bitrate", "fps · Mbit"),
    ("fps,link,decode,dropped", "fps · ms · decode · drops"),
    ("fps,bitrate,link,headtrack,clock", "everything + clock"),
    ("clock", "clock only"),
)


class OsdFontPlugin(Plugin):
    info = PluginInfo(
        id="osd_font",
        name="OSD / Font Engine",
        summary="PNG font packs for the menu and OSD readouts (fps, bitrate, link) "
                "in the goggles' view, with a built-in stock fallback.",
        order=3,
        maturity="prototype",
        pc_only=True,
    )
    install_steps = 1
    uninstall_steps = 1
    autostart = True

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._readouts: Optional[Readouts] = None

    # -- state --------------------------------------------------------------
    def is_running(self) -> bool:
        r = self._readouts
        return bool(r and r.running)

    def status(self, ctx: PluginContext) -> PluginStatus:
        installed = ctx.is_recorded_installed(self.id)
        prefs = ctx.config.osd
        font, warning = ctx.fonts.resolve(prefs.font if installed else "stock")
        packs = len(ctx.fonts.ids())
        if not installed:
            detail = "PC-side; until it is installed the menu uses the stock font"
        else:
            detail = f"font: {font.name}; readouts {'on' if prefs.readouts else 'off'}"
            if warning:
                detail += f" ({warning})"
        return PluginStatus(installed=installed, running=self.is_running(), available=True,
                            detail=detail,
                            data=dict(font=prefs.font, font_name=font.name, font_warning=warning,
                                      packs=packs, readouts=prefs.readouts,
                                      readout_items=parse_items(prefs.readout_items)))

    # -- install / uninstall: this PC only --------------------------------------
    def install(self, ctx: PluginContext, progress: ProgressReporter) -> None:
        ctx.paths.ensure()
        ctx.fonts.root.mkdir(parents=True, exist_ok=True)
        progress.step("Switched font packs and readouts on (nothing changes on the goggles)")

    def uninstall(self, ctx: PluginContext, progress: ProgressReporter,
                  allow_unverified_firmware: bool = False) -> None:
        progress.step("Switching font packs and readouts off (imported packs are kept)")
        self.stop(ctx)
        ctx.bus.status("osd", "style", "font engine removed")   # menu redraws in stock

    # -- runtime: the readout box ------------------------------------------
    def start(self, ctx: PluginContext) -> None:
        if not ctx.is_recorded_installed(self.id):
            raise OpendjError("The OSD / Font Engine is not installed.",
                              hint="Install it first (it changes nothing on the goggles).")
        with self._lock:
            if self._readouts is None:
                reg = ctx.registry
                self._readouts = Readouts(ctx.overlay, ctx.fonts, prefs=ctx.osd_prefs,
                                          telemetry=(reg.telemetry if reg else dict),
                                          extra=(reg.osd_lines if reg else list))
            readouts = self._readouts
        readouts.start()

    def stop(self, ctx: PluginContext) -> None:
        with self._lock:
            readouts = self._readouts
        if readouts is not None:
            readouts.stop()
        ctx.overlay.hide(LAYER)

    # -- this plugin's page in the on-goggles menu -------------------------
    def menu_items(self, ctx: PluginContext) -> List[Item]:
        from ..osd_menu.tree import font_item

        o = lambda: ctx.config.osd                                    # noqa: E731
        sets = list(READOUT_SETS)
        if o().readout_items not in {k for k, _ in sets}:
            items = ",".join(parse_items(o().readout_items)) or "custom"
            sets.append((o().readout_items, items.replace(",", " · ")))
        return [
            Toggle("Readouts", get=lambda: o().readouts,
                   set=lambda v: ctx.update_osd(readouts=bool(v)),
                   hint="Stream numbers in a corner while streaming"),
            Choice("Show", options=sets, get=lambda: o().readout_items,
                   set=lambda v: ctx.update_osd(readout_items=v)),
            Choice("Corner", options=list(CORNERS), get=lambda: o().readout_corner,
                   set=lambda v: ctx.update_osd(readout_corner=v)),
            font_item(ctx),
        ]
