"""Live bitrate / key-frame changes: the encoder handover in Streamer.reconfigure.

A stand-in encoder (a tiny Python child) tags every access unit with its
bitrate, so the receiver can tell which encoder each frame came from. The rules
under test:

- the new encoder goes live at its first key frame, on the same connection;
- after that, no access unit from the old encoder ever reaches the goggles;
- when two encoders cannot run at once, the change falls back to stop-then-start;
- when the new settings cannot start at all, the old ones are restored.
"""
import shutil
import socket
import sys
import threading
import time

import pytest

from opendj.core.errors import StreamError
from opendj.media import ep_protocol as ep
from opendj.media import streamer as st

# argv: mbit, lockdir, mode ("shared" | "exclusive")
#   mbit 66 -> exits at once (cannot start); mbit 77 -> never sends a key frame;
#   mbit 45 -> takes 0.5 s to start (like a hardware encoder opening)
CHILD = r"""
import os, signal, sys, time
mbit, lockdir, mode = float(sys.argv[1]), sys.argv[2], sys.argv[3]
lock = os.path.join(lockdir, "capture.lock")
if mode == "exclusive":                       # a capture that cannot be opened twice
    try:
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL))
    except FileExistsError:
        sys.exit(3)
    def bye(*_):
        try: os.unlink(lock)
        finally: os._exit(0)
    signal.signal(signal.SIGTERM, bye)
if mbit == 66:
    sys.exit(1)
if mbit == 45:
    time.sleep(0.5)
tag = int(mbit) & 0xFF
out = sys.stdout.buffer
i = 0
while True:
    key = i % 25 == 0 and mbit != 77
    nal = b"\x00\x00\x00\x01\x65" if key else b"\x00\x00\x00\x01\x41"
    out.write(b"\x00\x00\x00\x01\x09\xf0" + nal + bytes([tag]) * 300)
    out.flush()
    i += 1
    time.sleep(0.01)
"""


class TaggingReceiver(threading.Thread):
    """Records (tag, keyframe) for every EP_VIDEO, in arrival order."""

    def __init__(self):
        super().__init__(daemon=True)
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        self.seen = []
        self.halt = threading.Event()

    def run(self):
        self.srv.settimeout(5)
        try:
            conn, _ = self.srv.accept()
        except OSError:
            return
        conn.settimeout(0.2)
        reader = ep.Reader()
        with conn:
            while not self.halt.is_set():
                try:
                    data = conn.recv(1 << 16)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                for mtype, flags, payload in reader.feed(data):
                    if mtype == ep.EP_VIDEO:
                        au = payload[12:]
                        self.seen.append((au[-1], bool(flags & ep.EP_FLAG_KEY)))

    def stop(self):
        self.halt.set()
        self.srv.close()

    def tags(self):
        return [t for t, _ in list(self.seen)]


@pytest.fixture
def fake_encoder(monkeypatch, tmp_path):
    opts = {"mode": "shared", "commands": []}

    def _cmd(_ffmpeg, _source, _fps, mbit, _display, keyframe_s, **_k):
        opts["commands"].append((mbit, keyframe_s))
        return [sys.executable, "-c", CHILD, str(mbit), str(tmp_path), opts["mode"]]

    monkeypatch.setattr(st.enc, "encoder_command", _cmd)
    return opts


