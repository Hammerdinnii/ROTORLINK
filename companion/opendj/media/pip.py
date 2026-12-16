"""Picture-in-picture: a second video source in a corner of the goggles' picture.

The PiP is drawn the same way as the menu: as a layer on the
:class:`~opendj.osd.surface.OverlayHub`, which the GUI shows as a click-through
window on the captured monitor. Sim Display's capture carries it into the
goggles' picture. The main stream's encoder is not touched, so the PiP adds
**no delay to the sim**; its own delay is the source's (a webcam is typically
a few frames behind).

A :class:`PipSource` runs one FFmpeg process that opens the source, scales it
to the PiP size, draws the border and writes raw RGBA frames to a pipe.
Sources:

``test``      FFmpeg's test card (placing the PiP without a camera)
a device      a camera, capture card or USB analog receiver (:mod:`.devices`)
``url``       anything FFmpeg opens: ``udp://``, ``rtsp://``, ``srt://``, a file.
              The native-video relay (``opendj native receive --relay``) is one
``realview``  the goggles' own front cameras. **Research**: no path from them to
              the PC is known yet (docs/legacy/PIP_AND_BITRATE.md), so it is listed but
              cannot be chosen.
"""
from __future__ import annotations

import subprocess
import threading
import time
from collections import deque
from typing import Callable, List, Optional, Tuple

from ..core.errors import StreamError
from ..core.subproc import no_window
from . import devices as dv

CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")
SIZES = (20, 28, 36, 44)               # PiP width, percent of the picture
MARGIN = 28                            # px from the picture's edge (1080p frame)
BORDER = 3                             # px of accent colour around the video
ASPECT = 16 / 9

REALVIEW_REASON = ("Real View needs a way to get the goggles' front cameras to the PC, "
                   "which is not known yet (research; docs/legacy/PIP_AND_BITRATE.md).")


def pip_rect(viewport: Tuple[int, int, int, int], corner: str = "bottom-left", size_pct: int = 28,
             aspect: float = ASPECT, margin: int = MARGIN) -> Tuple[int, int, int, int]:
    """Where the PiP goes, in frame pixels ``(x, y, w, h)``, border included.

    ``viewport`` is the part of the 1080p frame the captured screen fills
    (:func:`~opendj.osd.surface.content_viewport`), so the PiP never lands in
    the black bars. Width and height are even (FFmpeg's scaler likes that).
    """
    vx, vy, vw, vh = viewport
    size_pct = max(10, min(50, int(size_pct)))
    w = max(64, int(vw * size_pct / 100)) // 2 * 2
    h = max(36, int((w - 2 * BORDER) / aspect) + 2 * BORDER) // 2 * 2
    w, h = min(w, vw - 2 * margin) // 2 * 2, min(h, vh - 2 * margin) // 2 * 2
    corner = corner if corner in CORNERS else "bottom-left"
    x = vx + margin if corner.endswith("left") else vx + vw - margin - w
    y = vy + margin if corner.startswith("top") else vy + vh - margin - h
    return x, y, w, h


def input_args(source: str, url: str = "", device: Optional[dv.VideoDevice] = None,
               fps: int = 30) -> List[str]:
    """FFmpeg input arguments for a PiP source."""
    if source == "test":
        return ["-re", "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate={fps}"]
    if source == "realview":
        raise StreamError("Real View is not available yet.", hint=REALVIEW_REASON)
    if source == "url":
        if not url:
            raise StreamError("No PiP address is set.",
                              hint="Set one, e.g.: opendj pip set --url udp://127.0.0.1:5600")
        return ["-fflags", "nobuffer", "-flags", "low_delay", "-probesize", "500000",
                "-analyzeduration", "500000", "-i", url]
    if device is None:
        raise StreamError(f"The PiP camera '{source}' is not connected.")
    return dv.input_args(device.backend, device.id)


def pip_command(ffmpeg: str, inputs: List[str], w: int, h: int, fps: int = 30,
                border_rgb: Tuple[int, int, int] = (78, 161, 255)) -> List[str]:
    """FFmpeg argv: open the source, fit it into ``w x h`` (border included),
    write raw RGBA frames to stdout."""
    iw, ih = w - 2 * BORDER, h - 2 * BORDER
    color = "0x%02x%02x%02x" % tuple(border_rgb[:3])
    vf = (f"scale={iw}:{ih}:force_original_aspect_ratio=decrease:flags=bilinear,"
          f"pad={iw}:{ih}:(ow-iw)/2:(oh-ih)/2:color=black,"
          f"pad={w}:{h}:{BORDER}:{BORDER}:color={color},fps={fps},format=rgba")
    return ([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error"] + inputs
            + ["-an", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"])


class PipSource:
    """One running PiP source. ``on_frame(rgba_bytes)`` is called from a worker
    thread for each frame; ``on_end(reason)`` once, if it stops on its own."""

    def __init__(self, cmd: List[str], w: int, h: int,
                 on_frame: Callable[[bytes], None], on_end: Callable[[str], None] = lambda _r: None,
                 popen: Callable = subprocess.Popen):
        self.cmd, self.w, self.h = cmd, w, h
        self._on_frame, self._on_end = on_frame, on_end
        self._popen = popen
        self._proc: Optional[subprocess.Popen] = None
        self._halt = threading.Event()
        self._errors: deque = deque(maxlen=6)
        self._err_thread: Optional[threading.Thread] = None
        self.frames = 0
        self.state = "stopped"          # stopped | starting | running | ended
        self.detail = ""
        self._times: deque = deque(maxlen=30)

    @property
    def fps(self) -> float:
        t = list(self._times)
        if len(t) < 2 or t[-1] <= t[0]:
            return 0.0
        return (len(t) - 1) / (t[-1] - t[0])

    def start(self) -> None:
        self._halt.clear()
        try:
            self._proc = self._popen(self.cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     **no_window())
        except OSError as exc:
            self.state, self.detail = "ended", f"could not start FFmpeg: {exc}"
            raise StreamError(f"Could not start the PiP source: {exc}") from exc
        self.state = "starting"
        self._err_thread = threading.Thread(target=self._stderr, name="opendj-pip-err", daemon=True)
        self._err_thread.start()
        threading.Thread(target=self._read, name="opendj-pip", daemon=True).start()

    def _read(self) -> None:
        proc, n = self._proc, self.w * self.h * 4
        reason = "the PiP source ended"
        try:
            while not self._halt.is_set():
                buf = proc.stdout.read(n)
                if len(buf) < n:
                    break
                self.frames += 1
                self._times.append(time.monotonic())
                self.state = "running"
                try:
                    self._on_frame(buf)
                except Exception as exc:  # noqa: BLE001 - a sink bug must not kill the reader
                    reason = f"showing the PiP failed: {exc}"
                    break
        except (OSError, ValueError) as exc:
            reason = f"PiP read error: {exc}"
        if not self._halt.is_set():
            self._kill()
            self._err_thread.join(1.0)          # FFmpeg's last words say why it ended
            err = "; ".join(self._errors)
            self.state, self.detail = "ended", (f"{reason}: {err}" if err else reason)
            self._on_end(self.detail)

    def _stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        for raw in iter(proc.stderr.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if line:
                self._errors.append(line[:200])

    def _kill(self) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=0.3)              # it may be blocked writing a frame nobody reads
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                pass

    def stop(self) -> None:
        self._halt.set()
        self._kill()
        self.state = "stopped"

    def running(self) -> bool:
        return self.state in ("starting", "running")
