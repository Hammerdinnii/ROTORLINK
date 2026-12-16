"""Build the FFmpeg command that the goggles' hardware decoder will accept.

The DJI Goggles 3 panel is a fixed **1920×1080** with no scaler, and its
hardware H.264 decoder is fussy. The settings below are the ones found to work
on real goggles (ported from Shramko Goggles Link; cross-checked against the
goggles' *own* SPS, which third-eye decoded as High@L5.2, 1 ref frame, CABAC):

- exactly 1080p, padded to preserve aspect ratio, ``nv12``;
- **1 reference frame, no B-frames** (``-refs 1 -bf 0``) — the receiver waits on
  a single ref and stutters otherwise;
- an **access-unit delimiter before every picture** (``-aud 1``) so the splitter
  can cut access units cleanly;
- **constant bitrate, low latency** (``-rc cbr``/``ultralowlatency``/zerolatency);
- **real IDRs on a fixed period** (``-forced-idr`` + a key-frame expression) —
  the receiver only starts decoding on an IDR;
- for ``libx264``, one slice per frame (threads=1) and High profile.

This module also discovers FFmpeg, lists the encoders worth trying per platform,
and probes them for real (6 frames to ``null``) so OPENDJ picks one that works.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from ..core.bundled import bundled_tool
from ..core.errors import ToolNotFound
from ..core.subproc import TEXT, no_window

WIDTH, HEIGHT = 1920, 1080

#: Largest VBV, in bits: half of the PC Display bridge's 1 MiB access-unit limit, so an
#: encoder's overshoot on a key frame still fits (a larger unit is dropped on the goggles).
VBV_MAX_BITS = 4_000_000

ALL_ENCODERS = ["h264_nvenc", "h264_amf", "h264_qsv", "h264_vaapi", "h264_videotoolbox", "libx264"]
ENCODER_NAMES = {"h264_nvenc": "NVIDIA NVENC", "h264_amf": "AMD AMF", "h264_qsv": "Intel QSV",
                 "h264_vaapi": "VAAPI", "h264_videotoolbox": "Apple VideoToolbox", "libx264": "software x264"}

_FFMPEG_COMMON = [
    r"C:\ffmpeg\bin\ffmpeg.exe",
    str(Path.home() / "ffmpeg" / "bin" / "ffmpeg.exe"),
    "/usr/local/bin/ffmpeg",
    "/usr/bin/ffmpeg",
    "/opt/homebrew/bin/ffmpeg",
]


def find_ffmpeg(explicit: Optional[str] = None) -> str:
    """Locate ffmpeg: explicit → ``ROTORLINK_FFMPEG``/``OPENDJ_FFMPEG`` → the
    packaged app's own copy → PATH → common spots."""
    for c in [explicit, os.environ.get("ROTORLINK_FFMPEG"), os.environ.get("OPENDJ_FFMPEG")]:
        if c and Path(c).is_file():
            return str(Path(c))
    bundled = bundled_tool("ffmpeg")             # the packaged app's own copy
    if bundled:
        return bundled
    w = shutil.which("ffmpeg")
    if w:
        return w
    for c in _FFMPEG_COMMON:
        if Path(c).is_file():
            return c
    raise ToolNotFound("ffmpeg")


def platform_encoders() -> List[str]:
    if sys.platform.startswith("win"):
        return ["h264_nvenc", "h264_amf", "h264_qsv", "libx264"]
    if sys.platform == "darwin":
        return ["h264_videotoolbox", "libx264"]
    return ["h264_nvenc", "h264_vaapi", "h264_qsv", "libx264"]


def default_captures(source: str = "desktop") -> List[str]:
    if source == "test":
        return ["test"]
    if source == "device":                       # a camera / capture card / UVC receiver
        from .devices import backend_for_platform
        return [backend_for_platform()]
    if sys.platform.startswith("win"):
        return ["ddagrab", "gdigrab"]
    if sys.platform == "darwin":
        return ["avfoundation"]
    return ["x11grab"]


