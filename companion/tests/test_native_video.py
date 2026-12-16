"""Native video, PC side: H.264/HEVC parsing, MP4 boxes, the feed client and its CLI."""
import shutil
import socket
import struct
import subprocess
import time

import pytest

from opendj.__main__ import main
from opendj.core.errors import StreamError
from opendj.media import h26x, mp4, native

HAVE_FFMPEG = shutil.which("ffmpeg") is not None


def _encoder(name):
    if not HAVE_FFMPEG:
        return False
    out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True)
    return name in out.stdout


# -- a bit writer, to build parameter sets the way an encoder does --------------- #
class BitWriter:
    def __init__(self):
        self.bits = []

    def u(self, n, v):
        self.bits += [(v >> (n - 1 - i)) & 1 for i in range(n)]
        return self

    def ue(self, v):
        v += 1
        n = v.bit_length()
        return self.u(n - 1, 0).u(n, v)

    def se(self, v):
        return self.ue(2 * v - 1 if v > 0 else -2 * v)

    def rbsp(self) -> bytes:
        bits = self.bits + [1]                                   # rbsp_stop_one_bit
        bits += [0] * (-len(bits) % 8)
        raw = bytes(int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8))
        return escape(raw)


def escape(raw: bytes) -> bytes:
    out, zeros = bytearray(), 0
    for b in raw:
        if zeros >= 2 and b <= 3:
            out.append(3)
            zeros = 0
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


def h264_sps(width=1920, height=1080, profile=100, fps=None, interlaced=False, scaling=False):
    w = BitWriter().u(8, profile).u(8, 0).u(8, 40).ue(0)
    if profile in (100, 110, 122, 244):
        w.ue(1).ue(0).ue(0).u(1, 0)
        w.u(1, 1 if scaling else 0)
        if scaling:
            w.u(1, 1)                                            # list 0 present
            w.se(-8)                                             # delta to 0: use the default
            w.u(7, 0)                                            # lists 1..7 absent
    w.ue(0).ue(0).ue(0).ue(1).u(1, 0)
    mbs_w, map_h = (width + 15) // 16, ((height + 15) // 16) if not interlaced else ((height + 31) // 32)
    w.ue(mbs_w - 1).ue(map_h - 1).u(1, 0 if interlaced else 1)
    if interlaced:
        w.u(1, 0)
    w.u(1, 1)
    full_h = map_h * 16 * (2 if interlaced else 1)
    crop_r, crop_b = (mbs_w * 16 - width) // 2, (full_h - height) // (2 * (2 if interlaced else 1))
    if crop_r or crop_b:
        w.u(1, 1).ue(0).ue(crop_r).ue(0).ue(crop_b)
    else:
        w.u(1, 0)
    if fps:
        w.u(1, 1)                                                # vui
        w.u(1, 0).u(1, 0).u(1, 0).u(1, 0)
        w.u(1, 1).u(32, 1).u(32, int(fps * 2)).u(1, 1)           # timing
        w.u(1, 0).u(1, 0).u(1, 0).u(1, 0)                        # hrd, pic_struct, restriction
    else:
        w.u(1, 0)
    return bytes([0x67]) + w.rbsp()


def h264_slice(idr: bool, first_mb: int = 0) -> bytes:
    w = BitWriter().ue(first_mb).ue(7 if idr else 5).ue(0).u(8, 0xA5)
    return bytes([0x65 if idr else 0x41]) + w.rbsp() + b"\x88" * 40


def annexb(*nals, four=True) -> bytes:
    return b"".join((b"\x00\x00\x00\x01" if four else b"\x00\x00\x01") + n for n in nals)


def h264_stream(gop=5, pictures=12, slices=1, fps=30) -> bytes:
    out = []
    for i in range(pictures):
        key = i % gop == 0
        if key:
            out += [h264_sps(fps=fps), bytes([0x68, 0xCE, 0x3C, 0x80])]
        out += [h264_slice(key, first_mb=0)]
        out += [h264_slice(key, first_mb=40 * s) for s in range(1, slices)]
    return annexb(*out)


