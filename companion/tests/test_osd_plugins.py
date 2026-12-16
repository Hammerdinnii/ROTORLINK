"""The menu and font plugins: PC-only lifecycle, the menu tree, buttons, telemetry."""
import dataclasses
import io
import json
import struct
import threading
import time

import pytest

from opendj.core.config import AppPaths, Config
from opendj.core.errors import OpendjError
from opendj.core.events import EventBus, StatusEvent
from opendj.device import buttons as buttons_mod
from opendj.device.buttons import ButtonReader, getevent_command
from opendj.device.detect import DeviceState
from opendj.media import ep_protocol as ep
from opendj.media.streamer import Streamer, _now_us
from opendj.osd.input import KEY_BACK, KeyMap
from opendj.osd.menu import Key
from opendj.osd.readouts import LAYER
from opendj.plugins import build_registry
from opendj.plugins import context as context_mod
from opendj.plugins.context import PluginContext
from opendj.plugins.osd_menu import plugin as menu_plugin_mod
from opendj.plugins.osd_menu.tree import build_root


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    paths = dataclasses.replace(AppPaths.resolve(), data=tmp_path, logs=tmp_path / "logs",
                                config_file=tmp_path / "config.json")
    c = PluginContext(Config(), paths, EventBus())

    def no_device(*_a, **_k):
        raise AssertionError("must not touch the goggles")

    monkeypatch.setattr(context_mod, "detect", lambda *a, **k: DeviceState())
    monkeypatch.setattr(PluginContext, "open_goggles", no_device)
    return c


@pytest.fixture
def reg(ctx):
    return build_registry(ctx)


# -- lifecycle: nothing on the goggles ------------------------------------------ #
@pytest.mark.parametrize("pid", ["osd_menu", "osd_font"])
def test_install_and_uninstall_change_nothing_on_the_goggles(reg, ctx, pid):
    reg.install(pid)                       # open_goggles would raise
    assert ctx.is_recorded_installed(pid)
    assert reg.status(pid).installed
    reg.uninstall(pid)
    assert not ctx.is_recorded_installed(pid)


@pytest.mark.parametrize("pid", ["osd_menu", "osd_font"])
def test_start_refuses_until_installed(reg, pid):
    with pytest.raises(OpendjError, match="not installed"):
        reg.start(pid)


def test_autostart_starts_only_installed_pc_side_runtimes(reg, ctx, monkeypatch):
    monkeypatch.setattr(menu_plugin_mod, "find_adb", lambda *_a: "adb")
    reg.autostart()
    assert not reg.get("osd_menu").is_running()
    reg.install("osd_menu")
    reg.install("osd_font")
    reg.autostart()
    try:
        assert reg.get("osd_menu").is_running()          # waiting for goggles: no adb ready
        assert reg.get("osd_font").is_running()
        assert not reg.get("sim_display").is_running()   # never autostarted
        assert reg.status("osd_menu").data["reader"] == "waiting"
    finally:
        reg.shutdown()
    assert not reg.get("osd_menu").is_running()
    assert not reg.get("osd_font").is_running()


def test_font_pack_is_used_only_while_the_font_engine_is_installed(reg, ctx):
    ctx.config.osd.font = "mypack"
    assert ctx.osd_prefs().font == "stock"
    reg.install("osd_font")
    assert ctx.osd_prefs().font == "mypack"
    assert "Using the stock font" in reg.status("osd_font").detail   # pack missing -> fallback


# -- the menu tree ---------------------------------------------------------------- #
def _ctl(reg, ctx):
    ctl = reg.get("osd_menu").controller(ctx)
    ctl._run_async = False
    return ctl


def _goto(ctl, label):
    for _ in range(30):
        if ctl.nav.selected().label == label:
            return
        ctl.press(Key.DOWN)
    raise AssertionError(f"no item {label!r}: {[r.label for r in ctl.view().rows]}")


def _open_system(ctl, sub_label):
    _goto(ctl, "System")
    ctl.press(Key.OK)
    _goto(ctl, sub_label)
    ctl.press(Key.OK)


