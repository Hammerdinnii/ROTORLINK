"""Tests for the Sparrow2 5.8 GHz probe, its RF firewall, Goggles N3 support, and dashboard routes."""
from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_adb import FakeAdb

from opendj.__main__ import main
from opendj.core.events import EventBus
from opendj.dashboard import server as dash_server
from opendj.device import detect, firmware, profiles, sparrow2, usb_link
from opendj.device.detect import DeviceState
from opendj.plugins import context as context_mod


def test_goggles_n3_profile_and_firmware_isolation():
    p_n3 = profiles.lookup("e3t_zv300")
    assert p_n3.supported is True
    assert p_n3.name == "DJI Goggles N3"
    # Goggles 3 DUML 0x07/0x64 service-mode packet must NEVER be enabled for N3
    assert p_n3.service_mode_allowed is False
    dec = usb_link.decide("GogglesN3-123", {}, "zv300")
    assert dec.send_enable is False

    # Goggles 3 01.00.1400 physical kernel address (0x017B6648) must NEVER be returned for N3!
    g3_fw = firmware.classify("01.00.1400", product="e3t_zv902")
    n3_same_ver = firmware.classify("01.00.1400", product="e3t_zv300")
    n3_0900 = firmware.classify("01.00.0900", product="e3t_zv300")
    assert g3_fw.known_address == 0x017B6648 and g3_fw.in_table is True
    assert n3_same_ver.known_address is None and n3_same_ver.in_table is False
    assert firmware.is_supported(n3_0900, product="e3t_zv300") is True
    assert firmware.is_supported(n3_0900, product="e3t_zv902") is False


def test_detect_finds_goggles_n3_over_adb(monkeypatch):
    fake = FakeAdb(serial="N3SER01", product="e3t_zv300", fw="01.00.0900")
    fake.enforcing = False
    monkeypatch.setattr(detect, "find_adb", lambda _p=None: "fake-adb")
    monkeypatch.setattr(detect, "Adb", lambda _exe, serial=None: fake)

    st = detect.detect()
    assert st.present is True and st.adb_ready is True and st.supported is True
    assert st.model_code == "zv300" and st.model_name == "DJI Goggles N3"
    assert st.product == "e3t_zv300" and st.firmware_version == "01.00.0900"
    assert st.selinux == "permissive"


def test_sparrow2_txdfe_firewall_probe_and_die_rescue():
    # 1. Receive-only RF firewall blocks any transmit flag, out-of-band tune, or invalid rate
    with pytest.raises(sparrow2.Sparrow2SafetyError, match="Transmit"):
        sparrow2.assert_receive_only_command(5800, 15_360_000, tx_enable=True)
    with pytest.raises(sparrow2.Sparrow2SafetyError, match="outside Sparrow2 Band 4"):
        sparrow2.assert_receive_only_command(5362, 15_360_000)  # L1 is below 5470.5 MHz
    with pytest.raises(sparrow2.Sparrow2SafetyError, match="sample rate"):
        sparrow2.assert_receive_only_command(5800, 2_000_000)

    # Valid Band 4 channels pass
    sparrow2.assert_receive_only_command(5658, 15_360_000)
    sparrow2.assert_receive_only_command(5805, 30_720_000)
    sparrow2.assert_receive_only_command(5917, 61_440_000)

    # Hook safety verifier rejects transmit-enable markers and bad hashes
    with pytest.raises(sparrow2.Sparrow2SafetyError):
        sparrow2.verify_hook_image_safety(b"HOOK_WITH_TXDFE_ENABLE_FLAG")
    digest = sparrow2.verify_hook_image_safety(b"CLEAN_VOLATILE_RX_ONLY_HOOK")
    assert len(digest) == 64

    # 2. Read-only Sparrow2 probe parses USB 3.0 SuperSpeed runtime & BootROM rescue states
    class RadioAdb:
        def __init__(self, vid="2ca3", pid="1020", speed="5000", if10=True):
            self.vid, self.pid, self.speed, self.if10 = vid, pid, speed, if10
            self.cmds = []

        def shell(self, cmd: str, check: bool = False, timeout: int = 60) -> str:
            self.cmds.append(cmd)
            if "ro.product.device" in cmd:
                return "e3t_zv902"
            if "/sys/bus/usb/devices/*/idVendor" in cmd:
                return (
                    f"/sys/bus/usb/devices/2-1/idVendor:{self.vid}\n"
                    f"/sys/bus/usb/devices/2-1/idProduct:{self.pid}\n"
                    f"/sys/bus/usb/devices/2-1/speed:{self.speed}\n"
                )
            if ":1.10" in cmd:
                return "/sys/bus/usb/devices/2-1:1.10" if self.if10 else ""
            if "/dev/ttyS1" in cmd or "/dev/bus/usb" in cmd:
                return "yes"
            if "opendj_sdr_status.json" in cmd:
                return json.dumps({
                    "mode": "analog",
                    "freq_mhz": 5805,
                    "sample_rate_hz": 30720000,
                    "signal_dbm": -38.0,
                })
            return ""

    radb = RadioAdb()
    rep = sparrow2.probe_sparrow2(radb)
    assert rep.die_state == "runtime"
    assert rep.usb_speed_mbps == 5000
    assert rep.bulk_iface10_present is True and rep.ready_for_iq is True
    assert rep.sdr_active is True and rep.freq_mhz == 5805 and rep.signal_dbm == -38.0

    # BootROM rescue triggers volatile USB re-bind without touching flash
    bootrom_adb = RadioAdb(vid="2ca3", pid="0040", speed="480", if10=False)
    res = sparrow2.rescue_sparrow2_die(bootrom_adb, allow_reset=True)
    assert res["before_state"] == "bootrom"
    assert res["action_taken"] == "volatile_usb_rebind"
    assert any("/sys/bus/usb/drivers/usb/unbind" in c for c in bootrom_adb.cmds)


def test_analog_probe_cli_and_dashboard_routes(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(context_mod, "detect", lambda *a, **k: DeviceState(present=False))
    assert main(["analog", "channels"]) == 0
    assert "A4:5805" in capsys.readouterr().out

    assert main(["analog", "status", "--json"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["installed"] is False and st["data"]["mod"] == "analog"
    assert "goggles not connected" in st["detail"]

    # Verify new /api/backups and /api/sparrow2 web dashboard endpoints
    web = Path(dash_server.__file__).resolve().parent / "web"
    reg = SimpleNamespace(
        busy=False, current_op=None,
        backup_list=lambda: [{"id": "20261207-zv902", "partition_count": 3}],
        statuses=lambda: {},
    )
    pctx = SimpleNamespace(detect=lambda: DeviceState(), paths=SimpleNamespace(web=web))
    d = dash_server.Dashboard(reg, pctx, EventBus())
    hosts = set()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), dash_server._handler_class(d, web, hosts))
    port = httpd.server_address[1]
    hosts |= dash_server.allowed_hosts("127.0.0.1", port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/backups")
        r1 = conn.getresponse()
        b1 = json.loads(r1.read())
        assert r1.status == 200 and b1["count"] == 1

        conn.request("GET", "/api/sparrow2")
        r2 = conn.getresponse()
        b2 = json.loads(r2.read())
        assert r2.status == 200 and b2["die_state"] == "not_visible"
        conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
