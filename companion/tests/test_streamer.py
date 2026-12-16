"""Annex-B access-unit splitter + the full EP path into a FakeReceiver."""
import time

from opendj.core.errors import ToolNotFound
from opendj.media import encoder as enc
from opendj.media import streamer as st


# -- pure splitter ---------------------------------------------------------- #
def _au(nal_bytes):
    # AUD (type 9) + a start code + one more NAL
    return b"\x00\x00\x00\x01\x09\x30" + b"\x00\x00\x00\x01" + nal_bytes

def test_splitter_cuts_at_aud_and_flags_keyframes():
    sp = st.AnnexBSplitter()
    stream = (b"\x00\x00\x00\x01\x09\x30\x00\x00\x00\x01\x67ABC\x00\x00\x00\x01\x65IDR"
              b"\x00\x00\x00\x01\x09\x30\x00\x00\x00\x01\x61SLICE"
              b"\x00\x00\x00\x01\x09\x30\x00\x00\x00\x01\x61SLICE2")
    aus = sp.feed(stream) + sp.flush()
    keys = [key for _au, key in aus]
    assert len(aus) == 3
    assert keys == [True, False, False]                     # SPS+IDR first, then plain slices


def test_splitter_is_chunk_boundary_agnostic():
    full = (_au(b"\x67sps") + _au(b"\x65idr") + _au(b"\x61slice"))
    whole = st.AnnexBSplitter()
    expect = whole.feed(full) + whole.flush()
    piece = st.AnnexBSplitter()
    got = []
    for i in range(0, len(full), 5):                        # arbitrary 5-byte chunks
        got += piece.feed(full[i:i + 5])
    got += piece.flush()
    assert got == expect


def test_is_key_detects_idr_and_sps_only():
    assert st.AnnexBSplitter._is_key(_au(b"\x65idr")) is True     # IDR (type 5)
    assert st.AnnexBSplitter._is_key(_au(b"\x67sps")) is True     # SPS (type 7)
    assert st.AnnexBSplitter._is_key(_au(b"\x61slice")) is False  # non-IDR slice


# -- full path into the fake receiver --------------------------------------- #
def test_synthetic_push_reaches_fake_receiver():
    rx = st.FakeReceiver()
    rx.start()
    try:
        sent = st._synthetic_push(rx.port, bus=None)
        deadline = time.time() + 3.0
        while rx.videos < sent["frames_sent"] and time.time() < deadline:
            time.sleep(0.05)
    finally:
        rx.stop()
    assert rx.videos == 60
    assert rx.keyframes == 2                                 # i % 30 == 0 -> i=0, i=30
    assert rx.stream_header == dict(width=enc.WIDTH, height=enc.HEIGHT, codec=0, fps=60)


def test_selftest_synthetic_branch(monkeypatch):
    # Force the no-FFmpeg path so the protocol/head-track path runs deterministically.
    def _no_ffmpeg(*_a, **_k):
        raise ToolNotFound("ffmpeg")
    monkeypatch.setattr(enc, "find_ffmpeg", _no_ffmpeg)
    out = st.selftest(bus=None, seconds=0.5)
    # selftest() is a best-effort diagnostic (fixed drain window), so the exact
    # received count can race the receiver thread; TCP is in-order, so a received
    # prefix of >=31 always contains both early keyframes (i=0 and i=30).
    assert out["ffmpeg"] is False
    assert out["received_videos"] >= 55
    assert out["received_keyframes"] == 2
    assert out["stream_header"]["width"] == enc.WIDTH


def test_splitter_memory_is_bounded_without_auds():
    # An encoder that ignores -aud must not make the buffer grow without bound.
    sp = st.AnnexBSplitter()
    for _ in range(200):
        assert sp.feed(b"\x00\x00\x00\x01\x41" + b"\x55" * 4096) == []
    assert len(sp.buf) <= 4


def test_splitter_keeps_a_start_code_split_before_the_first_aud():
    sp = st.AnnexBSplitter()
    assert sp.feed(b"junk" * 100 + b"\x00\x00\x00\x01") == []   # header byte not here yet
    aus = sp.feed(b"\x09\xf0\x00\x00\x00\x01\x65IDR\x00\x00\x00\x01\x09\xf0") + sp.flush()
    assert aus[0] == (b"\x00\x00\x00\x01\x09\xf0\x00\x00\x00\x01\x65IDR", True)
