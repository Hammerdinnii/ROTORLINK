"""Video capture devices: webcams, HDMI capture cards, USB analog FPV receivers.

Sim Display can stream a capture device instead of the desktop, and the PiP
plugin can show one in a corner of the picture. Anything the operating system
sees as a camera works, which includes the common 5.8 GHz analog receivers
that plug in over USB and present themselves as a UVC camera. That is how
OPENDJ shows analog FPV in the goggles **without touching the goggles' radio**
(docs/legacy/ANALOG_VRX.md).

FFmpeg opens the devices through each system's own capture API:

==========  ==============  ==================================================
system      backend         how OPENDJ lists the devices
==========  ==============  ==================================================
Windows     ``dshow``       ``ffmpeg -list_devices true -f dshow -i dummy``
macOS       ``avfoundation`` ``ffmpeg -f avfoundation -list_devices true -i ""``
Linux       ``v4l2``        ``/sys/class/video4linux/video*/name`` (no FFmpeg)
==========  ==============  ==================================================

A device is saved by **name** (``stream.device``), because indexes and node
numbers change when things are plugged in. It is looked up again by name each
time a stream starts (:func:`find_device`).

The parsers are pure functions over the text FFmpeg prints and are unit-tested
on recorded output of both the old and the new FFmpeg formats.
"""
from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from ..core.errors import StreamError
from ..core.subproc import TEXT, no_window

BACKENDS = ("dshow", "avfoundation", "v4l2")

_PREFIX = re.compile(r"^\[[^\]]*@ [^\]]*\]\s?")      # "[dshow @ 0000020c...] "


@dataclass(frozen=True)
class VideoDevice:
    id: str           # what FFmpeg opens: a dshow name, an avfoundation index, /dev/videoN
    name: str         # what the user sees and what the config stores
    backend: str      # dshow | avfoundation | v4l2
    detail: str = ""  # e.g. the dshow alternative name, the v4l2 node

    def as_dict(self) -> dict:
        return asdict(self)


def backend_for_platform(platform: str = sys.platform) -> str:
    if platform.startswith("win"):
        return "dshow"
    if platform == "darwin":
        return "avfoundation"
    return "v4l2"


# --------------------------------------------------------------------------- #
# Parsers (pure)
# --------------------------------------------------------------------------- #
def _strip(line: str) -> str:
    return _PREFIX.sub("", line.rstrip("\r\n"))


def parse_dshow(text: str) -> List[VideoDevice]:
    """Video devices from ``-list_devices true -f dshow``.

    FFmpeg 5+ prints ``"Name" (video)`` per device; FFmpeg 4 prints a
    ``DirectShow video devices`` heading, then ``"Name"`` lines. Each name is
    followed by an ``Alternative name "@device_..."`` line, which FFmpeg also
    accepts; it is used as the id when two devices share a name.
    """
    entries: List[list] = []                     # [name, is_video, alternative name]
    section = ""
    for raw in text.splitlines():
        line = _strip(raw).strip()
        low = line.lower()
        if low.startswith("directshow video devices"):
            section = "video"
            continue
        if low.startswith("directshow audio devices"):
            section = "audio"
            continue
        m = re.match(r'^alternative name\s+"(.*)"\s*$', line, re.I)
        if m:
            if entries and not entries[-1][2]:
                entries[-1][2] = m.group(1)
            continue
        m = re.match(r'^"(.*)"\s*(?:\(([^)]*)\))?\s*$', line)
        if m:
            kinds = (m.group(2) or "").lower()
            entries.append([m.group(1), ("video" in kinds) if kinds else section == "video", ""])
    video = [(name, alt) for name, is_video, alt in entries if is_video]
    names = [name for name, _ in video]
    out = []
    for name, alt in video:
        if names.count(name) > 1 and alt:          # two identical cameras: open by alt name
            out.append(VideoDevice(id=alt, name=f"{name} [{alt[-8:]}]", backend="dshow", detail=alt))
        else:
            out.append(VideoDevice(id=name, name=name, backend="dshow", detail=alt))
    return out


def parse_avfoundation(text: str) -> List[VideoDevice]:
    """Video devices from ``-f avfoundation -list_devices true``. Screens
    ("Capture screen N") are left out: the desktop source covers them."""
    out: List[VideoDevice] = []
    section = ""
    for raw in text.splitlines():
        line = _strip(raw).strip()
        low = line.lower()
        if low.startswith("avfoundation video devices"):
            section = "video"
            continue
        if low.startswith("avfoundation audio devices"):
            section = "audio"
            continue
        m = re.match(r"^\[(\d+)\]\s+(.+)$", line)
        if m and section == "video" and not m.group(2).lower().startswith("capture screen"):
            out.append(VideoDevice(id=m.group(1), name=m.group(2).strip(), backend="avfoundation"))
    return out