def test_root_menu_lists_only_installed_plugin_folders_plus_system(reg, ctx):
    # When no plugins are installed, home menu is ultra-compact: just System + Close menu
    assert [i.label for i in build_root(ctx).items] == ["System", "Close menu"]

    # Installing plugins gives each installed plugin its own dedicated top-level folder
    ctx.record_installed("sim_display", True)
    ctx.record_installed("osd_font", True)
    ctx.record_installed("analog_vrx", True)
    ctx.record_installed("osd_menu", True)  # menu itself is not duplicated as a folder
    labels = [i.label for i in build_root(ctx).items]
    assert labels == [
        "Sim Display",
        "OSD / Font Engine",
        "Analog VRX",
        "System",
        "Close menu",
    ]


def test_plugins_helper_and_never_installs(reg, ctx):
    from opendj.plugins.osd_menu.tree import plugin_page, plugins_menu

    pm = plugins_menu(ctx)
    names = {i.label for i in pm.items}
    assert "Sim Display" in names and "Native Video Output" in names
    sim_page = plugin_page(ctx, reg.get("sim_display"))
    page_labels = [i.label for i in sim_page.items]
    assert "Install it in the Companion" in page_labels and "Stop streaming" not in page_labels


def test_installed_plugin_folder_opens_directly_from_home_and_back_returns(reg, ctx):
    ctx.record_installed("sim_display", True)
    ctx.record_installed("analog_vrx", True)
    ctl = _ctl(reg, ctx)
    ctl.open()
    assert [r.label for r in ctl.view().rows] == [
        "Sim Display",
        "Analog VRX",
        "System",
        "Close menu",
    ]
    _goto(ctl, "Sim Display")
    ctl.press(Key.OK)
    assert ctl.view().title == "ROTORLINK › Sim Display"
    rows = {r.label: r for r in ctl.view().rows}
    assert rows["Link"].value == "not streaming"
    assert "Stream" in rows
    assert not rows["Stop streaming"].enabled and not rows["Recenter view"].enabled
    # Pressing BACK returns to the top-level folder list with Sim Display still selected
    ctl.press(Key.BACK)
    assert ctl.view().title == "ROTORLINK"
    assert ctl.nav.selected().label == "Sim Display"
    ctl.close()


def test_look_changes_are_saved_and_restyle(reg, ctx):
    events = []
    ctx.bus.subscribe(lambda e: events.append(e) if isinstance(e, StatusEvent) else None)
    ctl = _ctl(reg, ctx)
    ctl.open()
    _open_system(ctl, "Look")
    ctl.press(Key.RIGHT)                                      # Theme: next
    assert ctx.config.osd.theme == "daylight"
    saved = json.loads(ctx.paths.config_file.read_text(encoding="utf-8"))
    assert saved["osd"]["theme"] == "daylight"
    assert any(e.scope == "osd" and e.state == "style" for e in events)
    _goto(ctl, "Opacity")
    for _ in range(20):
        ctl.press(Key.LEFT)
    assert ctx.config.osd.opacity == 40                       # the menu's floor: still readable
    _goto(ctl, "Reset look")
    ctl.press(Key.OK)
    ctl.press(Key.OK)                                         # confirm
    assert ctx.config.osd.theme == "midnight" and ctx.config.osd.opacity == 92
    ctl.close()


def test_font_choice_appears_with_the_font_engine(reg, ctx):
    ctl = _ctl(reg, ctx)
    ctl.open()
    _open_system(ctl, "Look")
    font_row = [r for r in ctl.view().rows if r.label == "Font"][0]
    assert font_row.kind == "info" and font_row.value == "Stock"
    ctl.close()
    reg.install("osd_font")
    ctl.open()
    _open_system(ctl, "Look")
    font_row = [r for r in ctl.view().rows if r.label == "Font"][0]
    assert font_row.kind == "choice"
    ctl.close()


