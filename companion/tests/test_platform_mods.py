"""Built-in plugins whose goggles side is a ROTORLINK mod (Sim Display -> pcdisplay,
Analog VRX -> analog): status from ``rld status``, install left to the app; plus the
PC-side channel table and the read-only survey."""
from __future__ import annotations

import dataclasses

import pytest
from fake_adb import FakeAdb

from opendj.core.config import AppPaths, Config
from opendj.core.errors import ManagedByApp
from opendj.core.events import EventBus
from opendj.device import survey as sv
from opendj.device.detect import DeviceState
from opendj.plugins import build_registry
from opendj.plugins import context as context_mod
from opendj.plugins.analog_vrx.channels import all_channels, channel_mhz, parse_tune_spec
from opendj.plugins.context import PluginContext


@pytest.fixture
def env_with_goggles(tmp_path, monkeypatch):
    paths = dataclasses.replace(
        AppPaths.resolve(),
        data=tmp_path / "data",
        logs=tmp_path / "data" / "logs",
        config_file=tmp_path / "data" / "config.json",
    )
    adb = FakeAdb()
    dev = DeviceState(
        present=True, transport="adb", serial=adb.serial, product=adb.product,
        model_name="DJI Goggles 3", supported=True, adb_ready=True,
        firmware_version="01.00.1600", firmware_confidence="verified",
        selinux="enforcing", adb_available=True, usb_available=True,
    )
    ctx = PluginContext(Config(), paths, EventBus())
    monkeypatch.setattr(context_mod, "detect", lambda *a, **k: dev)
    monkeypatch.setattr(ctx, "open_goggles", lambda *a, **k: adb)
    monkeypatch.setattr(ctx, "adb_for", lambda *a, **k: adb)
    reg = build_registry(ctx)
    return ctx, reg, adb


def test_platform_mods_are_installed_with_the_app_and_never_touch_the_goggles(env_with_goggles):
    ctx, reg, adb = env_with_goggles
    adb.rld_installed = True
    for pid, mod in (("sim_display", "pcdisplay"), ("analog_vrx", "analog")):
        with pytest.raises(ManagedByApp) as exc:
            reg.install(pid)
        assert mod in exc.value.message and "rotorlink app" in exc.value.hint.lower()
        with pytest.raises(ManagedByApp):
            reg.uninstall(pid)
    assert adb.files == {} and not any(c.startswith(("rm ", "mount", "runcon")) for c in adb.cmds)
    assert not ctx.is_recorded_installed("analog_vrx")


def test_platform_mod_status_follows_rld(env_with_goggles):
    ctx, reg, adb = env_with_goggles
    st = reg.statuses()
    assert st["sim_display"]["managed_by_app"] is True
    assert st["sim_display"]["installed"] is False
    assert "ROTORLINK is not installed" in st["sim_display"]["detail"]

    adb.rld_installed = True
    ctx.invalidate_detect()
    st = reg.statuses()
    assert st["sim_display"]["installed"] is True                        # pcdisplay 1.0.0
    assert "pcdisplay 1.0.0 on the goggles; mods stopped" in st["sim_display"]["detail"]
    assert st["analog_vrx"]["installed"] is False
    assert "the analog mod is not installed" in st["analog_vrx"]["detail"]
    assert ctx.is_recorded_installed("sim_display")

    adb.mods.append(("analog", "0.5.0", "mod"))
    adb.session_running = adb.healthy = True
    adb.ui_pid = 77
    ctx.invalidate_detect()
    st = reg.statuses()
    assert st["analog_vrx"]["installed"] is True
    assert st["analog_vrx"]["data"]["version"] == "0.5.0"
    assert st["analog_vrx"]["data"]["session"] == "healthy"
    # status reads only: rld status and getprop/getenforce, nothing that changes the goggles
    assert all("rld status" in c or c.startswith(("getprop", "getenforce")) for c in adb.cmds), adb.cmds


def test_platform_mod_status_without_goggles_keeps_what_was_seen(tmp_path, monkeypatch):
    paths = dataclasses.replace(AppPaths.resolve(), data=tmp_path, logs=tmp_path / "logs",
                                config_file=tmp_path / "config.json")
    ctx = PluginContext(Config(), paths, EventBus())
    monkeypatch.setattr(context_mod, "detect", lambda *a, **k: DeviceState(present=False))
    reg = build_registry(ctx)
    ctx.record_installed("analog_vrx", True, name="Analog VRX")
    st = reg.statuses()["analog_vrx"]
    assert st["installed"] is True and "goggles not connected" in st["detail"]
    assert "was on them last time" in st["detail"]


def test_analog_channel_table_and_parser():
    chs = all_channels()
    assert len(chs) == 48
    assert channel_mhz("R", 1) == 5658
    assert channel_mhz("R", 8) == 5917
    assert channel_mhz("L", 1) == 5362
    assert parse_tune_spec("r4") == ("R", 4, 5769)
    assert parse_tune_spec("5800") == ("F", 4, 5800)
    assert parse_tune_spec("5880MHz") == ("R", 7, 5880)
    with pytest.raises(ValueError):
        parse_tune_spec("Z9")


def test_survey_sdr_usb_host_and_osd_probes_are_read_only_and_parsed():
    class SdrFakeAdb:
        serial = "FAKE"

        def __init__(self):
            self.cmds = []

        def shell(self, cmd, timeout=30):
            self.cmds.append(cmd)
            if cmd.startswith("find /dev -maxdepth 2"):
                return "/dev/dji_sdr0\n/dev/rpmsg_dsp\n"
            if cmd.startswith("grep -H . /sys/bus/usb/devices"):
                return "/sys/bus/usb/devices/1-1/product:RTL8812BU Wireless Adapter\n"
            if cmd.startswith("ls /vendor/lib /vendor/lib64"):
                return "libduss_sdr.so\nlibosd_render.so\n"
            if cmd.startswith("find /vendor /system/etc"):
                return "/vendor/etc/osd/default_font.png\n"
            return ""

    adb = SdrFakeAdb()
    rep = sv.run_survey(adb)
    for c in adb.cmds:
        sv.assert_read_only(c)
    joined = "\n".join(rep.findings)
    assert "/dev/dji_sdr0" in joined
    assert "RTL8812BU Wireless Adapter" in joined
    assert "libduss_sdr.so" in joined
    assert "stock OSD/font assets: 1 found" in joined


def test_hand_off_leaves_adb_to_the_app_until_taken_back(env_with_goggles, monkeypatch):
    from opendj.core.errors import OpendjError
    from opendj.device.adb import Adb

    ctx, reg, adb = env_with_goggles
    monkeypatch.undo()                                       # the real open_goggles and adb_for
    killed = []
    monkeypatch.setattr(context_mod, "detect", lambda *a, **k: pytest.fail("adb used while handed off"))
    monkeypatch.setattr(context_mod, "find_adb", lambda *_a: "adb")
    monkeypatch.setattr(Adb, "kill_server", lambda self: killed.append(True))
    ctx.hand_off(True)
    assert killed == [True] and ctx.handed_off
    st = ctx.detect(max_age=0)
    assert st.present is False and "ROTORLINK app" in st.detail
    assert ctx.rld_status(max_age=0) is None
    with pytest.raises(OpendjError, match="with the ROTORLINK app"):
        ctx.open_goggles()
    assert reg.statuses()["sim_display"]["installed"] is False
    ctx.hand_off(False)
    assert not ctx.handed_off and killed == [True]