def list_v4l2(root: Path = Path("/sys/class/video4linux")) -> List[VideoDevice]:
    """Capture nodes from sysfs. A UVC camera has two nodes; the second one
    (``index`` 1) carries metadata, not pictures, and is skipped."""
    out: List[VideoDevice] = []
    try:
        nodes = sorted(root.iterdir(), key=lambda p: (len(p.name), p.name))
    except OSError:
        return out
    for node in nodes:
        if not re.fullmatch(r"video\d+", node.name):
            continue
        try:
            index = (node / "index").read_text().strip()
        except OSError:
            index = "0"
        if index not in ("", "0"):
            continue
        try:
            name = (node / "name").read_text().strip() or node.name
        except OSError:
            name = node.name
        out.append(VideoDevice(id=f"/dev/{node.name}", name=name, backend="v4l2",
                               detail=f"/dev/{node.name}"))
    return out


# --------------------------------------------------------------------------- #
# Listing and lookup
# --------------------------------------------------------------------------- #
def list_devices(ffmpeg: Optional[str], backend: Optional[str] = None,
                 run: Callable = subprocess.run, sys_root: Optional[Path] = None) -> List[VideoDevice]:
    """The capture devices on this PC. Never raises: no FFmpeg, no devices or
    a timeout all give an empty list."""
    backend = backend or backend_for_platform()
    if backend == "v4l2":
        return list_v4l2(sys_root) if sys_root else list_v4l2()
    if not ffmpeg:
        return []
    if backend == "dshow":
        cmd = [ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"]
    elif backend == "avfoundation":
        cmd = [ffmpeg, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""]
    else:
        return []
    try:
        r = run(cmd, capture_output=True, timeout=15, **TEXT, **no_window())
    except Exception:  # noqa: BLE001
        return []
    text = (r.stderr or "") + "\n" + (r.stdout or "")
    return parse_dshow(text) if backend == "dshow" else parse_avfoundation(text)


def find_device(devices: List[VideoDevice], wanted: str) -> Optional[VideoDevice]:
    """The device the user picked, by name (exact, then case-insensitive), id or node."""
    if not wanted:
        return None
    for d in devices:
        if d.name == wanted or d.id == wanted:
            return d
    low = wanted.lower()
    for d in devices:
        if d.name.lower() == low or d.detail.lower() == low:
            return d
    return None


def resolve(ffmpeg: Optional[str], wanted: str, backend: Optional[str] = None,
            devices: Optional[List[VideoDevice]] = None) -> VideoDevice:
    """Look the saved device up again; a clear error if it is not plugged in."""
    devices = list_devices(ffmpeg, backend) if devices is None else devices
    dev = find_device(devices, wanted)
    if dev is not None:
        return dev
    if not wanted:
        raise StreamError("No capture device is chosen.",
                          hint="Pick one in the Stream card, or: opendj devices")
    names = ", ".join(d.name for d in devices) or "none found"
    raise StreamError(f"The capture device '{wanted}' is not connected.",
                      hint=f"Devices on this PC: {names}.")


# --------------------------------------------------------------------------- #
# FFmpeg input
# --------------------------------------------------------------------------- #
def parse_mode(mode: str) -> Tuple[Optional[str], Optional[int]]:
    """``"1280x720@60"`` -> ``("1280x720", 60)``; ``""`` -> device default."""
    m = re.fullmatch(r"\s*(?:(\d{2,5})x(\d{2,5}))?\s*(?:@\s*(\d{1,3}))?\s*", mode or "")
    if not m:
        raise ValueError("a capture mode looks like 1280x720@60, 720x480 or @30")
    size = f"{m.group(1)}x{m.group(2)}" if m.group(1) else None
    return size, (int(m.group(3)) if m.group(3) else None)


def input_args(backend: str, device_id: str, mode: str = "") -> List[str]:
    """FFmpeg arguments that open one capture device, tuned for low delay
    (no input buffering beyond what the capture API itself does)."""
    size, fps = parse_mode(mode)
    opts = ["-fflags", "nobuffer", "-thread_queue_size", "8"]
    if size:
        opts += ["-video_size", size]
    if fps:
        opts += ["-framerate", str(fps)]
    if backend == "dshow":
        return opts + ["-f", "dshow", "-rtbufsize", "32M", "-i", f"video={device_id}"]
    if backend == "avfoundation":
        return opts + ["-f", "avfoundation", "-i", f"{device_id}:none"]
    if backend == "v4l2":
        return opts + ["-f", "v4l2", "-i", device_id]
    raise ValueError(f"unknown capture backend {backend!r}")