def test_profile_switch_and_save(reg, ctx):
    ctl = _ctl(reg, ctx)
    ctl.open()
    _open_system(ctl, "Profile")
    rows = ctl.view().rows
    assert rows[0].label == "Default" and rows[0].value == "✓"
    _goto(ctl, "Light (60 fps)")
    ctl.press(Key.OK)
    assert ctx.config.profile == "light" and ctx.config.stream.fps == 60
    _goto(ctl, "Save current as new")
    ctl.press(Key.OK)
    assert ctx.config.profile == "profile-1"
    assert [p.id for p in ctx.profiles.list()][-1] == "profile-1"
    ctl.close()


def test_stream_settings_apply_from_the_next_start(reg, ctx):
    ctl = _ctl(reg, ctx)
    ctl.open()
    _open_system(ctl, "Stream")
    ctl.press(Key.LEFT)                                       # 100 -> 90 fps
    assert ctx.config.stream.fps == 90
    _goto(ctl, "Bitrate")
    ctl.press(Key.RIGHT)
    assert ctx.config.stream.mbit == 45.0
    restart = [r for r in ctl.view().rows if r.label == "Restart stream"][0]
    assert not restart.enabled                                # nothing streaming
    ctl.close()


def test_close_menu_item_closes(reg, ctx):
    ctl = _ctl(reg, ctx)
    ctl.open()
    _goto(ctl, "Close menu")
    ctl.press(Key.OK)
    assert not ctl.is_open
    assert "menu" not in {layer.id for layer in ctx.overlay.layers()}


def test_about_page_never_raises(reg, ctx):
    ctl = _ctl(reg, ctx)
    ctl.open()
    _open_system(ctl, "About")
    rows = {r.label: r.value for r in ctl.view().rows}
    assert rows["Goggles"] == "not connected" and rows["Font"] == "ROTORLINK Stock"
    ctl.close()


# -- goggles buttons -> menu ------------------------------------------------------- #
def _events(t0, code, *values):
    from opendj.osd.input import InputEvent
    return [InputEvent("/dev/input/event0", 1, code, v, t0 + i * 0.1) for i, v in enumerate(values)]


def test_goggles_buttons_open_the_menu_only_while_streaming(reg, ctx, monkeypatch):
    plugin = reg.get("osd_menu")
    ctl = _ctl(reg, ctx)
    streaming = {"on": False}
    monkeypatch.setattr(reg.get("sim_display"), "shows_desktop", lambda: streaming["on"])
    for ev in _events(100.0, KEY_BACK, 1, 0, 1, 0):
        plugin._feed(ev)
    assert not ctl.is_open                                   # no picture: buttons are left alone
    streaming["on"] = True
    for ev in _events(200.0, KEY_BACK, 1, 0, 1, 0):
        plugin._feed(ev)
    assert ctl.is_open
    ctx.bus.subscribe(plugin._on_event)
    ctx.bus.status("stream", "stopped", "")
    assert not ctl.is_open                                   # stream gone: menu closes


def test_learned_keymap_is_reloaded(reg, ctx):
    plugin = reg.get("osd_menu")
    km = KeyMap()
    km.learn(Key.UP, 0x220)
    ctx.keymaps.save(km)
    plugin.reload_keymap(ctx)
    assert plugin.controller(ctx).gestures.keymap.key_for(0x220) == Key.UP


class _FakeProc:
    def __init__(self, lines):
        self.stdout = io.BytesIO("".join(lines).encode())
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.returncode = -9


def _reader(scripts, serial="SERIAL"):
    """A reader whose 'adb' replays scripted outputs, one per spawn (then empty ones)."""
    calls, got = [], []

    def popen(cmd, **_kw):
        calls.append(cmd)
        n = len(calls) - 1
        return _FakeProc(scripts[n] if n < len(scripts) else [])

    r = ButtonReader("adb", serial=lambda: serial, on_event=got.append, retry_s=0.01, popen=popen)
    return r, calls, got


