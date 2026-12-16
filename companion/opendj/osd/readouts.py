"""OSD readouts: live stream numbers drawn with the selected font pack.

A small box in a corner of the goggles' view (``osd:stats`` layer) showing
what the Companion already measures about the Sim Display stream. Every number
comes from a real counter (:class:`~opendj.media.streamer.StreamStats`), and
rates are deltas between two polls, so nothing on screen is estimated:

=========  =====================================================
fps        access units sent per second
bitrate    H.264 bytes sent per second, in Mbit/s
link       round trip of the EP ping (PC -> goggles -> PC), ms
decode     the receiver's last reported decode time, ms
dropped    frames the receiver reported dropped
headtrack  head-pose messages per second
clock      the PC's time of day
=========  =====================================================
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Dict, List, Optional

from .fonts import FontStore
from .render import OsdRenderer
from .surface import OverlayHub
from .theme import theme_for

ITEMS = ("fps", "bitrate", "link", "decode", "dropped", "headtrack", "clock")
DEFAULT_ITEMS = "fps,bitrate,link"
LAYER = "osd:stats"


def parse_items(text: str) -> List[str]:
    return [i for i in (t.strip() for t in (text or "").split(",")) if i in ITEMS]


def format_readouts(items: List[str], now: Dict, prev: Optional[Dict], dt: float,
                    clock: Optional[str] = None) -> List[str]:
    """Readout strings for one poll. ``now``/``prev`` are telemetry snapshots."""
    out = []
    rate_ok = prev is not None and dt > 0
    for item in items:
        if item == "fps" and rate_ok:
            out.append(f"{(now.get('frames_sent', 0) - prev.get('frames_sent', 0)) / dt:.0f} fps")
        elif item == "bitrate" and rate_ok:
            mbit = (now.get("bytes_sent", 0) - prev.get("bytes_sent", 0)) * 8 / dt / 1e6
            out.append(f"{mbit:.1f} Mb")
        elif item == "link" and now.get("rtt_ms") is not None:
            out.append(f"{now['rtt_ms']:.0f} ms")
        elif item == "decode" and now.get("decode_us"):
            text = f"dec {now['decode_us'] / 1000:.1f}"
            if now.get("convert_us"):
                # Untunneled decoding: the goggles also copy each picture to
                # the screen themselves. Shown as "decode+copy" milliseconds.
                text += f"+{now['convert_us'] / 1000:.1f}"
            out.append(text)
        elif item == "dropped":
            out.append(f"drop {now.get('dropped', 0)}")
        elif item == "headtrack" and now.get("pose_hz"):
            out.append(f"HT {now['pose_hz']} Hz")
        elif item == "clock":
            out.append(clock or time.strftime("%H:%M"))
    return out


class Readouts:
    """Polls ``telemetry()`` every ``interval`` s while running; draws or hides the box."""

    def __init__(self, hub: OverlayHub, fonts: FontStore, prefs: Callable[[], object],
                 telemetry: Callable[[], Dict], interval: float = 1.0,
                 extra: Callable[[], List[str]] = list):
        self.hub, self.fonts = hub, fonts
        self._prefs, self._telemetry = prefs, telemetry
        self._extra = extra                    # lines from plugins (Plugin.osd_lines)
        self.interval = interval
        self._halt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._prev: Optional[Dict] = None
        self._prev_t = 0.0
        self._renderer_key = None
        self._renderer: Optional[OsdRenderer] = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._halt.clear()
        self._thread = threading.Thread(target=self._loop, name="opendj-osd", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._halt.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._thread = None
        self.hub.hide(LAYER)

    def _loop(self) -> None:
        while not self._halt.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - the OSD must never take a stream down
                self.hub.hide(LAYER)
            self._halt.wait(self.interval)

    def tick(self, now_t: Optional[float] = None) -> None:
        p = self._prefs()
        tel = self._telemetry() or {}
        if not p.readouts or not tel.get("streaming"):
            self._prev = None
            self.hub.hide(LAYER)
            return
        t = time.monotonic() if now_t is None else now_t
        lines = format_readouts(parse_items(p.readout_items), tel, self._prev, t - self._prev_t)
        try:
            lines += list(self._extra() or [])
        except Exception:  # noqa: BLE001 - a plugin's lines are optional
            pass
        self._prev, self._prev_t = dict(tel), t
        layer = self._renderer_for(p).render(lines, self.hub.viewport(), corner=p.readout_corner,
                                             layer_id=LAYER)
        if layer is None:
            self.hub.hide(LAYER)
        else:
            self.hub.show(layer)

    def _renderer_for(self, p) -> OsdRenderer:
        key = (p.font, p.theme, p.accent, p.opacity, p.text_px)
        if self._renderer is None or key != self._renderer_key:
            font, _ = self.fonts.resolve(p.font)
            self._renderer = OsdRenderer(font, theme_for(p.theme, p.accent, p.opacity),
                                         text_px=max(20, round(p.text_px * 0.8)))
            self._renderer_key = key
        return self._renderer
