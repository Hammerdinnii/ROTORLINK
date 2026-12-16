"""Application paths and user configuration.

OPENDJ runs in **local mode** by default: no account, nothing phones home,
everything is on the user's machine. An optional **account mode** is sketched
for parity with hosted companions (plugin entitlements, sync), but it is never
required to install or stream.

Paths follow each OS's convention so uninstalling is predictable:

- Windows : ``%LOCALAPPDATA%\\OPENDJ``
- macOS   : ``~/Library/Application Support/OPENDJ``
- Linux   : ``$XDG_DATA_HOME/opendj`` or ``~/.local/share/opendj``

Packaged, read-only assets (the dashboard web UI, the ROTORLINK web app's build in
``assets/web`` when the app was packaged with it) live next to the code and are
found relative to this file, so they work both from a source checkout and from a
frozen (PyInstaller) build.
"""
from __future__ import annotations

import json
import os
import sys
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Optional

APP_NAME = "ROTORLINK"
OPENTRACK_DEFAULT_PORT = 4242          # opentrack "UDP over network" input
EP_PORT = 42420                        # Eyepiece TCP port (canonical: opendj.media.ep_protocol.EP_PORT)


# --------------------------------------------------------------------------- #
# Small file helpers
# --------------------------------------------------------------------------- #
def write_json_atomic(path: Path, data) -> None:
    """Write ``data`` as JSON so a crash or power loss mid-write can never leave
    a truncated file: write a sibling temp file, then rename it over ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #
def _data_root() -> Path:
    env = os.environ.get("ROTORLINK_HOME") or os.environ.get("OPENDJ_HOME")
    if env:
        return Path(env)
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")
        return Path(base) / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    base = os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")
    return Path(base) / "rotorlink"


def _package_dir() -> Path:
    # opendj/core/config.py -> opendj/
    return Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class AppPaths:
    """Resolved locations. ``data``/``logs`` are writable; ``assets`` is read-only."""
    data: Path
    logs: Path
    config_file: Path
    assets: Path
    web: Path

    @classmethod
    def resolve(cls) -> "AppPaths":
        data = _data_root()
        pkg = _package_dir()
        return cls(
            data=data,
            logs=data / "logs",
            config_file=data / "config.json",
            assets=pkg / "assets",
            web=pkg / "dashboard" / "web",
        )

    def ensure(self) -> "AppPaths":
        self.data.mkdir(parents=True, exist_ok=True)
        self.logs.mkdir(parents=True, exist_ok=True)
        return self


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
@dataclass
class StreamDefaults:
    """Defaults for a Sim Display stream; the goggles panel is fixed 1080p."""
    fps: int = 100                     # 60–100+; 100 matches the receiver's clock
    mbit: float = 40.0                 # target H.264 bitrate over USB
    display: int = 0                   # which monitor (0 = primary)
    keyframe_s: int = 3                # IDR period in seconds
    opentrack_port: int = OPENTRACK_DEFAULT_PORT   # 0 disables head-tracking forward
    encoder: str = ""                  # "" = auto-pick (NVENC > AMF > QSV > x264)
    source: str = "desktop"            # "desktop" | "device" (camera, capture card, USB analog receiver)
    device: str = ""                   # source "device": its name (opendj devices)
    device_mode: str = ""              # source "device": "WxH@fps", "" = the device's default


@dataclass
class PipPrefs:
    """Picture-in-picture: a second source in a corner of the goggles' picture, drawn on the
    PC into the Sim Display stream."""
    source: str = "test"               # "test" | a capture device name | "url" | "realview"
    url: str = ""                      # source "url": any FFmpeg input (udp://, rtsp://, srt://, a file)
    corner: str = "bottom-left"        # top-left | top-right | bottom-left | bottom-right
    size: int = 28                     # width, percent of the picture
    fps: int = 30                      # frames drawn per second


@dataclass
class OsdPrefs:
    """The PC-drawn menu and OSD: font pack, FC type, look, readouts."""
    font: str = "stock"                # font pack id ("stock" = built-in fallback / Default)
    fc_type: str = "Betaflight"        # "Betaflight" | "INAV" | "ArduPilot" | "Kiss"
    theme: str = "midnight"            # opendj.osd.theme.THEMES
    accent: str = ""                   # "" = the theme's own; else opendj.osd.theme.ACCENTS
    opacity: int = 92                  # panel opacity, percent
    text_px: int = 36                  # menu line height on the 1080p panel
    menu_side: str = "right"           # "right" | "left"
    menu_width: int = 560              # px on the 1080p panel
    readouts: bool = False             # OSD readout box while streaming
    readout_items: str = "fps,bitrate,link"
    readout_corner: str = "top-left"


@dataclass
class DjiUiPrefs:
    """DJI Base UI colour and font design (previewed on the PC)."""
    enabled: bool = True               # the theme is used in the preview
    preset: str = "stock"              # stock | cyber_cyan | tactical_amber | rotor_green | night_red | ...
    accent_hex: str = "#38BDF8"        # menu highlights, active pills & sliders
    text_hex: str = "#E0F2FE"          # DJI UI text & telemetry icons
    panel_hex: str = "#0B1324"         # translucent dark DJI menu cards & HUD bars
    tint_strength: int = 75            # 0..100 panel tint percentage
    preserve_warnings: bool = True     # keep critical red/amber battery & link warnings untouched!
    font: str = "stock"                # "stock" | built-in FPV .ttf id | imported .ttf/.otf id


#: Accepted ranges for numeric settings; a value outside its range (hand-edited
#: config.json) falls back to the default instead of breaking the encoder.
_RANGES = {
    "fps": (1, 240), "mbit": (0.1, 200.0), "display": (0, 16), "keyframe_s": (1, 60),
    "opentrack_port": (0, 65535), "dashboard_port": (1, 65535), "ep_port": (1, 65535),
    "opacity": (30, 100), "text_px": (20, 72), "menu_width": (320, 960),
    "size": (10, 50), "tint_strength": (0, 100),
}

#: Accepted values for settings with a fixed set of choices.
_CHOICES = {
    "fc_type": ("Betaflight", "INAV", "ArduPilot", "Kiss"),
    "corner": ("top-left", "top-right", "bottom-left", "bottom-right"),
    "preset": (
        "stock",
        "cyber_cyan",
        "tactical_amber",
        "rotor_green",
        "night_red",
        "stealth_violet",
        "custom",
    ),
}
_STREAM_SOURCES = ("desktop", "device")      # StreamDefaults.source (PiP sources are open-ended)


def _merge(obj, raw: dict) -> None:
    """Copy values from ``raw`` onto dataclass ``obj`` where the key is a known
    field and the value has the field's type and range; keep the default otherwise."""
    for f in fields(obj):
        if f.name not in raw:
            continue
        cur, val = getattr(obj, f.name), raw[f.name]
        if isinstance(cur, bool):
            ok = isinstance(val, bool)
        elif isinstance(cur, int):
            ok = isinstance(val, int) and not isinstance(val, bool)
        elif isinstance(cur, float):
            ok = isinstance(val, (int, float)) and not isinstance(val, bool)
            if ok:
                val = float(val)
        elif isinstance(cur, str):
            ok = isinstance(val, str)
        else:
            ok = False                     # nested dataclasses are merged by the caller
        if ok and f.name in _RANGES:
            lo, hi = _RANGES[f.name]
            ok = lo <= val <= hi
        if ok and f.name == "source" and isinstance(obj, StreamDefaults):
            ok = val in _STREAM_SOURCES
        elif ok and _CHOICES.get(f.name):
            ok = val in _CHOICES[f.name]
        if ok:
            setattr(obj, f.name, val)


