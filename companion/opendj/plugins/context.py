"""What a plugin is handed: config, paths, the event bus, and device access.

The context hides *how* the Companion reaches the goggles so a plugin can say
"give me a ready Goggles 3" without knowing about service mode, and shares one
``rld status`` per poll between the plugins (:meth:`PluginContext.rld_status`). It also owns the
small on-disk record of which plugins are installed, so the UI can show state
even when the goggles are unplugged (the record is reconciled with the device
whenever one is connected).
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Callable, Optional, Tuple

from ..core.config import AppPaths, Config, _merge, write_json_atomic
from ..core.errors import OpendjError
from ..core.events import EventBus
from ..core.pilot_profiles import ProfileStore
from ..device.adb import Adb, find_adb
from ..device.detect import DeviceState, detect, ensure_developer_mode
from ..dji_ui.fonts import DjiFontStore
from ..dji_ui.presets import DJI_PRESETS, normalize_hex_color
from ..osd.fonts import STOCK_ID as STOCK_FONT
from ..osd.fonts import FontStore
from ..osd.input import KeyMapStore
from ..osd.surface import OverlayHub
from ..platform import rld

if TYPE_CHECKING:
    from ..platform.rld import RldStatus
    from .registry import Registry

Log = Callable[[str], None]

#: How long a device snapshot is reused. The GUI poll, the dashboard and each
#: plugin's status() all ask within the same second; every fresh probe is
#: several adb round-trips over the USB link the video stream also uses.
DETECT_TTL_S = 1.0

HANDED_OFF = "The goggles are with the ROTORLINK app in the browser; the Companion leaves adb alone."
HANDED_OFF_HINT = "Click 'Take the goggles back' in the Companion when you are done in the app."


class PluginContext:
    """Shared services passed to every plugin method."""

    def __init__(self, config: Config, paths: AppPaths, bus: EventBus):
        self.config = config
        self.paths = paths
        self.bus = bus
        self._record_path = paths.data / "plugins.json"
        self._record_lock = threading.Lock()
        self._detect_lock = threading.Lock()
        self._detected: Optional[Tuple[float, DeviceState]] = None
        self._rld_lock = threading.Lock()
        self._rld: Optional[Tuple[float, Optional[str], "Optional[RldStatus]"]] = None
        #: The goggles are handed to the ROTORLINK web app (:meth:`hand_off`).
        self.handed_off = False
        self._config_lock = threading.Lock()
        self._fonts: Optional[FontStore] = None
        self._dji_fonts: Optional[DjiFontStore] = None
        #: The registry this context belongs to (set by Registry). The menu uses
        #: it to list plugins and to start/stop them through the usual locks.
        self.registry: Optional["Registry"] = None
        #: Everything drawn over the stream (menu, OSD readouts). Front ends
        #: attach a sink (the GUI's overlay window) to show it.
        self.overlay = OverlayHub()

    # -- logging ------------------------------------------------------------
    def log(self, message: str, level: str = "info", source: str = "plugin") -> None:
        self.bus.log(message, level=level, source=source)

    def logger(self, source: str) -> Log:
        return lambda m: self.bus.log(m, source=source)

    # -- device access ------------------------------------------------------
    def detect(self, max_age: float = DETECT_TTL_S) -> DeviceState:
        """Read-only snapshot of the connected goggles.

        A snapshot younger than ``max_age`` seconds is reused, and concurrent
        callers wait for one shared probe instead of each running their own.
        ``max_age=0`` forces a fresh probe.
        """
        if self.handed_off:
            return DeviceState(present=False, detail=HANDED_OFF)
        with self._detect_lock:
            hit = self._detected
            if hit is not None and max_age > 0 and time.monotonic() - hit[0] < max_age:
                return hit[1]
            state = detect(self.config.adb_path(), log=self.logger("device"))
            self._detected = (time.monotonic(), state)
            return state

    def invalidate_detect(self) -> None:
        """Forget the cached snapshots (the device state just changed)."""
        with self._detect_lock:
            self._detected = None
        with self._rld_lock:
            self._rld = None

    def hand_off(self, on: bool = True) -> None:
        """Leave the goggles to the ROTORLINK web app, or take them back.

        The browser reaches the goggles over WebUSB and cannot while an adb server holds
        their USB interface; every adb call (also a status poll) starts that server again.
        So while handed off nothing here touches adb, and the adb server is stopped.
        """
        self.handed_off = bool(on)
        self.invalidate_detect()
        if on:
            try:
                Adb(find_adb(self.config.adb_path())).kill_server()
            except Exception as exc:  # noqa: BLE001 - no adb: nothing holds the interface
                self.log(f"adb kill-server: {exc}", level="debug", source="device")
        self.bus.status("goggles", "handed-off" if on else "taken-back",
                        "the ROTORLINK app has the goggles" if on else "the Companion has the goggles")

    def rld_status(self, max_age: float = DETECT_TTL_S,
                   state: Optional[DeviceState] = None) -> "Optional[RldStatus]":
        """``rld status`` of the connected goggles (cached like :meth:`detect`); None when
        none are ready over adb or ROTORLINK is not installed. Never raises."""
        st = state or self.detect(max_age)
        key = st.serial if st.adb_ready else None
        with self._rld_lock:
            hit = self._rld
            if hit is not None and max_age > 0 and hit[1] == key and time.monotonic() - hit[0] < max_age:
                return hit[2]
        s = None
        if key is not None:
            try:
                s = rld.status(self.adb_for(st))
            except Exception as exc:  # noqa: BLE001 - shown as "unknown", never breaks a status
                self.log(f"rld status: {getattr(exc, 'message', exc)}", level="debug", source="rotorlink")
        with self._rld_lock:
            self._rld = (time.monotonic(), key, s)
        return s

    def open_goggles(self, log: Optional[Log] = None, state: Optional[DeviceState] = None) -> Adb:
        """Return an :class:`Adb` bound to a developer-mode-ready Goggles 3.

        Enters service mode first if the goggles are stock on USB. Raises typed
        errors (DeviceNotFound / UnsupportedModel / ServiceModeError / TwoGoggles).
        No full ``detect()`` is needed first: an adb-ready Goggles 3 is found
        directly, and the USB enable path reads the device's name itself.
        """
        if self.handed_off:
            raise OpendjError("The goggles are with the ROTORLINK app.", hint=HANDED_OFF_HINT)
        log = log or self.logger("device")
        adb = Adb(find_adb(self.config.adb_path()))
        return ensure_developer_mode(adb, state=state, log=log)

    def adb_for(self, state: DeviceState) -> Adb:
        """:class:`Adb` bound to the Goggles 3 a :meth:`detect` snapshot found
        (that snapshot already applied the ``e3t_zv902`` gate). For read-only use."""
        return Adb(find_adb(self.config.adb_path()), serial=state.serial)

    # -- menu / OSD services -----------------------------------------------
    @property
    def fonts(self) -> FontStore:
        """The PC-side font pack store (``<data>/fonts``)."""
        if self._fonts is None:
            self._fonts = FontStore(self.paths.data / "fonts", log=self.logger("fonts"))
        return self._fonts

    @property
    def dji_fonts(self) -> DjiFontStore:
        """The PC-side Base DJI UI SFNT (.ttf / .otf) font store (``<data>/dji_ui_fonts``)."""
        if self._dji_fonts is None:
            self._dji_fonts = DjiFontStore(
                self.paths.data / "dji_ui_fonts", log=self.logger("dji_ui")
            )
        return self._dji_fonts

    @property
    def profiles(self) -> ProfileStore:
        return ProfileStore(self.paths.data / "profiles.json")

    @property
    def keymaps(self) -> KeyMapStore:
        """The goggles' button codes learned on this PC (``<data>/buttons.json``)."""
        return KeyMapStore(self.paths.data / "buttons.json")

    def osd_prefs(self):
        """The menu/OSD preferences in effect: a font pack is only used while
        the OSD / Font Engine plugin is installed; otherwise the stock font."""
        p = self.config.osd
        if p.font != STOCK_FONT and not self.is_recorded_installed("osd_font"):
            return replace(p, font=STOCK_FONT)
        return p

    def save_config(self) -> None:
        with self._config_lock:
            self.config.save(self.paths)

    def update_osd(self, **changes) -> None:
        """Change menu/OSD preferences (type- and range-checked like config.json),
        save them, and tell the menu and the OSD to redraw."""
        with self._config_lock:
            _merge(self.config.osd, changes)
            self.config.save(self.paths)
        self.bus.status("osd", "style", ", ".join(f"{k}={v}" for k, v in changes.items()))

    def update_stream(self, **changes) -> None:
        """Change stream defaults (checked like config.json) and save. They take
        effect when the stream next starts; see :meth:`apply_stream` for a
        running one."""
        with self._config_lock:
            _merge(self.config.stream, changes)
            self.config.save(self.paths)
        self.bus.status("osd", "settings", ", ".join(f"{k}={v}" for k, v in changes.items()))

    def update_pip(self, **changes) -> None:
        """Change picture-in-picture settings (checked like config.json) and save."""
        with self._config_lock:
            _merge(self.config.pip, changes)
            self.config.save(self.paths)
        self.bus.status("pip", "settings", ", ".join(f"{k}={v}" for k, v in changes.items()))

    def apply_stream(self, **changes) -> Optional[str]:
        """Save stream settings, and apply the ones a running stream can take
        (bitrate, key-frame period) right away. Returns a note for the UI, or
        None when nothing streams."""
        self.update_stream(**changes)
        return self.stream_changed(changes)

    def stream_changed(self, keys) -> Optional[str]:
        """Settings ``keys`` were just saved: push the live ones to a running
        stream. A note for the UI, or None when nothing streams."""
        from .sim_display.live import LIVE_KEYS

        keys = list(keys)
        reg = self.registry
        if not keys or reg is None:
            return None
        try:
            sim = reg.get("sim_display")
        except Exception:  # noqa: BLE001 - a registry without Sim Display
            return None
        if not sim.is_running():
            return None
        live = {k: getattr(self.config.stream, k) for k in keys if k in LIVE_KEYS}
        if live:
            sim.request_live(**live)
        if any(k not in LIVE_KEYS for k in keys):
            return "Saved · restart the stream to apply"
        return "✓ applying now"

    def update_startup(self, **changes) -> None:
        """Update PC startup preferences (``auto_rearm``, ``auto_stream``) and save."""
        allowed = {k: v for k, v in changes.items() if k in ("auto_rearm", "auto_stream")}
        with self._config_lock:
            _merge(self.config, allowed)
            if self.config.auto_stream:
                self.config.auto_rearm = True
            self.config.save(self.paths)
        self.bus.status("startup", "updated", ", ".join(f"{k}={v}" for k, v in allowed.items()))

    def update_dji_ui(self, **changes) -> None:
        """Update the DJI UI colour and font settings (PC-side design and preview) and save."""
        norm = dict(changes)
        color_keys = ("accent_hex", "text_hex", "panel_hex")
        for ck, fb in (("accent_hex", "#38BDF8"), ("text_hex", "#E0F2FE"), ("panel_hex", "#0B1324")):
            if ck in norm and isinstance(norm[ck], str):
                norm[ck] = normalize_hex_color(norm[ck], fb)
        if any(ck in norm for ck in color_keys) and "preset" not in norm:
            norm["preset"] = "custom"
        elif "preset" in norm and isinstance(norm["preset"], str):
            pid = norm["preset"].strip().lower()
            norm["preset"] = pid
            if pid in DJI_PRESETS and pid != "custom" and not any(ck in norm for ck in color_keys):
                p = DJI_PRESETS[pid]
                norm.setdefault("accent_hex", p.accent_hex)
                norm.setdefault("text_hex", p.text_hex)
                norm.setdefault("panel_hex", p.panel_hex)
        with self._config_lock:
            _merge(self.config.dji_ui, norm)
            self.config.save(self.paths)
        self.bus.status("dji_ui", "theme", ", ".join(f"{k}={v}" for k, v in norm.items()))

    def apply_profile(self, profile_id: str) -> list:
        """Apply a pilot profile, save, and announce it. Returns the stream
        settings that changed (they apply from the next stream start)."""
        with self._config_lock:
            changed = self.profiles.apply(profile_id, self.config)
            self.config.save(self.paths)
        self.bus.status("profile", "applied", profile_id, changed=changed)
        self.bus.status("osd", "style", f"profile {profile_id}")
        return changed

    def save_profile(self, name: str = ""):
        """Store the current settings as a new pilot profile and make it active."""
        with self._config_lock:
            prof = self.profiles.save_current(self.config, name)
            self.config.profile = prof.id
            self.config.save(self.paths)
        self.bus.status("profile", "saved", prof.id)
        return prof

    # -- installed-state record --------------------------------------------
    def _load(self) -> dict:
        try:
            data = json.loads(self._record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict) -> None:
        self.paths.ensure()
        write_json_atomic(self._record_path, data)

    def is_recorded_installed(self, plugin_id: str) -> bool:
        entry = self._load().get(plugin_id)
        return bool(entry.get("installed")) if isinstance(entry, dict) else False

    def record_installed(self, plugin_id: str, installed: bool, **extra) -> None:
        with self._record_lock:                 # read-modify-write from several threads
            data = self._load()
            entry = data.get(plugin_id)
            entry = entry if isinstance(entry, dict) else {}
            entry.update(installed=installed, updated_at=time.time(), **extra)
            data[plugin_id] = entry
            self._save(data)

    def record(self) -> dict:
        return self._load()
