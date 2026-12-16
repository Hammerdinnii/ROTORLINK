"""The goggles-tuned FFmpeg command builder (the latency-critical part)."""
import pytest

from opendj.core.errors import ToolNotFound
from opendj.media import encoder as enc


def _val_after(args, flag):
    return args[args.index(flag) + 1]


def test_every_encoder_sets_the_goggles_critical_flags():
    # 1 ref frame, no B-frames, and AUD-per-picture on every encoder path.
    for e in enc.ALL_ENCODERS:
        a = enc.encoder_args(e, fps=100, mbit=40, keyframe_s=3)
        joined = " ".join(a)
        assert "-bf 0" in joined or "bframes=0" in joined, f"{e} must disable B-frames"
        assert "-aud 1" in joined or "aud=1" in joined or "aud=insert" in joined, f"{e} needs AUD"
        assert ("-refs 1" in joined or "-max_ref_frames 1" in joined or "ref=1" in joined), \
            f"{e} must use a single reference frame"


def test_nvenc_low_latency_and_idr_period():
    a = enc.encoder_args("h264_nvenc", fps=100, mbit=40, keyframe_s=3)
    assert _val_after(a, "-rc") == "cbr"
    assert _val_after(a, "-refs") == "1"
    assert _val_after(a, "-bf") == "0"
    assert _val_after(a, "-forced-idr") == "1"
    assert _val_after(a, "-g") == "300"                     # fps * keyframe_s


def test_libx264_params_bundle():
    a = enc.encoder_args("libx264", fps=60, mbit=25, keyframe_s=2)
    x264 = _val_after(a, "-x264-params")
    for token in ("aud=1", "ref=1", "bframes=0", "keyint=120", "nal-hrd=cbr"):
        assert token in x264


def test_unknown_encoder_raises():
    with pytest.raises(ValueError):
        enc.encoder_args("h264_magic", fps=60, mbit=20, keyframe_s=3)


def test_encoder_command_output_muxers():
    pipe = enc.encoder_command("ffmpeg", "test", 100, 40, 0, 3,
                               encoder="h264_nvenc", capture="test")
    assert pipe[-3:] == ["-f", "h264", "pipe:1"]
    null = enc.encoder_command("ffmpeg", "test", 100, 40, 0, 3,
                               encoder="h264_nvenc", capture="test", out="null")
    assert null[-3:] == ["-f", "null", "-"]


def test_encoder_command_fits_to_1080p():
    cmd = " ".join(enc.encoder_command("ffmpeg", "desktop", 100, 40, 0, 3,
                                       encoder="libx264", capture="x11grab"))
    assert "1920:1080" in cmd                               # panel is a fixed 1080p


def test_region_must_be_well_formed():
    with pytest.raises(ValueError):
        enc.encoder_command("ffmpeg", "desktop", 100, 40, 0, 3,
                            encoder="libx264", capture="x11grab", region="bogus")


def test_find_ffmpeg_explicit_and_missing(tmp_path, monkeypatch):
    exe = tmp_path / "ffmpeg"
    exe.write_text("#!/bin/sh\n")
    assert enc.find_ffmpeg(str(exe)) == str(exe)

    monkeypatch.delenv("OPENDJ_FFMPEG", raising=False)
    monkeypatch.setattr(enc.shutil, "which", lambda _: None)
    monkeypatch.setattr(enc, "_FFMPEG_COMMON", [])
    with pytest.raises(ToolNotFound):
        enc.find_ffmpeg()


def test_platform_encoders_include_software_fallback():
    assert "libx264" in enc.platform_encoders()             # always a CPU fallback


def test_vbv_stays_under_the_bridge_unit_limit():
    # 100 Mbit at 25 fps would allow ~1 MB frames; the PC Display bridge drops units over 1 MiB
    a = enc.encoder_args("libx264", 25, 100.0, 1)
    assert int(_val_after(a, "-bufsize")) <= 4_000_000
    a = enc.encoder_args("libx264", 100, 40.0, 1)
    assert int(_val_after(a, "-bufsize")) == 800_000, "the usual settings are unchanged"
