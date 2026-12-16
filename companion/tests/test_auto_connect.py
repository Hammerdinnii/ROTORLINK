"""Auto-connect (start the mods, and the Sim Display stream, on plug-in) and the
dashboard's startup endpoints."""
from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from fake_adb import FakeAdb

from opendj.core.config import AppContext
from opendj.core.events import EventBus
from opendj.dashboard import server
from opendj.device.auto_connect import AutoConnectController
from opendj.device.detect import DeviceState
from opendj.platform import rld
from opendj.plugins import build_registry
from opendj.plugins.context import PluginContext

WEB = Path(server.__file__).resolve().parent / "web"


@pytest.fixture(autouse=True)
def instant_waits(monkeypatch):
    monkeypatch.setattr(rld, "timing", {k: 0.0 for k in rld.timing})


def _connected(serial="FAKEZV902"):
    return DeviceState(present=True, transport="adb", model_code="zv902",
                       model_name="DJI Goggles 3", product="e3t_zv902",
                       firmware_version="01.00.1600", firmware_confidence="verified",
                       selinux="enforcing", adb_ready=True, supported=True, serial=serial)


def _disconnected():
    return DeviceState(present=False)


def _env(tmp_path, monkeypatch, adb=None):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path))
    ctx_app = AppContext.build()
    bus = EventBus()
    pctx = PluginContext(ctx_app.config, ctx_app.paths, bus)
    reg = build_registry(pctx)
    if adb is not None:
        monkeypatch.setattr(pctx, "open_goggles", lambda log=None, state=None: adb)
        monkeypatch.setattr(pctx, "adb_for", lambda _st: adb)
        monkeypatch.setattr(pctx, "detect", lambda max_age=0: _connected())
    return ctx_app, bus, pctx, reg


class _FakeStreamer:
    started = []

    def __init__(self, ffmpeg, **kw):
        self.kw = kw
        self._on = False

    def start(self):
        self._on = True
        _FakeStreamer.started.append(self.kw)

    def stop(self):
        self._on = False

    def running(self):
        return self._on


def _rld_starts(adb):
    return [c for c in adb.cmds if "rld start --detach" in c]


def test_auto_connect_is_off_by_default(tmp_path, monkeypatch):
    adb = FakeAdb()
    adb.rld_installed = True
    _ctx, bus, pctx, reg = _env(tmp_path, monkeypatch, adb)
    ac = AutoConnectController(reg, pctx, bus)
    assert ac.on_state(_connected(), async_run=False) is False
    assert not _rld_starts(adb) and not adb.session_running


def test_auto_rearm_starts_the_mods_once_per_plug_in(tmp_path, monkeypatch):
    adb = FakeAdb()
    adb.rld_installed = True
    ctx_app, bus, pctx, reg = _env(tmp_path, monkeypatch, adb)
    ctx_app.config.accepted_risk = True
    pctx.update_startup(auto_rearm=True)
    ac = AutoConnectController(reg, pctx, bus)

    assert ac.on_state(_connected(), async_run=False) is True
    assert adb.session_running and len(_rld_starts(adb)) == 1
    assert all(c.startswith("runcon u:r:dji_services:s0 ") for c in _rld_starts(adb))
    assert not any("remount" in c for c in adb.cmds)

    # stopped while still plugged in: not started again behind the pilot's back
    reg.session_stop()
    assert not adb.session_running
    assert ac.on_state(_connected(), async_run=False) is False
    assert not adb.session_running

    # unplug and plug in again: starts once more
    ac.on_state(_disconnected(), async_run=False)
    assert ac.on_state(_connected(), async_run=False) is True
    assert adb.session_running and len(_rld_starts(adb)) == 2


def test_auto_rearm_leaves_a_running_session_and_the_kill_switch_alone(tmp_path, monkeypatch):
    adb = FakeAdb()
    adb.rld_installed = adb.session_running = adb.healthy = True
    adb.ui_pid = 4242
    ctx_app, bus, pctx, reg = _env(tmp_path, monkeypatch, adb)
    ctx_app.config.accepted_risk = True
    pctx.update_startup(auto_rearm=True)
    assert AutoConnectController(reg, pctx, bus).on_state(_connected(), async_run=False) is True
    assert not _rld_starts(adb) and not any(" stop" in c for c in adb.cmds)

    adb2 = FakeAdb()
    adb2.rld_installed = adb2.disabled = True
    ctx_app, bus, pctx, reg = _env(tmp_path / "b", monkeypatch, adb2)
    ctx_app.config.accepted_risk = True
    pctx.update_startup(auto_rearm=True)
    assert AutoConnectController(reg, pctx, bus).on_state(_connected(), async_run=False) is True
    assert not _rld_starts(adb2) and not adb2.session_running


