"""The plugin registry: ordering, status shape, availability gating, records."""
import dataclasses
import threading

import pytest

from opendj.core.config import AppPaths, Config
from opendj.core.errors import OpendjError
from opendj.core.events import EventBus, ProgressEvent
from opendj.device.detect import DeviceState
from opendj.plugins import build_registry
from opendj.plugins import context as context_mod
from opendj.plugins.base import Plugin, PluginInfo, PluginStatus
from opendj.plugins.context import PluginContext
from opendj.plugins.registry import Registry


@pytest.fixture
def ctx(tmp_path):
    paths = dataclasses.replace(AppPaths.resolve(), data=tmp_path, logs=tmp_path / "logs",
                                config_file=tmp_path / "config.json")
    return PluginContext(Config(), paths, EventBus())


def test_feature_priority_order(ctx):
    reg = build_registry(ctx)
    assert [p.id for p in reg.all()] == ["sim_display", "osd_menu", "osd_font", "native_video",
                                         "analog_vrx", "pip", "dji_ui_theme"]


def test_statuses_shape_and_availability(ctx):
    reg = build_registry(ctx)
    st = reg.statuses()
    assert set(st) == {
        "sim_display", "osd_menu", "osd_font", "native_video",
        "analog_vrx", "pip", "dji_ui_theme",
    }
    assert st["sim_display"]["available"] is True
    assert st["osd_menu"]["available"] is True               # PC-side prototype
    assert st["osd_font"]["available"] is True               # PC-side prototype
    assert st["native_video"]["available"] is False         # research track
    assert st["analog_vrx"]["available"] is True            # the analog mod, via the app
    assert st["analog_vrx"]["pc_only"] is False and st["analog_vrx"]["managed_by_app"] is True
    assert st["sim_display"]["managed_by_app"] is True       # the pcdisplay mod
    assert st["pip"]["available"] is True                    # PC-side prototype
    assert st["pip"]["pc_only"] is True and st["pip"]["managed_by_app"] is False
    assert st["dji_ui_theme"]["available"] is True          # PC-side studio, no mod yet
    assert st["dji_ui_theme"]["pc_only"] is True
    assert st["dji_ui_theme"]["data"]["installable"] is False
    for pid, s in st.items():
        assert {"id", "name", "summary", "order", "maturity", "installed", "running",
                "managed_by_app"} <= set(s)


def test_installing_unavailable_plugin_is_refused(ctx):
    reg = build_registry(ctx)
    with pytest.raises(OpendjError):
        reg.install("native_video")


def test_unknown_plugin_raises(ctx):
    reg = build_registry(ctx)
    with pytest.raises(OpendjError):
        reg.get("does_not_exist")


def test_install_order_resolves_self(ctx):
    reg = build_registry(ctx)
    assert reg._install_order("sim_display") == ["sim_display"]


def test_install_record_roundtrip(ctx):
    assert ctx.is_recorded_installed("sim_display") is False
    ctx.record_installed("sim_display", True, name="Sim Display")
    assert ctx.is_recorded_installed("sim_display") is True
    ctx.record_installed("sim_display", False)
    assert ctx.is_recorded_installed("sim_display") is False


def test_scaffold_uninstall_is_a_clean_noop(ctx):
    reg = build_registry(ctx)
    reg.uninstall("native_video")                            # must not raise
    assert ctx.is_recorded_installed("native_video") is False


# -- one operation at a time; error wrapping ---------------------------------- #
class _Blocking(Plugin):
    info = PluginInfo(id="blocking", name="Blocking", summary="test")

    def __init__(self):
        self.entered, self.release = threading.Event(), threading.Event()

    def status(self, ctx):
        raise AssertionError("install must not probe the device for the plugin it installs")

    def install(self, ctx, progress):
        self.entered.set()
        self.release.wait(5)

    def uninstall(self, ctx, progress):
        raise TimeoutError("adb timed out")


def test_only_one_device_operation_runs_at_a_time(ctx):
    reg = Registry(ctx)
    plugin = _Blocking()
    reg.register(plugin)
    t = threading.Thread(target=reg.install, args=("blocking",))
    t.start()
    assert plugin.entered.wait(5)
    assert reg.busy and reg.current_op == {"op": "install", "plugin": "blocking"}
    with pytest.raises(OpendjError, match="still running"):
        reg.uninstall("blocking")                           # e.g. the dashboard, mid-install
    plugin.release.set()
    t.join(5)
    assert not reg.busy and reg.current_op is None
    assert ctx.is_recorded_installed("blocking")


def test_unexpected_uninstall_error_is_wrapped_and_finishes_progress(ctx):
    reg = Registry(ctx)
    reg.register(_Blocking())
    done = []
    ctx.bus.subscribe(lambda e: done.append(e) if isinstance(e, ProgressEvent) and e.done else None)
    with pytest.raises(OpendjError, match="failed unexpectedly"):
        reg.uninstall("blocking")
    assert len(done) == 1 and done[0].ok is False           # the GUI progress bar is not left spinning
    assert not reg.busy


def test_shutdown_stops_every_plugin_and_never_raises(ctx):
    stopped = []

    class _Stops(Plugin):
        def __init__(self, pid, fail):
            self.info = PluginInfo(id=pid, name=pid, summary="")
            self.fail = fail

        def status(self, ctx):
            return PluginStatus()

        def stop(self, ctx):
            stopped.append(self.id)
            if self.fail:
                raise RuntimeError("boom")

    reg = Registry(ctx)
    reg.register(_Stops("a", fail=True))
    reg.register(_Stops("b", fail=False))
    reg.shutdown()
    assert sorted(stopped) == ["a", "b"]


# -- the shared device snapshot ----------------------------------------------- #
def test_detect_snapshot_is_shared_and_invalidated(ctx, monkeypatch):
    calls = []

    def slow_detect(*_a, **_k):
        calls.append(1)
        threading.Event().wait(0.2)
        return DeviceState()

    monkeypatch.setattr(context_mod, "detect", slow_detect)
    threads = [threading.Thread(target=ctx.detect) for _ in range(5)]   # GUI + dashboard + status()
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert len(calls) == 1
    ctx.detect()
    assert len(calls) == 1                                  # still fresh
    ctx.invalidate_detect()
    ctx.detect()
    assert len(calls) == 2
    ctx.detect(max_age=0)
    assert len(calls) == 3


def test_damaged_install_record_is_tolerated(ctx):
    ctx.paths.data.mkdir(parents=True, exist_ok=True)
    (ctx.paths.data / "plugins.json").write_text("[1, 2]", encoding="utf-8")
    assert ctx.is_recorded_installed("sim_display") is False
    ctx.record_installed("sim_display", True)
    assert ctx.is_recorded_installed("sim_display") is True
    assert not list(ctx.paths.data.glob("*.tmp"))           # atomic write left nothing behind


class _Recording(Plugin):
    info = PluginInfo(id="recording", name="Recording", summary="test")

    def __init__(self):
        self.calls = []

    def status(self, ctx):
        return PluginStatus(installed=True, running=False, available=True)

    def uninstall(self, ctx, progress, allow_unverified_firmware=False):
        self.calls.append(allow_unverified_firmware)


def test_unverified_firmware_consent_reaches_the_plugin_only_when_given(ctx):
    reg = Registry(ctx)
    plugin = _Recording()
    reg.register(plugin)
    reg.uninstall("recording")
    reg.uninstall("recording", allow_unverified_firmware=True)
    assert plugin.calls == [False, True]
