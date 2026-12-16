"""Capture devices (cameras, capture cards, USB analog receivers) as a source."""
import subprocess
from types import SimpleNamespace

import pytest

from opendj.core.config import Config
from opendj.core.errors import StreamError
from opendj.media import devices as dv
from opendj.media import encoder as enc

DSHOW_NEW = r"""[dshow @ 0000020c5f3f6d40] "Integrated Camera" (video)
[dshow @ 0000020c5f3f6d40]   Alternative name "@device_pnp_\\?\usb#vid_04f2&pid_b6d9#6&2f6c#{65e8}\global"
[dshow @ 0000020c5f3f6d40] "USB2.0 PC CAMERA" (video)
[dshow @ 0000020c5f3f6d40]   Alternative name "@device_pnp_\\?\usb#vid_1b3f&pid_2002#aa"
[dshow @ 0000020c5f3f6d40] "OBS Virtual Camera" (none)
[dshow @ 0000020c5f3f6d40]   Alternative name "@device_sw_{860BB310}\{A3FCE0F5}"
[dshow @ 0000020c5f3f6d40] "Microphone Array (Realtek(R) Audio)" (audio)
[dshow @ 0000020c5f3f6d40]   Alternative name "@device_cm_{33D9A762}\wave_{1}"
dummy: Immediate exit requested
"""

DSHOW_OLD = r"""[dshow @ 000001a2] DirectShow video devices (some may be both video and audio devices)
[dshow @ 000001a2]  "USB2.0 PC CAMERA"
[dshow @ 000001a2]     Alternative name "@device_pnp_\\?\usb#vid_1b3f&pid_2002#aa"
[dshow @ 000001a2]  "USB2.0 PC CAMERA"
[dshow @ 000001a2]     Alternative name "@device_pnp_\\?\usb#vid_1b3f&pid_2002#bb"
[dshow @ 000001a2] DirectShow audio devices
[dshow @ 000001a2]  "Microphone (USB2.0 PC CAMERA)"
[dshow @ 000001a2]     Alternative name "@device_cm_{33D9A762}\wave_{2}"
dummy: Immediate exit requested
"""

AVFOUNDATION = """[AVFoundation indev @ 0x7f8e4c704f80] AVFoundation video devices:
[AVFoundation indev @ 0x7f8e4c704f80] [0] FaceTime HD Camera
[AVFoundation indev @ 0x7f8e4c704f80] [1] USB2.0 PC CAMERA
[AVFoundation indev @ 0x7f8e4c704f80] [2] Capture screen 0
[AVFoundation indev @ 0x7f8e4c704f80] AVFoundation audio devices:
[AVFoundation indev @ 0x7f8e4c704f80] [0] MacBook Pro Microphone
: Input/output error
"""


def test_dshow_new_format_lists_video_devices_only():
    devs = dv.parse_dshow(DSHOW_NEW)
    assert [d.name for d in devs] == ["Integrated Camera", "USB2.0 PC CAMERA"]
    assert devs[1].id == "USB2.0 PC CAMERA"
    assert devs[1].detail.startswith("@device_pnp_")
    assert all(d.backend == "dshow" for d in devs)


def test_dshow_old_format_and_two_identical_receivers():
    devs = dv.parse_dshow(DSHOW_OLD)
    assert len(devs) == 2                                  # the audio section is left out
    assert devs[0].id != devs[1].id                        # opened by alternative name
    assert all(d.id.startswith("@device_pnp_") for d in devs)
    assert devs[0].name != devs[1].name


def test_avfoundation_skips_screens_and_audio():
    devs = dv.parse_avfoundation(AVFOUNDATION)
    assert [(d.id, d.name) for d in devs] == [("0", "FaceTime HD Camera"), ("1", "USB2.0 PC CAMERA")]


def test_v4l2_lists_capture_nodes_from_sysfs(tmp_path):
    for node, index, name in (("video0", "0", "USB2.0 PC CAMERA: USB2.0 PC CAM"),
                              ("video1", "1", "USB2.0 PC CAMERA: USB2.0 PC CAM"),
                              ("video10", "0", "Cam Link 4K"), ("video2", "0", "Integrated")):
        (tmp_path / node).mkdir()
        (tmp_path / node / "index").write_text(index + "\n")
        (tmp_path / node / "name").write_text(name + "\n")
    (tmp_path / "v4l-subdev0").mkdir()
    devs = dv.list_v4l2(tmp_path)
    assert [d.id for d in devs] == ["/dev/video0", "/dev/video2", "/dev/video10"]
    assert devs[0].name.startswith("USB2.0 PC CAMERA")


