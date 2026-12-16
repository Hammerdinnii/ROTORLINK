"""Picture-in-picture: placement, the FFmpeg source, and the PC-only plugin."""
import dataclasses
import io
import shutil
import threading
import time

import pytest

from opendj.core.config import AppPaths, Config
from opendj.core.errors import OpendjError, StreamError
from opendj.core.events import EventBus
from opendj.device.detect import DeviceState
from opendj.media import devices as dv
from opendj.media import pip as pipm
from opendj.osd.menu import Key
from opendj.osd.surface import FULL_FRAME, Surface
from opendj.plugins import build_registry
from opendj.plugins import context as context_mod
from opendj.plugins.context import PluginContext
from opendj.plugins.pip import plugin as pip_plugin_mod

HAVE_FFMPEG = shutil.which("ffmpeg") is not None


# -- placement ------------------------------------------------------------------ #
@pytest.mark.parametrize("corner", pipm.CORNERS)
def test_pip_stays_inside_the_picture_in_every_corner(corner):
    vp = (0, 0, 1920, 1080)
    x, y, w, h = pipm.pip_rect(vp, corner, 28)
    assert w % 2 == 0 and h % 2 == 0
    assert pipm.MARGIN <= x and x + w <= 1920 - pipm.MARGIN
    assert pipm.MARGIN <= y and y + h <= 1080 - pipm.MARGIN
    assert (x < 960) == corner.endswith("left") and (y < 540) == corner.startswith("top")


def test_pip_size_and_aspect():
    x, y, w, h = pipm.pip_rect((0, 0, 1920, 1080), "bottom-left", 28)
    assert w == 536 and abs((w - 6) / (h - 6) - 16 / 9) < 0.02
    assert pipm.pip_rect((0, 0, 1920, 1080), "top-left", 99)[2] == 960      # capped at 50%
    assert pipm.pip_rect((0, 0, 1920, 1080), "nowhere", 28)[:2] == (28, 1080 - 28 - h)


def test_pip_avoids_the_black_bars_of_a_4_3_screen():
    vp = (240, 0, 1440, 1080)                    # a 4:3 screen fitted into 16:9
    x, _, w, _ = pipm.pip_rect(vp, "top-right", 28)
    assert x + w == 240 + 1440 - pipm.MARGIN
    assert pipm.pip_rect(vp, "top-left", 28)[0] == 240 + pipm.MARGIN


# -- the FFmpeg source ------------------------------------------------------------ #
def test_input_args_for_each_source():
    assert "testsrc2" in " ".join(pipm.input_args("test", fps=25))
    assert pipm.input_args("url", "udp://127.0.0.1:5600")[-2:] == ["-i", "udp://127.0.0.1:5600"]
    with pytest.raises(StreamError, match="address"):
        pipm.input_args("url", "")
    with pytest.raises(StreamError, match="Real View") as e:
        pipm.input_args("realview")
    assert "research" in e.value.hint
    cam = dv.VideoDevice(id="/dev/video0", name="USB2.0 PC CAMERA", backend="v4l2")
    assert pipm.input_args("USB2.0 PC CAMERA", device=cam)[-1] == "/dev/video0"
    with pytest.raises(StreamError, match="not connected"):
        pipm.input_args("USB2.0 PC CAMERA", device=None)


def test_pip_command_draws_the_border_and_writes_rgba():
    cmd = pipm.pip_command("ffmpeg", ["-i", "x"], 536, 306, 30, (255, 128, 0))
    vf = cmd[cmd.index("-vf") + 1]
    assert "scale=530:300" in vf and "pad=536:306:3:3:color=0xff8000" in vf and "fps=30" in vf
    assert cmd[-5:] == ["-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"]


class _FakeProc:
    def __init__(self, data: bytes, err: bytes = b""):
        self.stdout, self.stderr = io.BytesIO(data), io.BytesIO(err)
        self.terminated = False

    def poll(self):
        return 0 if self.terminated else None

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


