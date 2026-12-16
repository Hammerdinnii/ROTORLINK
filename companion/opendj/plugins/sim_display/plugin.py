"""Sim Display: a PC window or monitor in the goggles.

The goggles side is the ``pcdisplay`` mod of the ROTORLINK platform (its bridge speaks the
PC Display protocol over ROTORLINK's USB mode); the ROTORLINK app installs and removes it.
This plugin shows whether the goggles have it and owns the PC side of the stream
(:class:`~opendj.media.streamer.Streamer` on its ``usb`` transport).
"""
from __future__ import annotations

import threading
from typing import Dict, List, Optional

from ...media import devices
from ...media import encoder as enc
from ...media.streamer import Streamer
from ...osd.menu import Action, Info, Item, Toggle
from ...version import __version__
from ..base import PluginInfo
from ..context import PluginContext
from ..platform_mod import PlatformModPlugin
from .live import LIVE_KEYS, LiveTuner

MOD_ID = "pcdisplay"


class SimDisplayPlugin(PlatformModPlugin):
    info = PluginInfo(
        id="sim_display",
        name="Sim Display",
        summary="Stream a PC window or monitor into the goggles over USB, with head tracking. "
                "The goggles side is the PC Display mod, installed with the ROTORLINK app.",
        order=1,
        maturity="prototype",
    )
    mod_id = MOD_ID

    def __init__(self) -> None:
        self._state_lock = threading.Lock()
        self._streamer: Optional[Streamer] = None
        self._stop_gen = 0
        self.live = LiveTuner(lambda: self.streamer)     # bitrate / key frame while streaming

    def pc_detail(self, ctx: PluginContext) -> str:
        return "streaming to goggles" if self.is_running() else ""

    # -- runtime (streaming) ------------------------------------------------
    def _on_stream_stopped(self) -> None:
        return None

    def start(self, ctx: PluginContext) -> None:
        """Stream to the PC Display bridge over USB (the goggles in ROTORLINK's USB mode,
        the mods running). No adb: the bridge is started over the USB control link."""
        with self._state_lock:
            if self._streamer and self._streamer.running():
                return
            gen = self._stop_gen
        log = ctx.logger("sim_display")
        ffmpeg = enc.find_ffmpeg(ctx.config.ffmpeg_path())
        s = ctx.config.stream
        source, capture, device = "desktop", None, ""
        if s.source == "device":
            dev = devices.resolve(ffmpeg, s.device)
            source, capture, device = "device", dev.backend, dev.id
            log(f"source: capture device '{dev.name}'")
        streamer = Streamer(
            ffmpeg, fps=s.fps, mbit=s.mbit, display=s.display, keyframe_s=s.keyframe_s,
            encoder=(s.encoder or None), source=source, capture=capture, device=device,
            device_mode=s.device_mode, opentrack_port=s.opentrack_port, bus=ctx.bus,
            on_stop=self._on_stream_stopped, transport="usb", client=f"ROTORLINK Companion {__version__}")
        streamer.start()
        with self._state_lock:
            abort = self._stop_gen != gen
            if not abort:
                self._streamer = streamer
        if abort:
            streamer.stop()

    def stop(self, ctx: PluginContext) -> None:
        """Stop streaming."""
        self.live.cancel()
        with self._state_lock:
            self._stop_gen += 1
            streamer = self._streamer
            self._streamer = None
        if streamer:
            streamer.stop()

    def request_live(self, **values) -> bool:
        """Apply bitrate / key-frame values to the running stream (debounced).
        False if nothing streams; the values are only saved then."""
        return self.live.request(**{k: v for k, v in values.items() if k in LIVE_KEYS})

    @property
    def streamer(self) -> Optional[Streamer]:
        with self._state_lock:
            return self._streamer

    def is_running(self) -> bool:
        s = self.streamer
        return bool(s and s.running())

    def shows_desktop(self) -> bool:
        """Streaming the desktop, so the PC-side overlays (menu, OSD, PiP) are
        in the picture. Not so for a capture-device source."""
        s = self.streamer
        return bool(s and s.running() and s.source == "desktop")

    # -- the on-goggles menu and the OSD -----------------------------------
    def telemetry(self, ctx: PluginContext) -> Dict:
        s = self.streamer
        return s.telemetry() if s is not None else {"streaming": False}

    def menu_items(self, ctx: PluginContext) -> List[Item]:
        def link() -> str:
            s = self.streamer
            if not (s and s.running()):
                return "not streaming"
            rtt = s.stats.rtt_ms
            return f"{s.stats.send_fps:.0f} fps" + (f" · {rtt:.0f} ms" if rtt is not None else "")

        def recenter():
            s = self.streamer
            if s is None:
                return "not streaming"
            s.recenter()
            return "✓ view recentred"

        def set_forwarding(on: bool):
            s = self.streamer
            if s is None:
                return "not streaming"
            s.pose.forwarding = bool(on)
            return "✓ head tracking " + ("on" if on else "paused")

        def stop():
            if ctx.registry is not None:
                ctx.registry.stop(self.id)
            else:
                self.stop(ctx)
            return "stream stopped"

        return [
            Info("Link", value=link),
            Action("Recenter view", enabled=self.is_running, run=recenter,
                   hint="Straight ahead = where you look now"),
            Toggle("Head tracking", enabled=self.is_running,
                   get=lambda: bool(self.streamer and self.streamer.pose.forwarding),
                   set=set_forwarding, on_text="ON", off_text="PAUSED",
                   hint="Head pose to opentrack (this stream only)"),
            Action("Stop streaming", enabled=self.is_running, run=stop,
                   confirm="The picture goes dark. OK again to stop",
                   hint="Start again from the Companion"),
        ]