# --------------------------------------------------------------------------- #
# Encoder argument sets (the goggles-critical part)
# --------------------------------------------------------------------------- #
def encoder_args(encoder: str, fps: int, mbit: float, keyframe_s: int, x264_threads: int = 1,
                 time_keys: bool = False) -> List[str]:
    """``time_keys``: force key frames by time, not frame count. A capture device
    delivers its own rate (often 25-60 fps), so a period counted at the
    stream's 100 fps would space the key frames too far apart."""
    bitrate = int(mbit * 1_000_000)
    vbv = min(max(bitrate * 2 // fps, 200_000), VBV_MAX_BITS)   # ~2 frames of VBV
    period = max(1, fps * keyframe_s)
    rate = ["-b:v", str(bitrate), "-maxrate", str(bitrate), "-bufsize", str(vbv)]
    keys = ("expr:gte(t,n_forced*%d)" % keyframe_s) if time_keys else ("expr:not(mod(n,%d))" % period)
    gop = ["-g", str(period), "-force_key_frames", keys]

    if encoder == "h264_nvenc":
        return (["-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ull", "-rc", "cbr",
                 "-zerolatency", "1", "-delay", "0", "-profile:v", "high", "-level:v", "5.1"]
                + rate + ["-bf", "0", "-refs", "1", "-forced-idr", "1", "-aud", "1"] + gop)
    if encoder == "h264_amf":
        return (["-c:v", "h264_amf", "-usage", "ultralowlatency", "-quality", "speed", "-rc", "cbr",
                 "-latency", "1", "-profile:v", "high", "-level", "5.1"]
                + rate + ["-bf", "0", "-refs", "1", "-forced_idr", "1", "-aud", "1",
                          "-header_spacing", str(period)] + gop)
    if encoder == "h264_qsv":
        return (["-c:v", "h264_qsv", "-preset", "veryfast", "-async_depth", "1", "-look_ahead", "0",
                 "-low_delay_brc", "1", "-profile:v", "high"]
                + rate + ["-bf", "0", "-refs", "1", "-forced_idr", "1", "-aud", "1",
                          "-idr_interval", "0"] + gop)
    if encoder == "h264_vaapi":
        qp = os.environ.get("OPENDJ_VAAPI_QP", "22")
        qp = qp if qp.isdigit() and int(qp) <= 51 else "22"
        return (["-vaapi_device", os.environ.get("OPENDJ_VAAPI_DEVICE", "/dev/dri/renderD128"),
                 "-c:v", "h264_vaapi", "-rc_mode", "CQP", "-qp", qp, "-profile:v", "high"]
                + ["-bf", "0", "-refs", "1", "-aud", "1"] + gop)
    if encoder == "h264_videotoolbox":
        return (["-c:v", "h264_videotoolbox", "-realtime", "1", "-prio_speed", "1", "-allow_sw", "0",
                 "-constant_bit_rate", "1", "-profile:v", "high", "-level:v", "5.1"]
                + rate + ["-bf", "0", "-max_ref_frames", "1", "-bsf:v", "h264_metadata=aud=insert"] + gop)
    if encoder == "libx264":
        x264 = ("aud=1:keyint=%d:min-keyint=%d:scenecut=0:ref=1:bframes=0:nal-hrd=cbr:force-cfr=1:"
                "repeat-headers=1:threads=%d:8x8dct=1" % (period, period, max(1, int(x264_threads))))
        return (["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p",
                 "-profile:v", "high", "-level:v", "5.1"] + rate + ["-x264-params", x264] + gop)
    raise ValueError("unknown encoder %r" % encoder)


def _fit_filter(zoom: float = 1.0, hwupload: bool = False) -> str:
    crop = "" if zoom <= 1.0 else "crop=iw/%g:ih/%g," % (zoom, zoom)
    f = (crop + "scale=%d:%d:force_original_aspect_ratio=decrease:flags=bicubic,"
         "pad=%d:%d:(ow-iw)/2:(oh-ih)/2,format=nv12" % (WIDTH, HEIGHT, WIDTH, HEIGHT))
    return f + (",hwupload" if hwupload else "")


def encoder_command(ffmpeg: str, source: str, fps: int, mbit: float, display: int, keyframe_s: int,
                    encoder: str = "h264_nvenc", capture: str = "ddagrab", out: str = "pipe:1",
                    zoom: float = 1.0, x264_threads: int = 1, frames: int = 0,
                    region: Optional[str] = None, device: str = "",
                    device_mode: str = "") -> List[str]:
    """Full ffmpeg argv: grab the screen, fit to 1080p nv12, encode, write raw H.264.

    ``source="device"`` reads a capture device instead (``capture`` is then its
    backend, ``device`` its id, ``device_mode`` an optional ``WxH@fps``; see
    :mod:`opendj.media.devices`).

    ``out='null'`` writes to the null muxer (used by :func:`probe`); otherwise the
    Annex-B elementary stream is written to ``out`` (``pipe:1`` for the streamer).
    """
    fit = _fit_filter(zoom, hwupload=(encoder == "h264_vaapi"))
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error"]

    if source == "device":
        from .devices import input_args
        if not device:
            raise ValueError("no capture device given")
        cmd += input_args(capture, device, device_mode) + ["-vf", fit]
    elif capture == "test":
        cmd += ["-re", "-f", "lavfi", "-i", "testsrc2=size=%dx%d:rate=%d" % (WIDTH, HEIGHT, fps),
                "-vf", "format=nv12" if encoder != "h264_vaapi" else "format=nv12,hwupload"]
    elif capture == "ddagrab":
        cmd += ["-filter_complex",
                "ddagrab=output_idx=%d:framerate=%d:draw_mouse=1,hwdownload,format=bgra,%s[v]"
                % (display, fps, fit), "-map", "[v]"]
    elif capture == "gdigrab":
        cmd += ["-f", "gdigrab", "-framerate", str(fps), "-draw_mouse", "1", "-i", "desktop", "-vf", fit]
    elif capture == "x11grab":
        src = os.environ.get("DISPLAY", ":0")
        grab = []
        if region:
            m = re.fullmatch(r"(\d+)x(\d+)\+(\d+)\+(\d+)", region)
            if not m:
                raise ValueError("--region must look like 1920x1080+0+600")
            grab = ["-video_size", "%sx%s" % m.group(1, 2)]
            src += "+%s,%s" % m.group(3, 4)
        cmd += ["-f", "x11grab", "-draw_mouse", "1", "-framerate", str(fps)] + grab + ["-i", src, "-vf", fit]
    elif capture == "avfoundation":
        cmd += ["-f", "avfoundation", "-capture_cursor", "1", "-framerate", str(fps),
                "-pixel_format", "nv12", "-i", "Capture screen %d:none" % display, "-vf", fit]
    else:
        raise ValueError("unknown capture %r" % capture)

    cmd += ["-fps_mode", "vfr", "-an"] + encoder_args(encoder, fps, mbit, keyframe_s, x264_threads,
                                                      time_keys=(source == "device"))
    cmd += ["-flush_packets", "1"]
    if frames:
        cmd += ["-frames:v", str(frames)]
    if out == "null":
        return cmd + ["-f", "null", "-"]
    return cmd + ["-f", "h264", out]


# --------------------------------------------------------------------------- #
# Probing / auto-selection
# --------------------------------------------------------------------------- #
def probe(ffmpeg: str, source: str, capture: str, encoder: str, fps: int, display: int,
          device: str = "", device_mode: str = "") -> Tuple[bool, str]:
    """Try to encode 6 frames to null. Returns ``(ok, error_text)``."""
    cmd = encoder_command(ffmpeg, source, min(fps, 60), 20, display, 1, frames=6,
                          encoder=encoder, capture=capture, out="null", device=device,
                          device_mode=device_mode)
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=25, **TEXT, **no_window())
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    if r.returncode == 0:
        return True, ""
    err = (r.stderr or r.stdout or "").strip().splitlines()
    return False, (err[-1] if err else "failed")


def pick_pipeline(ffmpeg: str, source: str = "desktop", display: int = 0,
                  want_encoder: Optional[str] = None, want_capture: Optional[str] = None,
                  fps: int = 100, log=lambda *_: None, device: str = "",
                  device_mode: str = "") -> Tuple[str, str]:
    """Return the first ``(capture, encoder)`` that really produces frames on this PC.

    Walks captures (outer) × encoders (inner), best first, probing each. Raises
    :class:`~opendj.core.errors.ToolNotFound` kin via the caller if nothing works.
    """
    captures = [want_capture] if want_capture else default_captures(source)
    encoders = [want_encoder] if want_encoder else platform_encoders()
    last_err = ""
    for capture in captures:
        for encoder in encoders:
            ok, err = probe(ffmpeg, source, capture, encoder, fps, display, device, device_mode)
            log("  try %-10s + %-18s: %s" % (capture, ENCODER_NAMES.get(encoder, encoder),
                                             "ok" if ok else "no (%s)" % (err[:120] or "failed")))
            if ok:
                return capture, encoder
            last_err = err
    from ..core.errors import StreamError
    wayland_note = (
        " Wayland session detected: x11grab requires an X11 session or XWayland DISPLAY."
        if sys.platform.startswith("linux") and source == "desktop" and os.environ.get("WAYLAND_DISPLAY")
        else ""
    )
    raise StreamError(
        "No working capture+encoder pipeline was found on this PC.",
        hint=f"Last error: {last_err or 'unknown'}.{wayland_note} Check FFmpeg and GPU drivers.",
    )


if __name__ == "__main__":
    args = encoder_command("ffmpeg", "test", 100, 40, 0, 3, encoder="h264_nvenc", capture="test")
    assert "-refs" in args and args[args.index("-refs") + 1] == "1"
    assert "-bf" in args and args[args.index("-bf") + 1] == "0"
    assert "-aud" in args and args[args.index("-aud") + 1] == "1"
    assert "1920:1080" in " ".join(encoder_command("ffmpeg", "desktop", 100, 40, 0, 3,
                                                    encoder="libx264", capture="x11grab"))
    # IDR period = fps * keyframe_s
    a = encoder_command("ffmpeg", "test", 100, 40, 0, 3, encoder="h264_nvenc", capture="test")
    assert a[a.index("-g") + 1] == "300"
    print("encoder self-check OK; nvenc argv:", " ".join(args[-20:]))