def test_auto_connect_never_installs_onto_goggles_without_rotorlink(tmp_path, monkeypatch):
    fresh = FakeAdb()                                   # no rld on the goggles
    ctx_app, bus, pctx, reg = _env(tmp_path, monkeypatch, fresh)
    ctx_app.config.accepted_risk = True
    pctx.update_startup(auto_rearm=True)
    ac = AutoConnectController(reg, pctx, bus)
    assert ac.on_state(_connected(), async_run=False) is True
    assert fresh.files == {} and fresh.enforcing is True and not _rld_starts(fresh)
    assert ac.on_state(_connected(), async_run=False) is False      # latched: no retry storm


def test_auto_connect_needs_the_risk_accepted(tmp_path, monkeypatch):
    adb = FakeAdb()
    adb.rld_installed = True
    ctx_app, bus, pctx, reg = _env(tmp_path, monkeypatch, adb)
    pctx.update_startup(auto_rearm=True)
    ctx_app.config.accepted_risk = False
    assert AutoConnectController(reg, pctx, bus).on_state(_connected(), async_run=False) is False
    assert not adb.cmds


def test_auto_stream_starts_the_usb_stream_when_the_goggles_have_pcdisplay(tmp_path, monkeypatch):
    from opendj.plugins.sim_display import plugin as plugin_mod

    _FakeStreamer.started = []
    monkeypatch.setattr(plugin_mod, "Streamer", _FakeStreamer)
    monkeypatch.setattr(plugin_mod.enc, "find_ffmpeg", lambda *_a: "ffmpeg")
    adb = FakeAdb()
    adb.rld_installed = True
    ctx_app, bus, pctx, reg = _env(tmp_path, monkeypatch, adb)
    ctx_app.config.accepted_risk = True
    pctx.update_startup(auto_stream=True)
    assert ctx_app.config.auto_rearm is True

    assert AutoConnectController(reg, pctx, bus).on_state(_connected(), async_run=False) is True
    assert adb.session_running and reg.get("sim_display").is_running()
    assert _FakeStreamer.started[-1]["transport"] == "usb"
    reg.stop("sim_display")

    adb2 = FakeAdb()
    adb2.rld_installed = True
    adb2.mods = [("core.display", "0.5.0", "core")]     # no PC Display mod: no stream
    ctx_app, bus, pctx, reg = _env(tmp_path / "b", monkeypatch, adb2)
    ctx_app.config.accepted_risk = True
    pctx.update_startup(auto_stream=True)
    _FakeStreamer.started = []
    assert AutoConnectController(reg, pctx, bus).on_state(_connected(), async_run=False) is True
    assert adb2.session_running and not _FakeStreamer.started


def test_dashboard_startup_endpoints_and_csrf_guard(tmp_path, monkeypatch):
    ctx_app, bus, pctx, reg = _env(tmp_path, monkeypatch)
    monkeypatch.setattr(pctx, "detect", lambda max_age=0: _disconnected())

    d = server.Dashboard(reg, pctx, bus)
    hosts = set()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server._handler_class(d, WEB, hosts))
    port = httpd.server_address[1]
    hosts |= server.allowed_hosts("127.0.0.1", port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/startup")
        r = conn.getresponse()
        st = json.loads(r.read())
        assert r.status == 200 and st["auto_rearm"] is False
        assert st["rotorlink"] is None and st["boot"] is None and st["handed_off"] is False
        conn.close()

        # Cross-site POST without X-OPENDJ-Request is refused:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/api/startup", body=b'{"auto_rearm": true}')
        assert conn.getresponse().status == 403
        conn.close()

        # Legitimate dashboard POST updates config.json:
        body = json.dumps({"auto_rearm": True, "auto_stream": True}).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/api/startup", body=body, headers={
            "Origin": f"http://127.0.0.1:{port}",
            server.REQUEST_HEADER: "1",
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
        })
        r = conn.getresponse()
        updated = json.loads(r.read())
        conn.close()
        assert r.status == 200
        assert updated["auto_rearm"] is True and updated["auto_stream"] is True
        assert AppContext.build().config.auto_stream is True
    finally:
        httpd.shutdown()
        httpd.server_close()