def _wait(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


@pytest.fixture
def stream(fake_encoder):
    rx = TaggingReceiver()
    rx.start()
    s = st.Streamer("unused", port=rx.port, fps=100, mbit=20, keyframe_s=3, capture="test",
                    encoder="libx264", source="test", opentrack_port=0)
    s.start()
    assert _wait(lambda: len(rx.seen) > 10)
    yield s, rx
    s.stop()
    rx.stop()


def _switch_ok(rx, old_tag, new_tag):
    tags = rx.tags()
    first_new = tags.index(new_tag)
    assert rx.seen[first_new][1], "the new encoder must start with a key frame"
    assert old_tag not in tags[first_new:], "an old frame arrived after the switch"
    assert set(tags[:first_new]) == {old_tag}


def test_seamless_change_switches_at_the_first_key_frame(stream, fake_encoder):
    s, rx = stream
    old_proc = s._proc
    assert s.reconfigure(mbit=40) == "seamless"
    assert _wait(lambda: rx.tags().count(40) > 20)
    _switch_ok(rx, 20, 40)
    assert old_proc.poll() is not None, "the old encoder was left running"
    assert s.mbit == 40 and s.stats.mbit == 40 and s.stats.handovers == 1
    assert s.running()
    assert fake_encoder["commands"] == [(20, 3), (40, 3)]


def test_frames_keep_flowing_during_a_seamless_change(stream):
    s, rx = stream
    before = len(rx.seen)
    assert s.reconfigure(mbit=45) == "seamless"
    # The new encoder took 0.5 s to start; the old one filled that time.
    tags = rx.tags()
    assert tags[before:].count(20) > 20
    _switch_ok(rx, 20, 45)


def test_key_frame_period_changes_live(stream, fake_encoder):
    s, rx = stream
    assert s.reconfigure(keyframe_s=6) == "seamless"
    assert s.keyframe_s == 6 and s.mbit == 20
    assert fake_encoder["commands"][-1] == (20, 6)


def test_unchanged_settings_start_nothing(stream, fake_encoder):
    s, _ = stream
    assert s.reconfigure(mbit=20, keyframe_s=3) == "unchanged"
    assert len(fake_encoder["commands"]) == 1


def test_bitrate_is_clamped_to_the_live_range(stream):
    s, _ = stream
    s.reconfigure(mbit=1000)
    assert s.mbit == st.MBIT_MAX


def test_exclusive_capture_falls_back_to_stop_then_start(fake_encoder):
    fake_encoder["mode"] = "exclusive"
    rx = TaggingReceiver()
    rx.start()
    s = st.Streamer("unused", port=rx.port, fps=100, mbit=20, capture="test",
                    encoder="libx264", source="test", opentrack_port=0)
    try:
        s.start()
        assert _wait(lambda: len(rx.seen) > 10)
        assert s.reconfigure(mbit=30) == "restarted"
        assert _wait(lambda: rx.tags().count(30) > 10)
        _switch_ok(rx, 20, 30)
        assert s.running() and s.mbit == 30
    finally:
        s.stop()
        rx.stop()


def test_settings_that_cannot_start_restore_the_old_ones(stream):
    s, rx = stream
    with pytest.raises(StreamError, match="old ones"):
        s.reconfigure(mbit=66)
    assert s.running() and s.mbit == 20 and s.stats.handovers == 0
    n = len(rx.seen)
    assert _wait(lambda: len(rx.seen) > n + 10), "the restored encoder is not sending"


def test_an_encoder_without_key_frames_never_goes_live(stream):
    s, rx = stream
    with pytest.raises(StreamError):
        s.reconfigure(mbit=77, timeout=0.6)
    assert 77 not in rx.tags()
    assert s.running() and s.mbit == 20


def test_stop_during_a_change_ends_cleanly(stream):
    s, _ = stream
    errors = []

    def change():
        try:
            s.reconfigure(mbit=77, timeout=3)
        except StreamError as exc:
            errors.append(str(exc))

    t = threading.Thread(target=change)
    t.start()
    time.sleep(0.3)
    s.stop()
    t.join(10)
    assert not t.is_alive()
    assert not s.running()
    assert errors and "stopped" in errors[0]
    assert s._run.proc.poll() is not None


def test_reconfigure_needs_a_running_stream(fake_encoder):
    s = st.Streamer("unused", port=1, capture="test", encoder="libx264", source="test",
                    opentrack_port=0)
    s.stop()
    with pytest.raises(StreamError):
        s.reconfigure(mbit=30)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs FFmpeg")
def test_real_x264_changes_bitrate_without_reconnecting():
    rx = st.FakeReceiver(emit_pose=False)
    rx.start()
    s = st.Streamer(shutil.which("ffmpeg"), port=rx.port, fps=30, mbit=8, keyframe_s=2,
                    source="test", capture="test", encoder="libx264", opentrack_port=0)
    try:
        s.start()
        assert _wait(lambda: rx.keyframes >= 1, timeout=10)
        keys = rx.keyframes
        assert s.reconfigure(mbit=5) == "seamless"
        n = rx.videos
        assert _wait(lambda: rx.videos > n + 15, timeout=10)
        assert rx.keyframes > keys                    # the new encoder began with an IDR
        assert s.running() and s.stats.mbit == 5
    finally:
        s.stop()
        rx.stop()