# -- bits ------------------------------------------------------------------------ #
def test_exp_golomb_round_trip():
    values = [0, 1, 2, 3, 7, 8, 255, 65534, 1 << 20]
    w = BitWriter()
    for v in values:
        w.ue(v)
    for v in (-3, 0, 5, -100):
        w.se(v)
    r = h26x.BitReader(bytes(int("".join(map(str, (w.bits + [0] * 8)[i:i + 8])), 2)
                             for i in range(0, len(w.bits) // 8 * 8 + 8, 8)))
    assert [r.ue() for _ in values] == values
    assert [r.se() for _ in range(4)] == [-3, 0, 5, -100]
    with pytest.raises(h26x.BitstreamError):
        h26x.BitReader(b"\x00\x00\x00\x00\x00").ue()


def test_unescape_and_nal_iteration():
    assert h26x.unescape(b"\x00\x00\x03\x01\x00\x00\x03\x00") == b"\x00\x00\x01\x00\x00\x00"
    data = b"\x00\x00\x00\x01\x67\xAA\x00\x00\x01\x68\xBB\x00\x00\x00\x00\x01\x65\xCC"
    nals = list(h26x.iter_nals(data))
    assert [n for _, n in nals] == [b"\x67\xAA", b"\x68\xBB", b"\x65\xCC"]
    assert [o for o, _ in nals] == [0, 6, 12]


@pytest.mark.parametrize("w,h,profile,fps,interlaced,scaling", [
    (1920, 1080, 100, 60.0, False, False),
    (1280, 720, 66, 30.0, False, False),
    (1920, 1080, 100, None, True, False),
    (1408, 1056, 100, 120.0, False, True),
])
def test_h264_sps(w, h, profile, fps, interlaced, scaling):
    f = h26x.parse_h264_sps(h264_sps(w, h, profile, fps, interlaced, scaling))
    assert (f.width, f.height, f.fps, f.interlaced) == (w, h, fps, interlaced)
    assert f.level == "4.0" and f.profile == {100: "High", 66: "Baseline"}[profile]


def test_codec_detection():
    assert h26x.detect_codec(h264_stream()) == "h264"
    assert h26x.detect_codec(annexb(b"\x40\x01\x0c\x01", b"\x42\x01\x01")) == "hevc"
    assert h26x.detect_codec(b"\x00" * 100 + b"just bytes") is None


# -- access units ---------------------------------------------------------------- #
@pytest.mark.parametrize("chunk", [1, 7, 4096])
def test_pictures_are_found_without_delimiters_in_any_chunking(chunk):
    data = h264_stream(gop=5, pictures=12, slices=3)
    sp = h26x.AccessUnitSplitter("h264")
    aus = []
    for i in range(0, len(data), chunk):
        aus += sp.feed(data[i:i + chunk])
    aus += sp.flush()
    assert len(aus) == 12
    assert [au.key for au in aus] == [i % 5 == 0 for i in range(12)]
    assert aus[0].types == (7, 8, 5, 5, 5) and aus[1].types == (1, 1, 1)
    assert b"".join(au.data for au in aus).count(b"\x00\x00\x00\x01") == data.count(b"\x00\x00\x00\x01")


def test_hevc_pictures_split_on_the_first_slice_flag():
    vps, sps, pps = b"\x40\x01\x0c", b"\x42\x01\x01", b"\x44\x01\xc1"
    idr = lambda first: bytes([19 << 1, 1, 0x80 if first else 0x00, 0x11])     # noqa: E731
    trail = lambda first: bytes([1 << 1, 1, 0x80 if first else 0x00, 0x22])    # noqa: E731
    suffix_sei = bytes([40 << 1, 1, 0x05])
    data = annexb(vps, sps, pps, idr(True), idr(False), suffix_sei, trail(True), trail(True), trail(False))
    sp = h26x.AccessUnitSplitter("hevc")
    aus = sp.feed(data) + sp.flush()
    assert [au.types for au in aus] == [(32, 33, 34, 19, 19, 40), (1,), (1, 1)]
    assert [au.key for au in aus] == [True, False, False]


def test_analyze_a_synthetic_stream():
    r = h26x.analyze(h264_stream(gop=4, pictures=12, fps=30))
    assert r.codec == "h264" and (r.format.width, r.format.height, r.format.fps) == (1920, 1080, 30.0)
    assert (r.pictures, r.keyframes, r.gop, r.first_key) == (12, 3, 4.0, 0)
    assert r.mbit is not None and r.nal_counts["IDR"] == 3
    no_rate = h26x.analyze(h264_stream(fps=None))
    assert no_rate.mbit is None and any("--fps" in n for n in no_rate.notes)
    assert h26x.analyze(h264_stream(fps=None), fps=25).mbit is not None
    late = annexb(h264_slice(False), h264_sps(fps=30), h264_slice(True))
    assert any("before the first key frame" in n for n in h26x.analyze(late).notes)


@pytest.mark.skipif(not _encoder("libx264"), reason="needs FFmpeg with libx264")
@pytest.mark.parametrize("codec,enc", [("h264", "libx264"), ("hevc", "libx265")])
def test_real_encoder_output(tmp_path, codec, enc):
    if not _encoder(enc):
        pytest.skip(f"needs {enc}")
    out = tmp_path / f"s.{codec}"
    extra = ["-x265-params", "keyint=10:log-level=error"] if codec == "hevc" else ["-g", "10"]
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=50",
                    "-t", "1", "-c:v", enc, "-preset", "ultrafast", *extra, str(out)], check=True)
    r = h26x.analyze(out.read_bytes())
    assert r.codec == codec and (r.format.width, r.format.height) == (1280, 720)
    assert r.format.fps == 50 and r.pictures == 50 and r.first_key == 0
    assert r.gop == pytest.approx(10, abs=1)


# -- MP4 / MOV ----------------------------------------------------------------- #
def box(kind: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def full(kind, payload, version=0, flags=0):
    return box(kind, bytes([version]) + flags.to_bytes(3, "big") + payload)


def video_trak(track_id=1, w=1920, h=1080, timescale=600, duration=1200, sizes=(1000,) * 120,
               fragmented=False):
    tkhd = full(b"tkhd", b"\0" * 8 + struct.pack(">I", track_id) + b"\0" * 60
                + struct.pack(">II", w << 16, h << 16))
    mdhd = full(b"mdhd", struct.pack(">IIII", 0, 0, timescale, 0 if fragmented else duration) + b"\0" * 4)
    hdlr = full(b"hdlr", b"\0" * 4 + b"vide" + b"\0" * 13)
    entry = box(b"avc1", b"\0" * 6 + b"\0\x01" + b"\0" * 16 + struct.pack(">HH", w, h) + b"\0" * 50)
    stsd = full(b"stsd", struct.pack(">I", 1) + entry)
    stsz = full(b"stsz", struct.pack(">II", 0, 0) if fragmented
                else struct.pack(">II", 0, len(sizes)) + b"".join(struct.pack(">I", s) for s in sizes))
    stbl = box(b"stbl", stsd + stsz)
    dinf = box(b"dinf", full(b"hdlr", b"dhlr" + b"url " + b"\0" * 12))       # QuickTime data handler
    return box(b"trak", tkhd + box(b"mdia", mdhd + hdlr + box(b"minf", dinf + stbl)))


def mvhd(timescale=600, duration=1200):
    return full(b"mvhd", struct.pack(">IIII", 0, 0, timescale, duration) + b"\0" * 80)


def test_mp4_with_the_index_at_the_end(tmp_path):
    data = box(b"ftyp", b"qt  \0\0\0\0qt  ") + box(b"mdat", b"\0" * 120000) + \
        box(b"moov", mvhd() + video_trak())
    p = tmp_path / "dvr.mov"
    p.write_bytes(data)
    rep = mp4.analyze_path(p)
    v = rep.video
    assert rep.brand == "qt" and rep.moov_at == "end" and not rep.fragmented and not rep.truncated
    assert (v.handler, v.codec, v.width, v.height, v.samples) == ("vide", "avc1", 1920, 1080, 120)
    assert v.fps == 60 and v.mbit == 0.48 and rep.duration == 2.0
    assert any("index at the end" in n for n in rep.notes)
    p.write_bytes(data[:len(data) // 2])
    cut = mp4.analyze_path(p)
    assert cut.truncated and cut.moov_at == "missing" and cut.video is None


def test_fragmented_mp4_counts_samples_in_the_fragments(tmp_path):
    trex = full(b"trex", struct.pack(">IIIII", 1, 1, 20, 0, 0))
    moov = box(b"moov", mvhd(duration=0) + video_trak(timescale=600, fragmented=True)
               + box(b"mvex", trex))
    frag = b""
    for _ in range(3):                                        # 3 fragments of 30 samples
        tfhd = full(b"tfhd", struct.pack(">I", 1), flags=0x020000)
        trun = full(b"trun", struct.pack(">I", 30) + b"".join(struct.pack(">I", 2000) for _ in range(30)),
                    flags=0x200)
        frag += box(b"moof", full(b"mfhd", struct.pack(">I", 1)) + box(b"traf", tfhd + trun))
        frag += box(b"mdat", b"\0" * 60000)
    p = tmp_path / "rec.mp4"
    p.write_bytes(box(b"ftyp", b"iso5\0\0\0\0iso5iso6") + moov + frag)
    rep = mp4.analyze_path(p)
    v = rep.video
    assert rep.fragmented and rep.fragments == 3 and rep.moov_at == "start"
    assert (v.samples, v.sample_bytes, v.duration, v.fps) == (90, 180000, 3.0, 30.0)
    assert any("readable while it grows" in n for n in rep.notes)


def test_not_an_mp4(tmp_path):
    assert not mp4.looks_like_mp4(b"\x00\x00\x00\x01\x67")
    assert mp4.looks_like_mp4(box(b"ftyp", b"isom"))


# -- the feed client ---------------------------------------------------------------- #
def test_copy_command_never_reencodes():
    cmd = native.ffmpeg_copy_command("ffmpeg", "hevc", 60, "rec.mp4", "udp://127.0.0.1:5600")
    j = " ".join(cmd)
    assert "-framerate 60" in j and "-f hevc -i pipe:0" in j
    assert cmd.count("copy") == 2 and "libx264" not in j and "-b:v" not in j
    assert "frag_keyframe" in j and j.endswith("-f mpegts udp://127.0.0.1:5600?pkt_size=1316")
    assert "-use_wallclock_as_timestamps" in native.ffmpeg_copy_command("ffmpeg", "h264", None, "a.mkv")
    with pytest.raises(ValueError):
        native.ffmpeg_copy_command("ffmpeg", "h264", 30)


def test_sinks_need_ffmpeg_only_for_containers(tmp_path):
    raw = native.sinks_for(str(tmp_path / "a.h264"), None, None)
    assert [type(s) for s in raw] == [native.RawFileSink]
    with pytest.raises(StreamError, match="FFmpeg"):
        native.sinks_for(str(tmp_path / "a.mkv"), None, None)
    both = native.sinks_for(str(tmp_path / "a.hevc"), "udp://127.0.0.1:5600", "ffmpeg")
    assert [type(s) for s in both] == [native.RawFileSink, native.FfmpegSink]


def test_receive_from_a_fake_tap_records_from_the_first_key_frame(tmp_path):
    src = tmp_path / "src.h264"
    # starts mid-GOP: two pictures a decoder could not use
    src.write_bytes(annexb(h264_slice(False), h264_slice(False)) + h264_stream(gop=5, pictures=20, fps=30))
    out = tmp_path / "rx.h264"
    with native.FakeTap(native.file_source(src, fps=200, loop=False)) as tap:
        c = native.NativeFeedClient(port=tap.port, sinks=[native.RawFileSink(out)])
        c.start()
        assert c.wait(10)
    assert c.error is None
    d = c.stats.as_dict()
    assert (d["codec"], d["width"], d["height"], d["stream_fps"]) == ("h264", 1920, 1080, 30.0)
    assert d["pictures"] == 22 and d["keyframes"] == 4
    r = h26x.analyze(out.read_bytes())
    assert r.first_key == 0 and r.pictures == 20


def test_nothing_listening_is_a_clear_error():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    with pytest.raises(StreamError) as e:
        native.NativeFeedClient(port=port, connect_timeout=1).start()
    assert "No goggles-side tap" in e.value.hint and "selftest" in e.value.hint


def test_a_port_that_sends_no_video_is_reported(monkeypatch):
    monkeypatch.setattr(native.NativeFeedClient, "DETECT_LIMIT", 10_000)

    def junk():
        for _ in range(50):
            yield b"HTTP/1.1 200 OK\r\n" * 100
    with native.FakeTap(junk) as tap:
        c = native.NativeFeedClient(port=tap.port)
        c.start()
        assert c.wait(10)
    assert "No H.264 or HEVC" in c.error


def test_feed_stats_rates():
    st = native.FeedStats()
    for i in range(31):
        st.add(h26x.AccessUnit(b"\0" * 12500, i % 30 == 0, (5,)), now=100 + i / 30)
    assert st.fps == pytest.approx(30, rel=0.01) and st.mbit == pytest.approx(3.0, rel=0.01)
    assert st.keyframes == 2 and st.key_gap_s == 1.0


# -- the CLI ----------------------------------------------------------------------- #
def test_cli_analyze(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path))
    f = tmp_path / "feed.h264"
    f.write_bytes(h264_stream(gop=6, pictures=12, fps=30))
    assert main(["native", "analyze", str(f)]) == 0
    out = capsys.readouterr().out
    assert "H264 High, level 4.0" in out and "1920x1080" in out and "one every 6 pictures" in out
    m = tmp_path / "a.mov"
    m.write_bytes(box(b"ftyp", b"qt  \0\0\0\0") + box(b"moov", mvhd() + video_trak()) + box(b"mdat"))
    assert main(["native", "analyze", str(m)]) == 0
    assert "moov at start" in capsys.readouterr().out
    junk = tmp_path / "x.bin"
    junk.write_bytes(b"hello")
    assert main(["native", "analyze", str(junk)]) == 1


def test_cli_pip_set_and_preview(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path))
    assert main(["pip", "set", "--corner", "top-right", "--size", "20"]) == 0
    assert main(["pip", "set", "--source", "realview"]) == 1
    out = tmp_path / "pip.png"
    assert main(["pip", "preview", "-o", str(out), "--screen", "1440x1080"]) == 0
    assert out.read_bytes().startswith(b"\x89PNG")
    assert "x=1364 y=28, 288x164" in capsys.readouterr().out   # 240 + 1440 - 28 - 288


@pytest.mark.skipif(not _encoder("libx264"), reason="needs FFmpeg with libx264")
def test_cli_selftest(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path))
    t0 = time.monotonic()
    assert main(["native", "selftest", "--seconds", "2.5", "--keep", str(tmp_path / "st")]) == 0
    out = capsys.readouterr().out
    assert "FAIL" not in out and "selftest passed" in out
    assert (tmp_path / "st" / "feed.mp4").exists() and time.monotonic() - t0 < 30
