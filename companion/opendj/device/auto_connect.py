"""Start the mods (and optionally the Sim Display stream) when goggles connect over USB.

With ``config.auto_rearm`` on, :class:`AutoConnectController` starts a ROTORLINK session
(``rld start``, as a power-on start would) on goggles that have ROTORLINK installed but
no session running, once per plug-in. With ``config.auto_stream`` it also starts the
Sim Display stream when the goggles have the PC Display mod. Start at power-on itself is
the goggles' own (``rotorlink boot on``); this is for goggles that start without it.

Safety invariants:

- **Never installs anything.** Requires ``config.accepted_risk`` and an installed
  ROTORLINK (``rld status`` answers); otherwise it changes nothing.
- **Respects the kill switch.** Goggles set to ``never`` start nothing.
- **Edge-triggered per USB connection.** Runs at most once per plug-in event:
  stopping the mods while the goggles stay plugged in does *not* start them again
  behind the pilot's back, and an error does *not* retry in a loop until the cable is
  unplugged and reconnected.
"""
from __future__ import annotations

import threading
from typing import Optional

from .detect import DeviceState


class AutoConnectController:
    """Edge-triggered USB plug-in watcher for ``auto_rearm`` / ``auto_stream``."""

    def __init__(self, registry, pctx, bus, poll_interval_s: float = 2.5):
        self.registry = registry
        self.pctx = pctx
        self.bus = bus
        self.poll_interval_s = poll_interval_s
        self._lock = threading.Lock()
        self._handled_key: Optional[str] = None
        self._in_flight = False
        self._halt = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @staticmethod
    def _device_key(st: DeviceState) -> str:
        return st.serial or st.bus_name or "goggles3"

    def reset(self) -> None:
        """Allow the currently connected goggles to trigger once if newly enabled."""
        with self._lock:
            self._handled_key = None

    def on_state(self, st: Optional[DeviceState], *, async_run: bool = True) -> bool:
        """Inspect a fresh :class:`DeviceState`; return True if an auto-action started."""
        if st is None:
            return False
        if not st.present:
            with self._lock:
                self._handled_key = None
            return False

        cfg = getattr(self.pctx, "config", None)
        if cfg is None:
            return False
        want_stream = bool(getattr(cfg, "auto_stream", False))
        want_rearm = bool(getattr(cfg, "auto_rearm", False)) or want_stream
        if not want_rearm:
            return False
        if not getattr(cfg, "accepted_risk", False):
            return False
        if not (st.supported and st.adb_ready):
            return False

        key = self._device_key(st)
        with self._lock:
            if self._in_flight or self._handled_key == key:
                return False
            if self.registry.busy:
                # Another operation is running right now; wait for the next poll
                # before latching _handled_key so a concurrent check doesn't eat the edge.
                return False
            self._handled_key = key
            self._in_flight = True

        def _work() -> None:
            try:
                s = self.pctx.rld_status(max_age=0, state=st)
                if s is None:
                    self.bus.log("USB auto-connect: ROTORLINK is not installed on these goggles; "
                                 "nothing started", source="autoconnect")
                    return
                if s.disabled:
                    self.bus.log("USB auto-connect: start is set to never on these goggles; "
                                 "nothing started", source="autoconnect")
                    return
                if not s.session_running:
                    self.bus.log("USB auto-connect: starting the mods…", source="autoconnect")
                    s = self.registry.session_start() or s
                if want_stream and s.has_mod("pcdisplay"):
                    if not self.registry.get("sim_display").is_running():
                        self.bus.log("USB auto-connect: starting the Sim Display stream…",
                                     source="autoconnect")
                        self.registry.start("sim_display")
            except Exception as exc:  # noqa: BLE001
                msg = getattr(exc, "message", None) or str(exc)
                self.bus.log(f"USB auto-connect skipped: {msg}", level="warning",
                             source="autoconnect")
            finally:
                with self._lock:
                    self._in_flight = False

        if async_run:
            threading.Thread(target=_work, name="opendj-autoconnect", daemon=True).start()
        else:
            _work()
        return True

    # -- optional polling loop (CLI `rotorlink watch`, dashboard) ------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._halt.clear()
        self._thread = threading.Thread(target=self._loop, name="opendj-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._halt.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=3.0)
        self._thread = None

    def _loop(self) -> None:
        while not self._halt.is_set():
            if not self.registry.busy:
                try:
                    st = self.pctx.detect(max_age=0)
                    self.on_state(st, async_run=False)
                except Exception as exc:  # noqa: BLE001
                    self.bus.log(f"watch poll failed: {exc}", level="debug", source="autoconnect")
            self._halt.wait(self.poll_interval_s)
