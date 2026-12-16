"""A stand-in for the goggles' PC Display bridge on the video interface (no USB needed)."""

from __future__ import annotations

import threading
import time

from opendj.media import pcdisplay as pd


class FakeBridge:
    """The video interface: answers only after the PC's first bytes; drops video that comes
    before an acknowledged Configure or before a keyframe, as pcdisplay_bridge does."""

    max_packet = 512

    def __init__(self, version=4, status=0, stale=b"", fail_after_videos=None):
        self.version, self.status = version, status
        self.fail_after_videos = fail_after_videos
        self.inbox = bytearray(stale)
        self.lock = threading.Lock()
        self.reader = pd.RecordReader()
        self.got: list[tuple[str, object]] = []
        self.configured = False
        self.errors: list[str] = []

    def _send(self, env):
        with self.lock:
            self.inbox += pd.record(env)

    push = _send  # a test sends the bridge's own messages (Log, Pose) with it

    def videos(self):
        return [v for k, v in self.got if k == "video"]

    def write(self, data, timeout_ms):
        for env in self.reader.feed(data):
            top = pd.parse(env)
            if pd.F_PING in top:
                if not any(k == "ping" for k, _ in self.got):
                    self._send(
                        pd.envelope(
                            pd.F_INFO,
                            pd.f_varint(1, self.version)
                            + pd.f_varint(2, 1920)
                            + pd.f_varint(3, 1080)
                            + pd.f_varint(4, 2),
                        )
                    )
                pc_us = pd._int(pd.parse(top[pd.F_PING][0]), 1)
                self._send(pd.envelope(pd.F_PONG, pd.f_varint(1, pc_us) + pd.f_varint(2, pc_us + 1000)))
                self.got.append(("ping", pc_us))
            elif pd.F_CONFIGURE in top:
                self.configured = self.status == 0
                self._send(pd.envelope(66, pd.f_varint(2, self.status), pd._str(top, 1)))
                self.got.append(("configure", pd._str(top, 1)))
            elif pd.F_VIDEO in top:
                if self.fail_after_videos is not None and len(self.videos()) >= self.fail_after_videos:
                    raise OSError("the goggles went away")
                v = pd.parse(top[pd.F_VIDEO][0])
                if not self.configured:
                    self.errors.append("video without a matching acknowledged Configure")
                self.got.append(("video", bool(pd._int(v, 3))))
            elif pd.F_CONTROL in top:
                c = pd.parse(top[pd.F_CONTROL][0])
                self.got.append(("control", (pd._int(c, 1), bool(pd._int(c, 2)))))

    def read(self, size, timeout_ms):
        with self.lock:
            if self.inbox:
                data = bytes(self.inbox[:size])
                del self.inbox[:size]
                return data
        time.sleep(0.005)
        return b""

    def close(self):
        pass
