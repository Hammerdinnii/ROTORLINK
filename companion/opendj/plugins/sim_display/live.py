"""Live stream changes from the menu, the GUI and the dashboard.

The bitrate and the key-frame period can change while Sim Display streams
(:meth:`opendj.media.streamer.Streamer.reconfigure`). Each change starts a new
encoder, so requests are **debounced**: pressing ▶ four times on the menu's
Bitrate line, or dragging the GUI slider, saves every step at once but swaps
the encoder only once, for the last value, shortly after the input stops.

The frame rate is not live: the goggles' receiver is told it once, when the
stream starts (EP_STREAM), so it still needs a restart.
"""
from __future__ import annotations

import threading
from typing import Callable, Dict, Optional

from ...core.errors import OpendjError

#: Settings a running stream can take without a restart.
LIVE_KEYS = ("mbit", "keyframe_s")


class LiveTuner:
    """Collects live changes and applies the latest ones after a short pause."""

    def __init__(self, get_streamer: Callable[[], object],
                 log: Callable[..., None] = lambda *_a, **_k: None, delay: float = 0.5):
        self._get_streamer = get_streamer
        self._log = log
        self.delay = delay
        self._lock = threading.Lock()
        self._pending: Dict[str, object] = {}
        self._timer: Optional[threading.Timer] = None
        self.last_result = ""                  # "seamless" / "restarted" / an error, for the UI

    def request(self, **changes) -> bool:
        """Queue ``changes`` (only :data:`LIVE_KEYS`). False if nothing is streaming."""
        changes = {k: v for k, v in changes.items() if k in LIVE_KEYS}
        s = self._get_streamer()
        if not changes or s is None or not s.running():
            return False
        with self._lock:
            self._pending.update(changes)
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self.delay, self._fire)
            self._timer.daemon = True
            self._timer.name = "opendj-live-tune"
            self._timer.start()
        return True

    def busy(self) -> bool:
        with self._lock:
            return bool(self._pending)

    def cancel(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = None
            self._pending.clear()

    def _fire(self) -> None:
        with self._lock:
            changes, self._pending = self._pending, {}
            self._timer = None
        s = self._get_streamer()
        if not changes or s is None or not s.running():
            return
        try:
            self.last_result = s.reconfigure(**changes)
        except OpendjError as exc:
            self.last_result = exc.message
            self._log(f"live change not applied: {exc.message}", "warning")
        except Exception as exc:  # noqa: BLE001 - never let a timer thread die silently
            self.last_result = str(exc)
            self._log(f"live change failed: {exc}", "error")
