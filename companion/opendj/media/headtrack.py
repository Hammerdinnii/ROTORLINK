"""Head tracking: forward goggles pose to opentrack, keep the latest pose.

The goggles report head orientation (yaw/pitch/roll) back over the Eyepiece
socket at ~100 Hz. OPENDJ forwards each pose to opentrack's "UDP over network"
input (six little-endian doubles: x, y, z, yaw, pitch, roll), which a simulator
reads for in-sim head look. Only the three rotation axes are driven; position is
left at zero.

Ported from Shramko Goggles Link ``eyepiece-pc/eyepiece_pc.py`` (``OpentrackForwarder``).
"""
from __future__ import annotations

import socket
import struct
import threading
import time
from collections import deque
from typing import Deque, Optional

OPENTRACK_DEFAULT_PORT = 4242


class OpentrackForwarder:
    """Send yaw/pitch/roll to opentrack. ``port=0`` disables (a no-op forwarder)."""

    _PKT = struct.Struct("<6d")

    def __init__(self, port: int = OPENTRACK_DEFAULT_PORT, host: str = "127.0.0.1"):
        self.addr = (host, port)
        self.sock: Optional[socket.socket] = (
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) if port else None)

    def send(self, yaw: float, pitch: float, roll: float) -> None:
        if self.sock:
            try:
                self.sock.sendto(self._PKT.pack(0.0, 0.0, 0.0, yaw, pitch, roll), self.addr)
            except OSError:
                pass

    def close(self) -> None:
        if self.sock:
            try:
                self.sock.close()
            finally:
                self.sock = None


class PoseTracker:
    """Keeps the most recent pose and forwards it; tracks a simple update rate.

    The streamer calls :meth:`update` for every EP_POSE message. The GUI/dashboard
    read :attr:`latest` and :attr:`hz` to show "head tracking: active, 98 Hz".
    """

    def __init__(self, opentrack_port: int = OPENTRACK_DEFAULT_PORT):
        self.forwarder = OpentrackForwarder(opentrack_port)
        self.latest: Optional[dict] = None
        self._lock = threading.Lock()
        self._stamps: Deque[float] = deque()   # recent monotonic times for the rate estimate
        self._count = 0
        #: False pauses forwarding to opentrack (poses are still counted). The
        #: on-goggles menu's "Head tracking" switch sets this; it is PC-side only.
        self.forwarding = True

    def update(self, pose: dict) -> None:
        now = time.monotonic()
        with self._lock:
            self.latest = pose
            self._count += 1
            self._stamps.append(now)
            cutoff = now - 1.0
            while self._stamps and self._stamps[0] < cutoff:
                self._stamps.popleft()
        if self.forwarding:
            self.forwarder.send(pose.get("yaw", 0.0), pose.get("pitch", 0.0), pose.get("roll", 0.0))

    @property
    def hz(self) -> int:
        with self._lock:
            return len(self._stamps)

    @property
    def count(self) -> int:
        with self._lock:
            return self._count

    @property
    def active(self) -> bool:
        return self.hz > 0

    def close(self) -> None:
        self.forwarder.close()


if __name__ == "__main__":
    t = PoseTracker(opentrack_port=0)          # port 0 => no real socket
    for i in range(5):
        t.update(dict(yaw=float(i), pitch=0.0, roll=0.0))
    assert t.count == 5 and t.latest["yaw"] == 4.0
    print("headtrack self-check OK; count=%d hz=%d" % (t.count, t.hz))
