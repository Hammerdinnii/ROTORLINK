"""Picture-in-picture: a second source in a corner of the goggles' picture.

The PiP is a click-through window on the captured monitor, so it reaches the goggles
inside the Sim Display stream. The pilot shows and hides it from the menu (Plugins › PiP) and picks the source
there. It stops by itself when the stream stops, so a camera is never left
running unseen. Sources (:mod:`opendj.media.pip`): a test card, any camera /
capture card / USB analog receiver, any FFmpeg address (e.g. the native-video
relay), and **Real View**, which is listed as research: no path from the
goggles' front cameras to the PC is known yet.
"""
from __future__ import annotations

import threading
import time
from typing import Dict, List, Optional, Tuple

from ...core.errors import OpendjError, StreamError, ToolNotFound
from ...core.events import ProgressReporter, StatusEvent
from ...media import devices as dv
from ...media import encoder as enc
from ...media import pip as pipm
from ...osd.canvas import Canvas
from ...osd.menu import Choice, Info, Item, Toggle
from ...osd.surface import Layer
from ...osd.theme import theme_for
from ..base import Plugin, PluginInfo, PluginStatus
from ..context import PluginContext

LAYER = "pip"
DEVICE_TTL_S = 30.0


class PipPlugin(Plugin):
    info = PluginInfo(
        id="pip",
        name="Picture-in-picture",
        summary="A camera, capture card or video address in a corner of the goggles' view, "
                "from the PC while Sim Display streams.",
        order=6,
        maturity="prototype",
        pc_only=True,
    )
    install_steps = 1
    uninstall_steps = 1
    autostart = False                      # off until the pilot shows it

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._source: Optional[pipm.PipSource] = None
        self._rect: Tuple[int, int, int, int] = (0, 0, 0, 0)
        self._label = ""
        self._ctx: Optional[PluginContext] = None
        self._unsub = None
        self._devices: Tuple[float, List[dv.VideoDevice]] = (0.0, [])

    # -- state --------------------------------------------------------------
    def is_running(self) -> bool:
        s = self._source
        return bool(s and s.running())

    def status(self, ctx: PluginContext) -> PluginStatus:
        installed = ctx.is_recorded_installed(self.id)
        s = self._source
        p = ctx.config.pip
        if not installed:
            detail = "PC-side; writes no program to the goggles"
        elif s and s.running():
            detail = f"showing {self._label} ({s.fps:.0f} fps), {p.corner}"
        elif s and s.state == "ended":
            detail = f"stopped: {s.detail}"
        else:
            detail = f"off; source: {self.source_label(ctx)}"
        return PluginStatus(installed=installed, running=self.is_running(), available=True,
                            detail=detail,
                            data=dict(source=p.source, corner=p.corner, size=p.size,
                                      fps=round(s.fps, 1) if s else 0.0,
                                      state=s.state if s else "stopped"))

    def telemetry(self, ctx: PluginContext) -> Dict:
        s = self._source
        return {"pip_fps": round(s.fps, 1)} if s and s.running() else {}

    # -- install / uninstall ------------------------------------------------
    # Nothing is written to the goggles.
    def install(self, ctx: PluginContext, progress: ProgressReporter) -> None:
        progress.step("Enabling picture-in-picture (a PC window in the stream)")

    def uninstall(self, ctx: PluginContext, progress: ProgressReporter,
                  allow_unverified_firmware: bool = False) -> None:
        progress.step("Switching picture-in-picture off")
        self.stop(ctx)

    # -- sources ------------------------------------------------------------
    def _ffmpeg(self, ctx: PluginContext) -> Optional[str]:
        try:
            return enc.find_ffmpeg(ctx.config.ffmpeg_path())
        except ToolNotFound:
            return None

    def devices(self, ctx: PluginContext, refresh: bool = False) -> List[dv.VideoDevice]:
        at, cached = self._devices
        if refresh or time.monotonic() - at > DEVICE_TTL_S:
            cached = dv.list_devices(self._ffmpeg(ctx))
            self._devices = (time.monotonic(), cached)
        return cached

    def source_options(self, ctx: PluginContext) -> List[Tuple[str, str]]:
        opts = [("test", "Test card")]
        opts += [(d.name, d.name) for d in self.devices(ctx)]
        if ctx.config.pip.url:
            opts.append(("url", "Address (" + ctx.config.pip.url[:28] + ")"))
        cur = ctx.config.pip.source
        if cur not in {v for v, _ in opts} and cur not in ("url", "realview"):
            opts.append((cur, f"{cur} (not connected)"))
        return opts

    def source_label(self, ctx: PluginContext) -> str:
        for v, label in self.source_options(ctx):
            if v == ctx.config.pip.source:
                return label
        return ctx.config.pip.source

    # -- runtime ------------------------------------------------------------
    def start(self, ctx: PluginContext) -> None:
        if not ctx.is_recorded_installed(self.id):
            raise OpendjError("Picture-in-picture is not installed.",
                              hint="Install it first (it changes nothing on the goggles).")
        ffmpeg = self._ffmpeg(ctx)
        if ffmpeg is None:
            raise ToolNotFound("ffmpeg")
        p = ctx.config.pip
        device = None
        if p.source not in ("test", "url", "realview"):
            device = dv.find_device(self.devices(ctx, refresh=True), p.source)
            if device is None:
                raise StreamError(f"The PiP camera '{p.source}' is not connected.",
                                  hint="Pick another source in the menu or the Companion.")
        fps = max(5, min(60, p.fps))
        inputs = pipm.input_args(p.source, p.url, device, fps)
        vp = ctx.overlay.viewport()
        rect = pipm.pip_rect((vp.x, vp.y, vp.w, vp.h), p.corner, p.size)
        theme = theme_for(ctx.config.osd.theme, ctx.config.osd.accent)
        cmd = pipm.pip_command(ffmpeg, inputs, rect[2], rect[3], fps, theme.accent[:3])
        self.stop(ctx)
        src = pipm.PipSource(cmd, rect[2], rect[3], on_frame=self._show_frame,
                             on_end=lambda reason: self._ended(ctx, reason))
        with self._lock:
            self._ctx, self._rect, self._source = ctx, rect, src
            self._label = device.name if device else self.source_label(ctx)
            if self._unsub is None:
                self._unsub = ctx.bus.subscribe(self._on_event)
        src.start()
        ctx.bus.status("pip", "on", f"{self._label}, {p.corner}, {p.size}%")

    def _show_frame(self, rgba: bytes) -> None:
        ctx = self._ctx
        x, y, w, h = self._rect
        if ctx is not None:
            ctx.overlay.show(Layer(LAYER, Canvas.from_rgba(w, h, rgba), x, y, live=True))

    def _ended(self, ctx: PluginContext, reason: str) -> None:
        ctx.overlay.hide(LAYER)
        ctx.log(f"picture-in-picture stopped: {reason}", level="warning", source=self.id)
        ctx.bus.status("pip", "off", reason)

    def _on_event(self, ev) -> None:
        # The picture is gone: never leave a camera running unseen.
        if isinstance(ev, StatusEvent) and ev.scope == "stream" and ev.state == "stopped":
            ctx = self._ctx
            if ctx is not None and self.is_running():
                self.stop(ctx)
                ctx.log("picture-in-picture off: the stream stopped", source=self.id)

    def stop(self, ctx: PluginContext) -> None:
        with self._lock:
            src, self._source = self._source, None
        if src is not None:
            src.stop()
            ctx.bus.status("pip", "off", "")
        ctx.overlay.hide(LAYER)

    def restart_if_running(self, ctx: PluginContext) -> Optional[str]:
        if not self.is_running():
            return None
        try:
            self.start(ctx)
        except OpendjError as exc:
            return exc.message
        return "✓ PiP updated"

    # -- settings -----------------------------------------------------------
    def update(self, ctx: PluginContext, **changes) -> Optional[str]:
        """Save PiP settings and redraw a running PiP with them."""
        ctx.update_pip(**changes)
        return self.restart_if_running(ctx)

    # -- the on-goggles menu ------------------------------------------------
    def menu_items(self, ctx: PluginContext) -> List[Item]:
        p = lambda: ctx.config.pip                                    # noqa: E731

        def show(on: bool):
            reg = ctx.registry
            if on:
                (reg.start if reg else lambda _id: self.start(ctx))(self.id)
                return f"✓ showing {self._label}"
            (reg.stop if reg else lambda _id: self.stop(ctx))(self.id)
            return "✓ PiP off"

        return [
            Toggle("Show", get=self.is_running, set=show, on_text="ON", off_text="OFF",
                   hint="In a corner of the view"),
            Choice("Source", options=lambda: self.source_options(ctx), get=lambda: p().source,
                   set=lambda v: self.update(ctx, source=v)),
            Choice("Corner", options=[(c, c.replace("-", " ")) for c in pipm.CORNERS],
                   get=lambda: p().corner, set=lambda v: self.update(ctx, corner=v)),
            Choice("Size", options=[(n, f"{n}% wide") for n in pipm.SIZES],
                   get=lambda: p().size, set=lambda v: self.update(ctx, size=int(v))),
            Info("Real View", value="research", hint="The goggles' own cameras: not yet"),
        ]