def _until(cond, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


def test_button_reader_parses_events_read_only():
    r, calls, got = _reader([["add device 1: /dev/input/event0\n", "  name: \"gpio-keys\"\n",
                              "/dev/input/event0: 0001 009e 00000001\n",
                              "/dev/input/event0: 0000 0000 00000000\n",
                              "/dev/input/event0: 0001 009e 00000000\n"]])
    r.start()
    assert _until(lambda: len(calls) >= 2)                  # stream ended -> it retries
    r.stop()
    assert calls[0] == ["adb", "-s", "SERIAL", "shell", "-tt", "getevent"]
    assert [(e.code, e.value) for e in got] == [(KEY_BACK, 1), (KEY_BACK, 0)]
    assert all(c[-1] == "getevent" for c in calls)          # nothing but getevent is ever run


def test_button_reader_falls_back_without_pty_and_stops_if_getevent_is_missing():
    r, calls, _ = _reader([["error: target doesn't support PTY args -Tt\n"],
                           ["/system/bin/sh: getevent: inaccessible or not found\n"]])
    r.start()
    assert _until(lambda: not r.running)
    assert calls[0][-2] == "-tt" and calls[1] == getevent_command("adb", "SERIAL", pty=False)
    assert r.state == "unavailable" and "getevent" in r.detail
    assert len(calls) == 2                                  # gave up instead of hammering adb


def test_button_reader_waits_without_goggles():
    r = ButtonReader("adb", serial=lambda: None, on_event=lambda e: None, retry_s=0.01,
                     popen=lambda *a, **k: (_ for _ in ()).throw(AssertionError("spawned")))
    r.start()
    time.sleep(0.05)
    assert r.state == "waiting" and r.running
    r.stop()
    assert r.state == "stopped" and not r.running


# -- telemetry --------------------------------------------------------------------- #
def test_pong_gives_a_round_trip_time():
    s = Streamer("ffmpeg", opentrack_port=0)
    sent = _now_us() - 7000
    s._dispatch(ep.EP_PONG, struct.pack("<QQ", sent, 123))
    assert 6.5 <= s.stats.rtt_ms < 200
    assert s.telemetry()["rtt_ms"] == round(s.stats.rtt_ms, 1)
    s._dispatch(ep.EP_PONG, struct.pack("<QQ", _now_us() + 10_000_000, 0))   # nonsense: ignored
    assert s.stats.rtt_ms < 200
    s.pose.close()


def test_head_tracking_pause_stops_forwarding_only():
    s = Streamer("ffmpeg", opentrack_port=0)
    sent = []
    s.pose.forwarder.send = lambda *a: sent.append(a)
    s.pose.update(dict(yaw=1.0, pitch=0.0, roll=0.0))
    s.pose.forwarding = False
    s.pose.update(dict(yaw=2.0, pitch=0.0, roll=0.0))
    assert len(sent) == 1 and s.pose.count == 2
    s.pose.close()


def test_sim_display_telemetry_when_idle(reg, ctx):
    assert reg.telemetry() == {"streaming": False}


def test_readouts_runtime_draws_from_registry_telemetry(reg, ctx, monkeypatch):
    reg.install("osd_font")
    ctx.config.osd.readouts = True
    tel = {"streaming": True, "frames_sent": 0, "bytes_sent": 0, "rtt_ms": 9.0}
    monkeypatch.setattr(reg.get("sim_display"), "telemetry", lambda _ctx: dict(tel))
    reg.start("osd_font")
    try:
        r = reg.get("osd_font")._readouts
        r.tick(now_t=1.0)
        tel.update(frames_sent=100, bytes_sent=5_000_000)
        r.tick(now_t=2.0)
        assert LAYER in {layer.id for layer in ctx.overlay.layers()}
    finally:
        reg.stop("osd_font")
    assert LAYER not in {layer.id for layer in ctx.overlay.layers()}


def test_stop_streaming_item_needs_confirmation(reg, ctx, monkeypatch):
    ctx.record_installed("sim_display", True)
    sim = reg.get("sim_display")
    stopped = threading.Event()
    monkeypatch.setattr(sim, "is_running", lambda: not stopped.is_set())
    monkeypatch.setattr(sim, "stop", lambda _ctx: stopped.set())
    ctl = _ctl(reg, ctx)
    ctl.open()
    _goto(ctl, "Sim Display")
    ctl.press(Key.OK)
    _goto(ctl, "Stop streaming")
    ctl.press(Key.OK)
    assert not stopped.is_set() and "OK again" in ctl.view().hint
    ctl.press(Key.OK)
    assert stopped.is_set()
    ctl.close()


def test_buttons_module_never_runs_anything_but_getevent():
    src = open(buttons_mod.__file__, encoding="utf-8").read()
    for word in ("setprop", "service", "rm ", "push", "mount", "chmod", "sendevent"):
        assert word not in src.replace("service mode", ""), word


# -- the dashboard's menu and font routes ----------------------------------------- #
@pytest.fixture
def served(reg, ctx):
    import http.client
    from http.server import ThreadingHTTPServer

    from opendj.dashboard import server

    d = server.Dashboard(reg, ctx, ctx.bus)
    hosts = set()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server._handler_class(d, ctx.paths.web, hosts))
    port = httpd.server_address[1]
    hosts |= server.allowed_hosts("127.0.0.1", port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def req(method, path, own=True):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        headers = {server.REQUEST_HEADER: "1"} if (own and method == "POST") else {}
        conn.request(method, path, body=b"" if method == "POST" else None, headers=headers)
        r = conn.getresponse()
        body = r.read()
        conn.close()
        ctype = r.getheader("Content-Type")
        return r.status, (json.loads(body) if ctype == "application/json" else body)

    yield req
    httpd.shutdown()
    httpd.server_close()


def test_dashboard_menu_routes(served, reg, ctx):
    assert served("GET", "/api/menu") == (200, {"installed": False, "open": False, "view": None})
    assert served("POST", "/api/menu/open", own=False)[0] == 403      # cross-site guard holds
    assert served("POST", "/api/menu/open")[0] == 409                 # not installed
    reg.install("osd_menu")
    status, body = served("POST", "/api/menu/open")
    assert status == 200 and body["open"] and body["view"]["path"] == ["ROTORLINK"]
    status, png = served("GET", "/api/menu/layer.png")
    assert status == 200 and png.startswith(b"\x89PNG")
    _, body = served("POST", "/api/menu/down")
    assert body["view"]["cursor"] == 1
    assert served("POST", "/api/menu/sideways")[0] == 404
    _, body = served("POST", "/api/menu/close")
    assert not body["open"]
    assert served("GET", "/api/menu/layer.png")[0] == 404


def test_dashboard_font_routes(served, ctx):
    status, body = served("GET", "/api/fonts")
    assert status == 200 and body["current"] == "stock" and body["packs"][0]["id"] == "stock"
    assert served("POST", "/api/fonts/nope/select")[0] == 400
    assert served("POST", "/api/fonts/stock/select")[0] == 200



def test_dashboard_stream_routes_save_and_apply_live(served, reg, ctx, monkeypatch):
    status, body = served("GET", "/api/stream")
    assert status == 200 and not body["streaming"] and body["limits"]["mbit_max"] == 100
    _, body = served("POST", "/api/stream/bitrate/250")
    assert body["settings"]["mbit"] == 100 and ctx.config.stream.mbit == 100     # clamped
    assert "starts" in body["note"]                                             # nothing streams
    assert served("POST", "/api/stream/bitrate/fast")[0] == 400
    assert served("POST", "/api/stream/bitrate/nan")[0] == 400
    assert served("POST", "/api/stream/keyframe/0")[0] == 400
    assert served("POST", "/api/stream/keyframe/2.5")[0] == 400
    assert served("POST", "/api/stream/fps/60")[0] == 404                       # not a live setting
    assert served("POST", "/api/stream/bitrate/30", own=False)[0] == 403        # cross-site guard
    sim = reg.get("sim_display")
    asked = []
    monkeypatch.setattr(sim, "is_running", lambda: True)
    monkeypatch.setattr(sim, "request_live", lambda **v: asked.append(v) or True)
    _, body = served("POST", "/api/stream/keyframe/2")
    assert asked == [{"keyframe_s": 2}] and body["note"] == "✓ applying now"
    assert ctx.config.stream.keyframe_s == 2


def test_dashboard_pip_routes(served, reg, ctx):
    assert served("POST", "/api/pip/show")[0] == 409                            # not installed
    reg.install("pip")
    _, body = served("POST", "/api/pip/corner/top-right")
    assert body["pip"]["corner"] == "top-right" and ctx.config.pip.corner == "top-right"
    _, body = served("POST", "/api/pip/size/36")
    assert body["pip"]["size"] == 36
    assert served("POST", "/api/pip/size/37")[0] == 404
    assert served("POST", "/api/pip/corner/middle")[0] == 404
    _, body = served("POST", "/api/pip/hide")
    assert not body["pip"]["running"] and body["note"] == "✓ PiP off"


def test_example_font_pack_imports_and_is_current():
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    tool = root / "tools" / "make_example_fontpack.py"
    out = subprocess.run([sys.executable, str(tool), "--check"], capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr


def test_example_font_pack_loads(tmp_path):
    from pathlib import Path

    from opendj.osd.fonts import FontStore

    pack = Path(__file__).resolve().parents[2] / "docs" / "examples" / "fontpack-outline"
    info = FontStore(tmp_path).import_path(pack)
    assert info.ok and info.id == "opendj-outline"
    font = FontStore(tmp_path).load("opendj-outline")
    assert font.kind == "color" and font.has(ord("A")) and font.has(0xB0)


# -- live bitrate / key frame from the menu ---------------------------------------- #
class _FakeStreamer:
    def __init__(self):
        self.calls = []
        self.up = True

    def running(self):
        return self.up

    def reconfigure(self, **changes):
        self.calls.append(changes)
        return "seamless"


def test_menu_bitrate_applies_live_and_is_debounced(reg, ctx, monkeypatch):
    sim = reg.get("sim_display")
    fake = _FakeStreamer()
    monkeypatch.setattr(type(sim), "streamer", property(lambda self: fake))
    sim.live.delay = 0.35
    ctl = _ctl(reg, ctx)
    ctl.open()
    _open_system(ctl, "Stream")
    _goto(ctl, "Bitrate")
    for _ in range(3):                                        # 40 -> 55, in three steps
        ctl.press(Key.RIGHT)
    assert ctx.config.stream.mbit == 55.0                      # every step is saved
    assert "applying" in ctl.view().hint
    deadline = time.monotonic() + 3
    while not fake.calls and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.55)
    assert fake.calls == [{"mbit": 55.0}]                      # one encoder change, last value
    ctl.close()


def test_frame_rate_still_needs_a_restart_while_streaming(reg, ctx, monkeypatch):
    sim = reg.get("sim_display")
    fake = _FakeStreamer()
    monkeypatch.setattr(type(sim), "streamer", property(lambda self: fake))
    assert ctx.apply_stream(fps=60) == "Saved · restart the stream to apply"
    assert ctx.config.stream.fps == 60
    sim.live.cancel()
    assert fake.calls == []


def test_live_changes_are_only_saved_when_nothing_streams(reg, ctx):
    assert ctx.apply_stream(mbit=30) is None
    assert ctx.config.stream.mbit == 30.0
    assert not reg.get("sim_display").live.busy()


def test_profile_with_a_new_bitrate_applies_it_live(reg, ctx, monkeypatch):
    sim = reg.get("sim_display")
    fake = _FakeStreamer()
    monkeypatch.setattr(type(sim), "streamer", property(lambda self: fake))
    sim.live.delay = 0.05
    ctx.update_stream(mbit=25)
    prof = ctx.save_profile("low")
    ctx.update_stream(mbit=60)
    from opendj.plugins.osd_menu.tree import _restart_note
    changed = ctx.apply_profile(prof.id)
    assert changed == ["mbit"]
    assert _restart_note(ctx, changed) == "✓ applying now"
    deadline = time.monotonic() + 3
    while not fake.calls and time.monotonic() < deadline:
        time.sleep(0.02)
    assert fake.calls == [{"mbit": 25.0}]