def _wait(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def test_source_reads_whole_frames_then_reports_the_end():
    w, h = 8, 4
    frames, ended = [], []
    proc = _FakeProc(bytes(range(w * h * 4)) * 3 + b"\x01\x02", b"Input/output error\n")
    src = pipm.PipSource(["ffmpeg"], w, h, on_frame=frames.append, on_end=ended.append,
                         popen=lambda *a, **k: proc)
    src.start()
    assert _wait(lambda: ended)
    assert len(frames) == 3 and all(len(f) == w * h * 4 for f in frames)   # partial tail dropped
    assert src.state == "ended" and "Input/output error" in ended[0]
    assert proc.terminated


def test_source_stop_is_quiet():
    ended = []
    gate = threading.Event()

    class Slow(_FakeProc):
        def __init__(self):
            super().__init__(b"")
            self.stdout = self

        def read(self, n):
            gate.wait(5)
            return b""

    src = pipm.PipSource(["ffmpeg"], 2, 2, on_frame=lambda _b: None, on_end=ended.append,
                         popen=lambda *a, **k: Slow())
    src.start()
    src.stop()
    gate.set()
    time.sleep(0.1)
    assert ended == [] and src.state == "stopped"


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs FFmpeg")
def test_real_test_card_produces_frames_of_the_pip_size():
    w, h = 320, 186
    frames = []
    cmd = pipm.pip_command(shutil.which("ffmpeg"), pipm.input_args("test", fps=30), w, h, 30)
    src = pipm.PipSource(cmd, w, h, on_frame=frames.append)
    src.start()
    try:
        assert _wait(lambda: len(frames) >= 5, timeout=10)
    finally:
        src.stop()
    f = frames[0]
    assert len(f) == w * h * 4
    assert f[3] == 255 and f[0:3] == bytes((78, 161, 255))   # corner pixel: the border, opaque


# -- the plugin ------------------------------------------------------------------- #
class _Recorder(Surface):
    presents = True

    def __init__(self):
        self.shown, self.hidden = {}, []

    def show(self, layer):
        self.shown[layer.id] = layer

    def hide(self, layer_id):
        self.hidden.append(layer_id)
        self.shown.pop(layer_id, None)

    def viewport(self):
        return FULL_FRAME


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    paths = dataclasses.replace(AppPaths.resolve(), data=tmp_path, logs=tmp_path / "logs",
                                config_file=tmp_path / "config.json")
    c = PluginContext(Config(), paths, EventBus())

    def no_device(*_a, **_k):
        raise AssertionError("must not touch the goggles")

    monkeypatch.setattr(context_mod, "detect", lambda *a, **k: DeviceState())
    monkeypatch.setattr(PluginContext, "open_goggles", no_device)
    monkeypatch.setattr(pip_plugin_mod.dv, "list_devices", lambda *_a, **_k: [
        dv.VideoDevice(id="/dev/video0", name="USB2.0 PC CAMERA", backend="v4l2")])
    return c


@pytest.fixture
def reg(ctx):
    r = build_registry(ctx)
    yield r
    r.get("pip").stop(ctx)


def test_install_changes_nothing_on_the_goggles_and_start_needs_it(reg, ctx):
    with pytest.raises(OpendjError, match="not installed"):
        reg.start("pip")
    reg.install("pip")                                     # open_goggles would raise
    assert ctx.is_recorded_installed("pip")
    reg.uninstall("pip")
    assert not ctx.is_recorded_installed("pip")


def test_a_missing_camera_is_a_clear_error(reg, ctx, monkeypatch):
    monkeypatch.setattr(pip_plugin_mod.enc, "find_ffmpeg", lambda *_a: "ffmpeg")
    reg.install("pip")
    ctx.update_pip(source="Eachine ROTG02")
    with pytest.raises(OpendjError, match="not connected"):
        reg.start("pip")


def test_source_choices_list_cameras_and_keep_real_view_out(reg, ctx):
    ctx.update_pip(url="udp://127.0.0.1:5600")
    opts = reg.get("pip").source_options(ctx)
    assert [v for v, _ in opts] == ["test", "USB2.0 PC CAMERA", "url"]
    labels = [i.label for i in reg.get("pip").menu_items(ctx)]
    assert labels == ["Show", "Source", "Corner", "Size", "Real View"]


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs FFmpeg")
def test_pip_draws_a_live_layer_and_stops_with_the_stream(reg, ctx):
    sink = _Recorder()
    ctx.overlay.attach(sink)
    reg.install("pip")
    ctx.update_pip(source="test", corner="top-right", size=20)
    reg.start("pip")
    assert _wait(lambda: "pip" in sink.shown, timeout=10)
    layer = sink.shown["pip"]
    assert layer.live
    assert (layer.x, layer.y, layer.canvas.width) == pipm.pip_rect((0, 0, 1920, 1080), "top-right", 20)[:3]
    assert reg.status("pip").running
    assert reg.telemetry().get("pip_fps", 0) >= 0
    ctx.bus.status("stream", "stopped", "")                 # the picture is gone
    assert _wait(lambda: not reg.get("pip").is_running())
    assert "pip" in sink.hidden


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs FFmpeg")
def test_menu_moves_a_running_pip(reg, ctx):
    sink = _Recorder()
    ctx.overlay.attach(sink)
    reg.install("pip")
    reg.start("pip")
    assert _wait(lambda: "pip" in sink.shown, timeout=10)
    items = {i.label: i for i in reg.get("pip").menu_items(ctx)}
    call = items["Corner"].on_key(Key.RIGHT)
    assert call() == "✓ PiP updated"
    assert ctx.config.pip.corner == "bottom-right"
    assert _wait(lambda: sink.shown.get("pip") and sink.shown["pip"].x > 960, timeout=10)
    assert items["Show"].on_key(Key.OK)() == "✓ PiP off"
    assert not reg.get("pip").is_running()
