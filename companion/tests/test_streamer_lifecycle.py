"""Streamer lifecycle against a stand-in encoder process (no FFmpeg needed).

The "encoder" is a tiny Python child that writes Annex-B access units to
stdout, so latency, stalls and teardown can be driven exactly.
"""
import socket
import sys
import threading
import time

import pytest

from opendj.core.events import EventBus, StatusEvent
from opendj.media import ep_protocol as ep
from opendj.media import streamer as st

# argv: count, payload_bytes, gap_s, linger_s
CHILD = r"""
import sys, time
n, size, gap, linger = int(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4])
out = sys.stdout.buffer
for i in range(n):
    nal = b"\x00\x00\x00\x01\x65" if i == 0 else b"\x00\x00\x00\x01\x41"
    out.write(b"\x00\x00\x00\x01\x09\xf0" + nal + b"\x55" * size)
    out.flush()
    time.sleep(gap)
time.sleep(linger)
"""


@pytest.fixture
def fake_encoder(monkeypatch):
    """Make Streamer launch CHILD with the given args instead of FFmpeg."""
    args = {}

    def _cmd(*_a, **_k):
        return [sys.executable, "-c", CHILD, *map(str, args["argv"])]

    monkeypatch.setattr(st.enc, "encoder_command", _cmd)
    return args


def _streamer(port, bus=None):
    return st.Streamer("unused", port=port, fps=30, capture="test", encoder="libx264",
                       source="test", opentrack_port=0, bus=bus)


def _wait(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def test_small_frames_are_forwarded_without_waiting_for_64k(fake_encoder):
    # 20 tiny access units, 50 ms apart; the child then lingers (no EOF).
    # A buffered read(65536) would hold all of them back until the encoder exits.
    fake_encoder["argv"] = (20, 100, 0.05, 10)
    rx = st.FakeReceiver(emit_pose=False)
    rx.start()
    s = _streamer(rx.port)
    try:
        s.start()
        assert _wait(lambda: rx.videos >= 5, timeout=2.0), f"only {rx.videos} frames arrived"
        assert s._proc.poll() is None                      # long before the encoder exits
    finally:
        s.stop()
        rx.stop()


def test_stream_ending_on_its_own_releases_the_encoder(fake_encoder):
    fake_encoder["argv"] = (1000, 40_000, 0.01, 0)
    bus = EventBus()
    stopped = []
    bus.subscribe(lambda e: stopped.append(e)
                  if isinstance(e, StatusEvent) and e.state == "stopped" else None)
    rx = st.FakeReceiver(emit_pose=False)
    rx.start()
    s = _streamer(rx.port, bus)
    s.start()
    assert _wait(lambda: rx.videos > 3)
    rx.stop()                                              # the goggles go away

    assert _wait(lambda: not s.running())
    assert _wait(lambda: s._proc.poll() is not None), "encoder process was left running"
    assert len(stopped) == 1 and "closed the connection" in stopped[0].detail
    s.stop()                                               # later stop() is a harmless no-op
    assert len(stopped) == 1


def test_stop_is_idempotent_and_reaps_the_encoder(fake_encoder):
    fake_encoder["argv"] = (1000, 40_000, 0.01, 0)
    rx = st.FakeReceiver(emit_pose=False)
    rx.start()
    s = _streamer(rx.port)
    try:
        s.start()
        assert _wait(lambda: rx.videos > 0)
        threads = [threading.Thread(target=s.stop) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        assert s._proc.poll() is not None
        assert s._sock is None and not s.running()
    finally:
        rx.stop()


def test_a_short_receiver_stall_does_not_end_the_stream(fake_encoder):
    """The goggles pause reading for 1.5 s while ~24 MB queue up. The old 0.5 s
    socket timeout applied to sends too and killed the stream on such a pause."""
    n = 24
    fake_encoder["argv"] = (n, 1 << 20, 0, 0)
    srv = socket.create_server(("127.0.0.1", 0))
    got = {"videos": 0}

    def slow_receiver():
        conn, _ = srv.accept()
        time.sleep(1.5)
        reader = ep.Reader()
        with conn:
            while True:
                data = conn.recv(1 << 20)
                if not data:
                    break
                got["videos"] += sum(1 for m in reader.feed(data) if m[0] == ep.EP_VIDEO)

    t = threading.Thread(target=slow_receiver, daemon=True)
    t.start()
    s = _streamer(srv.getsockname()[1])
    try:
        s.start()
        assert _wait(lambda: not s.running(), timeout=15)
        t.join(5)
        assert got["videos"] == n
        assert s._end_reason == "the encoder (FFmpeg) exited"   # not a send failure
    finally:
        s.stop()
        srv.close()


def test_corrupt_framing_from_receiver_ends_stream_cleanly(fake_encoder):
    fake_encoder["argv"] = (1000, 40_000, 0.01, 0)
    srv = socket.create_server(("127.0.0.1", 0))

    def bad_receiver():
        conn, _ = srv.accept()
        with conn:
            conn.sendall(ep.header(ep.EP_LOG, ep.EP_MAX_PAYLOAD + 1))   # impossible length
            time.sleep(10)                                 # keeps the link up meanwhile

    threading.Thread(target=bad_receiver, daemon=True).start()
    s = _streamer(srv.getsockname()[1])
    try:
        s.start()
        assert _wait(lambda: not s.running(), timeout=2.0)   # promptly, not when the link drops
        assert "protocol error" in s._end_reason
        assert _wait(lambda: s._proc.poll() is not None)
    finally:
        s.stop()
        srv.close()


def test_failed_encoder_launch_raises_and_cleans_up(monkeypatch):
    monkeypatch.setattr(st.enc, "encoder_command", lambda *a, **k: ["/nonexistent/ffmpeg-binary"])
    rx = st.FakeReceiver(emit_pose=False)
    rx.start()
    s = _streamer(rx.port)
    try:
        with pytest.raises(st.StreamError):
            s.start()
        assert s._sock is None and not s.running()
    finally:
        rx.stop()