@dataclass
class Config:
    """Persisted user settings. All optional; sane defaults for a first run."""
    mode: str = "local"                # "local" | "account"
    account_email: str = ""            # account mode only; never required
    ffmpeg: str = ""                   # override; else OPENDJ_FFMPEG env, else PATH
    adb: str = ""                      # override; else OPENDJ_ADB env, else PATH
    dashboard_host: str = "127.0.0.1"
    dashboard_port: int = 8765
    ep_port: int = EP_PORT             # 42420
    accepted_risk: bool = False        # user ticked the safety acknowledgement
    auto_rearm: bool = False           # start the mods when goggles with ROTORLINK connect over USB
    auto_stream: bool = False          # also start the PC Sim Display stream on USB connect
    profile: str = "default"           # the pilot profile last applied
    stream: StreamDefaults = field(default_factory=StreamDefaults)
    osd: OsdPrefs = field(default_factory=OsdPrefs)
    pip: PipPrefs = field(default_factory=PipPrefs)
    dji_ui: DjiUiPrefs = field(default_factory=DjiUiPrefs)

    # -- persistence --------------------------------------------------------
    @classmethod
    def load(cls, paths: AppPaths) -> "Config":
        """Load settings. Anything missing, unreadable, of the wrong type or out of
        range keeps its default: a damaged config.json must never stop the app."""
        try:
            raw = json.loads(paths.config_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        cfg = cls()
        if not isinstance(raw, dict):
            return cfg
        _merge(cfg, raw)
        if isinstance(raw.get("stream"), dict):
            _merge(cfg.stream, raw["stream"])
        if isinstance(raw.get("osd"), dict):
            _merge(cfg.osd, raw["osd"])
        if isinstance(raw.get("pip"), dict):
            _merge(cfg.pip, raw["pip"])
        if isinstance(raw.get("dji_ui"), dict):
            _merge(cfg.dji_ui, raw["dji_ui"])
        return cfg

    def save(self, paths: AppPaths) -> None:
        paths.ensure()
        write_json_atomic(paths.config_file, asdict(self))

    # -- tool resolution ----------------------------------------------------
    def ffmpeg_path(self) -> Optional[str]:
        return self.ffmpeg or os.environ.get("OPENDJ_FFMPEG") or None

    def adb_path(self) -> Optional[str]:
        return self.adb or os.environ.get("OPENDJ_ADB") or None


@dataclass
class AppContext:
    """The one object the GUI, dashboard and CLI share: paths + config + bus.

    Built once at start-up by :func:`build_context`. The event bus and logging
    handle are attached by the entry point so every front end sees the same
    stream of events.
    """
    paths: AppPaths
    config: Config

    @classmethod
    def build(cls) -> "AppContext":
        paths = AppPaths.resolve().ensure()
        return cls(paths=paths, config=Config.load(paths))
