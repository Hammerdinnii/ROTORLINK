"""``rotorlink app``, ``status``, ``start``/``stop``/``restart``, ``boot``, ``config`` and ``logs``."""
from __future__ import annotations

import json
import time

import pytest
from fake_adb import RLD, RUNCON, FakeAdb

from opendj.__main__ import build_parser, main
from opendj.device.detect import DeviceState
from opendj.platform import rld, webapp
from opendj.plugins import context as context_mod


@pytest.fixture
def goggles(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path))
    monkeypatch.setattr(rld, "timing", {k: 0.0 for k in rld.timing})
    adb = FakeAdb()
    dev = DeviceState(present=True, transport="adb", serial=adb.serial, product=adb.product,
                      model_name="DJI Goggles 3", supported=True, adb_ready=True,
                      firmware_version="01.00.1600", firmware_confidence="verified",
                      selinux="enforcing", adb_available=True, usb_available=True)
    monkeypatch.setattr(context_mod, "detect", lambda *a, **k: dev)
    monkeypatch.setattr(context_mod.PluginContext, "open_goggles", lambda self, log=None, state=None: adb)
    monkeypatch.setattr(context_mod.PluginContext, "adb_for", lambda self, st: adb)
    return adb


def test_status_says_how_to_install_without_rotorlink(goggles, capsys):
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "not installed" in out and "rotorlink app" in out
    assert main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["rotorlink"] is None


def test_status_start_stop_and_restart(goggles, capsys):
    goggles.rld_installed = True
    assert main(["status", "--json"]) == 0
    st = json.loads(capsys.readouterr().out)["rotorlink"]
    assert st["session"] == "stopped" and st["boot"] == "off"

    assert main(["start"]) == 0
    assert "session healthy" in capsys.readouterr().out
    assert f"{RUNCON}{RLD} start --detach 2>&1" in goggles.cmds and goggles.session_running
    assert main(["restart"]) == 0
    assert "echo host > '/data/rotorlink/run/reload.req'" in goggles.cmds
    assert main(["stop"]) == 0
    assert not goggles.session_running
    capsys.readouterr()

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "ROTORLINK 0.5.0: pcdisplay" in out and "pcdisplay" in out


def test_start_failure_is_a_clean_error(goggles, capsys):
    goggles.rld_installed = goggles.start_fails = True
    assert main(["start"]) == 1
    out = capsys.readouterr().out
    assert "ERROR:" in out and "suspect: pcdisplay" in out and "Traceback" not in out


def test_boot_modes(goggles, capsys):
    goggles.rld_installed = True
    assert main(["boot", "on"]) == 0 and goggles.armed
    assert main(["boot", "never"]) == 0 and goggles.disabled
    assert main(["boot", "off"]) == 0 and not goggles.armed and not goggles.disabled
    capsys.readouterr()
    assert main(["boot", "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["boot"] == "off"


def test_config_and_logs(goggles, capsys):
    goggles.rld_installed = True
    assert main(["config", "pcdisplay", "name=desk pc"]) == 0
    assert "name = desk pc" in capsys.readouterr().out
    assert main(["config", "pcdisplay", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["config"] == {"name": "desk pc"}
    assert main(["config", "pcdisplay", "oops"]) == 2
    assert main(["logs", "-n", "1"]) == 0
    assert "boot start off" in capsys.readouterr().out


def test_platform_commands_need_rotorlink(goggles, capsys):
    for argv in (["start"], ["stop"], ["logs"], ["config", "pcdisplay"], ["boot", "on"]):
        assert main(argv) == 1, argv
        assert "not installed" in capsys.readouterr().out


def test_app_serves_and_offers_to_stop_adb(monkeypatch, capsys):
    served, killed, opened = [], [], []
    monkeypatch.setattr(webapp, "serve", lambda port=webapp.DEFAULT_PORT, root=None: (
        served.append(port) or webapp.Launch("http://127.0.0.1:47391/ROTORLINK/", True, True)))
    monkeypatch.setattr(webapp, "stop", lambda: served.append("stopped"))
    monkeypatch.setattr(webapp, "open_browser", lambda url: opened.append(url) or True)
    monkeypatch.setattr("opendj.device.adb.find_adb", lambda *_a: "adb")
    monkeypatch.setattr("opendj.device.adb.Adb.kill_server", lambda self: killed.append(True))

    def interrupt(_s):
        raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", interrupt)
    assert main(["app", "--no-browser", "--kill-adb"]) == 0
    out = capsys.readouterr().out
    assert "http://127.0.0.1:47391/ROTORLINK/" in out and "adb kill-server" in out
    assert served == [webapp.DEFAULT_PORT, "stopped"] and killed == [True] and opened == []

    killed.clear()
    assert main(["app", "--keep-adb", "--port", "0"]) == 0
    assert served[-2] == 0 and not killed and opened == ["http://127.0.0.1:47391/ROTORLINK/"]


def test_app_without_a_build_says_how_to_make_one(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(webapp, "candidates", lambda: [tmp_path / "none"])
    monkeypatch.setattr(webapp, "serving_elsewhere", lambda port=0, timeout=1.0: None)
    webapp.stop()
    assert main(["app", "--no-browser"]) == 1
    assert webapp.BUILD_COMMAND in capsys.readouterr().out


def test_parser_names_the_documented_commands():
    p = build_parser()
    assert p.parse_args(["app"]).kill_adb is None
    assert p.parse_args(["legacy", "clean", "--yes"]).yes is True
    assert p.parse_args(["legacy", "clean"]).yes is False
    for gone in (["fly"], ["headtrack"], ["fonts", "sync"], ["menu", "gesture", "on"]):
        with pytest.raises(SystemExit):
            p.parse_args(gone)
