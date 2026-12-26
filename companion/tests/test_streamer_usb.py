"""The streamer on the USB transport, against the fake PC Display bridge (no USB, no FFmpeg)."""

import struct
import sys
import time

import pytest
from pcdisplay_fakes import FakeBridge

from opendj.media import pcdisplay as pd
from opendj.media import streamer as st
from opendj.platform.link import varint

# argv: count, gap_s, linger_s; a key frame every 10 units
CHILD = r"""
import sys, time
n, gap, linger = int(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3])
out = sys.stdout.buffer
for i in range(n):
    nal = b"\x00\x00\x00\x01\x65" if i % 10 == 0 else b"\x00\x00\x00\x01\x41"
    out.write(b"\x00\x00\x00\x01\x09\xf0" + nal + b"\x55" * 200)
    out.flush()
    time.sleep(gap)
time.sleep(linger)
"""


@pytest.fixture
def rig(monkeypatch):
    """Streamer pieces faked: the encoder is CHILD, the goggles are a FakeBridge."""
    state = {"argv": (400, 0.01, 10), "launches": 0, "bridge": FakeBridge()}

    def _cmd(*_a, **_k):
        state["launches"] += 1
        return [sys.executable, "-c", CHILD, *map(str, state["argv"])]

    def _connect(client, codec, callbacks, headtracking, serial):
        state["client"], state["headtracking"] = client, headtracking
        session = pd.PcDisplaySession(state["bridge"], codec, callbacks)
        session.open(headtracking=headtracking)
        return session, state["bridge"]

    monkeypatch.setattr(st.enc, "encoder_command", _cmd)
    monkeypatch.setattr(st.pcd, "connect", _connect)
    return state


def _streamer(**kw):
    kw.setdefault("opentrack_port", 0)
    return st.Streamer("unused", fps=30, capture="test", encoder="libx264", source="test",
                       transport="usb", **kw)


def _wait(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def test_handshake_then_video_from_a_key_frame_then_quit(rig):
    s = _streamer()
    s.start()
    bridge = rig["bridge"]
    try:
        assert _wait(lambda: len(bridge.videos()) >= 15)
        kinds = [k for k, _ in bridge.got]
        assert kinds.index("configure") < kinds.index("video"), "Configure before the first unit"
        assert "control" not in kinds[: kinds.index("video")], "no head tracking without opentrack"
        assert bridge.videos()[0] is True, "the first unit is a key frame"
        assert not bridge.errors
        assert s.receiver_info["version"] == 4
        assert s.stats.frames_sent == len(bridge.videos())
    finally:
        s.stop()
    assert bridge.got[-1] == ("control", (pd.OP_QUIT, False))
    assert not s.running()


def test_head_tracking_starts_with_opentrack_and_pose_keeps_the_bridge_sign(rig):
    s = _streamer(opentrack_port=4242)
    s.pose.forwarder.close()  # no datagrams from a test
    s.start()
    bridge = rig["bridge"]
    try:
        assert ("control", (pd.OP_HEADTRACK, True)) in bridge.got
        f32 = lambda n, v: varint((n << 3) | 5) + struct.pack("<f", v)  # noqa: E731
        bridge.push(pd.envelope(pd.F_POSE, f32(1, 12.5) + f32(2, -3.0) + f32(3, 1.0)
                                + pd.f_varint(4, 77) + pd.f_varint(5, 1)))
        assert _wait(lambda: s.pose.latest is not None)
        assert s.pose.latest["yaw"] == 12.5 and s.pose.latest["pitch"] == -3.0
    finally:
        s.stop()


def test_a_resync_on_the_goggles_restarts_the_encoder_for_a_key_frame(rig):
    s = _streamer()
    s.start()
    bridge = rig["bridge"]
    try:
        assert _wait(lambda: len(bridge.videos()) >= 5)
        bridge.push(pd.envelope(pd.F_LOG, pd.f_bytes(1, b"decode queue overflow, waiting for a keyframe")))
        assert _wait(lambda: rig["launches"] >= 2), "a second encoder was started"
        sent = len(bridge.videos())
        assert _wait(lambda: len(bridge.videos()) > sent + 5)
        assert s.running()
        assert not bridge.errors
    finally:
        s.stop()


def test_a_failed_usb_write_ends_the_stream_without_hanging(rig):
    rig["bridge"] = FakeBridge(fail_after_videos=3)
    stopped = []
    s = _streamer(on_stop=lambda: stopped.append(1))
    s.start()
    assert _wait(lambda: not s.running()), "the stream ended"
    assert _wait(lambda: stopped == [1])
    s.stop()  # again: a no-op


def test_unknown_transport_is_refused():
    with pytest.raises(ValueError):
        st.Streamer("unused", transport="carrier-pigeon")