def test_v4l2_without_sysfs_is_empty(tmp_path):
    assert dv.list_v4l2(tmp_path / "missing") == []


def test_list_devices_runs_ffmpeg_for_dshow_and_never_raises():
    seen = {}

    def run(cmd, **_k):
        seen["cmd"] = cmd
        return SimpleNamespace(stdout="", stderr=DSHOW_NEW, returncode=1)

    devs = dv.list_devices("ffmpeg", "dshow", run=run)
    assert [d.name for d in devs] == ["Integrated Camera", "USB2.0 PC CAMERA"]
    assert seen["cmd"][-4:] == ["-f", "dshow", "-i", "dummy"]

    def boom(*_a, **_k):
        raise subprocess.TimeoutExpired("ffmpeg", 15)

    assert dv.list_devices("ffmpeg", "dshow", run=boom) == []
    assert dv.list_devices(None, "avfoundation") == []


def test_find_and_resolve_by_name():
    devs = dv.parse_dshow(DSHOW_NEW)
    assert dv.find_device(devs, "usb2.0 pc camera").id == "USB2.0 PC CAMERA"
    assert dv.find_device(devs, "") is None
    assert dv.resolve(None, "Integrated Camera", devices=devs).name == "Integrated Camera"
    with pytest.raises(StreamError) as e:
        dv.resolve(None, "Eachine ROTG02", devices=devs)
    assert "not connected" in e.value.message and "Integrated Camera" in e.value.hint
    with pytest.raises(StreamError, match="No capture device"):
        dv.resolve(None, "", devices=devs)


@pytest.mark.parametrize("mode,expected", [
    ("", (None, None)), ("1280x720@60", ("1280x720", 60)), ("720x480", ("720x480", None)),
    ("@30", (None, 30)), (" 640x480 @ 30 ", ("640x480", 30)),
])
def test_capture_modes(mode, expected):
    assert dv.parse_mode(mode) == expected


def test_bad_capture_mode():
    with pytest.raises(ValueError):
        dv.parse_mode("hd please")


def test_input_args_per_backend():
    a = dv.input_args("dshow", "USB2.0 PC CAMERA", "720x480@30")
    assert a[-2:] == ["-i", "video=USB2.0 PC CAMERA"]
    assert a[a.index("-video_size") + 1] == "720x480" and a[a.index("-framerate") + 1] == "30"
    assert dv.input_args("avfoundation", "1")[-1] == "1:none"
    assert dv.input_args("v4l2", "/dev/video0")[-3:] == ["v4l2", "-i", "/dev/video0"]
    assert "nobuffer" in dv.input_args("v4l2", "/dev/video0")
    with pytest.raises(ValueError):
        dv.input_args("gdigrab", "x")


def test_encoder_reads_a_device_with_time_based_key_frames():
    cmd = enc.encoder_command("ffmpeg", "device", 100, 30, 0, 2, encoder="libx264",
                              capture="v4l2", device="/dev/video0", device_mode="720x480@30")
    joined = " ".join(cmd)
    assert "-f v4l2" in joined and "-i /dev/video0" in joined
    assert "scale=1920:1080" in joined                     # fitted to the goggles' panel
    assert cmd[cmd.index("-force_key_frames") + 1] == "expr:gte(t,n_forced*2)"
    assert "aud=1" in joined
    desktop = enc.encoder_command("ffmpeg", "desktop", 100, 30, 0, 2, encoder="libx264",
                                  capture="x11grab")
    assert desktop[desktop.index("-force_key_frames") + 1] == "expr:not(mod(n,200))"
    with pytest.raises(ValueError):
        enc.encoder_command("ffmpeg", "device", 100, 30, 0, 2, encoder="libx264", capture="v4l2")


def test_default_capture_for_a_device_is_the_platform_backend():
    assert enc.default_captures("device") == [dv.backend_for_platform()]
    assert dv.backend_for_platform("win32") == "dshow"
    assert dv.backend_for_platform("darwin") == "avfoundation"
    assert dv.backend_for_platform("linux") == "v4l2"


def test_config_accepts_only_known_stream_sources(tmp_path):
    from opendj.core.config import _merge
    cfg = Config()
    _merge(cfg.stream, {"source": "device", "device": "USB2.0 PC CAMERA"})
    assert cfg.stream.source == "device"
    _merge(cfg.stream, {"source": "hdmi"})
    assert cfg.stream.source == "device"                   # unknown value: kept as it was
    _merge(cfg.pip, {"corner": "middle", "size": 99})
    assert cfg.pip.corner == "bottom-left" and cfg.pip.size == 28
