"""Developer-mode bring-up: the adb wait loop, the USB enable path, the adb wrapper."""
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from fake_adb import FakeAdb

from opendj.core.errors import DeviceNotFound, ServiceModeError, UnsupportedModel
from opendj.device import adb as adb_mod
from opendj.device import detect, duml, profiles, usb_link


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(detect, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda _s: None))


@pytest.fixture
def enable_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(usb_link, "enable_adb", lambda **kw: calls.append(kw) or "zv902")
    return calls


class ScriptedAdb(FakeAdb):
    """find_goggles() raises/returns the scripted outcomes in order (last one repeats)."""

    def __init__(self, outcomes):
        super().__init__()
        self.outcomes = list(outcomes)

    def find_goggles(self):
        out = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(out, BaseException):
            raise out
        return out


# -- ensure_developer_mode -------------------------------------------------- #
def test_already_up_sends_nothing_over_usb(enable_calls):
    adb = ScriptedAdb(["SER1"])
    assert detect.ensure_developer_mode(adb, log=lambda _m: None) is adb
    assert adb.serial == "SER1" and enable_calls == []


def test_two_goggles_is_refused_without_enabling_anything(enable_calls):
    adb = ScriptedAdb([profiles.TwoGoggles(["A", "B"])])
    with pytest.raises(profiles.TwoGoggles) as ei:
        detect.ensure_developer_mode(adb, log=lambda _m: None)
    assert ei.value.hint                                   # a typed OpendjError with a recovery hint
    assert enable_calls == []


def test_wait_loop_rides_out_transient_errors(enable_calls, no_sleep):
    # Before enable: not on adb. While adbd boots: empty getprop, a timeout. Then up.
    adb = ScriptedAdb([DeviceNotFound("no"), UnsupportedModel("empty getprop"),
                       subprocess.TimeoutExpired("adb", 10), "SER2"])
    assert detect.ensure_developer_mode(adb, log=lambda _m: None, timeout_s=5).serial == "SER2"
    assert len(enable_calls) == 1


def test_wait_loop_reports_a_persistent_wrong_model(enable_calls, no_sleep):
    adb = ScriptedAdb([DeviceNotFound("no"), UnsupportedModel("a phone")])
    with pytest.raises(UnsupportedModel):
        detect.ensure_developer_mode(adb, log=lambda _m: None, timeout_s=0.05)


def test_wait_loop_times_out_with_service_mode_error(enable_calls, no_sleep):
    adb = ScriptedAdb([DeviceNotFound("no")])
    with pytest.raises(ServiceModeError):
        detect.ensure_developer_mode(adb, log=lambda _m: None, timeout_s=0.05)


# -- usb_link.enable_adb against a fake pyusb ------------------------------- #
class FakeUsbDevice:
    iProduct = 1
    iSerialNumber = 0

    def __init__(self, dead_eps=(), reply=b""):
        self.dead = set(dead_eps)
        self.reply = reply
        self.writes = []

    def get_active_configuration(self):
        return []

    def set_configuration(self):
        pass

    def is_kernel_driver_active(self, _iface):
        return False

    def write(self, ep, data, timeout=0):
        if ep in self.dead:
            raise OSError("[Errno 2] Entity not found")
        self.writes.append((ep, bytes(data)))

    def read(self, _ep, _n, timeout=0):
        if self.reply:
            r, self.reply = self.reply, b""
            return r
        raise OSError("timeout")


def _fake_usb(monkeypatch, dev, name=None, find_exc=None):
    def find(**_kw):
        if find_exc is not None:
            raise find_exc
        return [dev] if _kw.get("find_all") else dev

    usb = SimpleNamespace(core=SimpleNamespace(find=find),
                          util=SimpleNamespace(get_string=lambda _d, _i: name,
                                               dispose_resources=lambda _d: None))
    monkeypatch.setattr(usb_link, "_usb", lambda: usb)


def test_enable_falls_back_to_the_documented_second_interface(monkeypatch):
    dev = FakeUsbDevice(dead_eps={0x04})                   # iface 4 endpoint is not there
    _fake_usb(monkeypatch, dev, name="Goggles3-ABC")
    assert usb_link.enable_adb(settle_s=0, log=lambda _m: None) == "zv902"
    assert {ep for ep, _ in dev.writes} == {0x01}
    assert (0x01, duml.adb_enable_pkt(0x2711)) in dev.writes


def test_enable_refuses_when_no_interface_accepts_packets(monkeypatch):
    dev = FakeUsbDevice(dead_eps={0x04, 0x01})
    _fake_usb(monkeypatch, dev, name="Goggles3-ABC")
    with pytest.raises(ServiceModeError):
        usb_link.enable_adb(settle_s=0, log=lambda _m: None)
    assert dev.writes == []


def test_enable_surfaces_permission_denial_when_fallback_pipe_is_silent(monkeypatch):
    class PermDeniedIface4(FakeUsbDevice):
        def write(self, ep, data, timeout=0):
            if ep == 0x04:
                err = OSError(13, "Access denied (insufficient permissions)")
                err.errno = 13
                raise err
            return super().write(ep, data, timeout=timeout)

    dev = PermDeniedIface4(reply=b"")
    _fake_usb(monkeypatch, dev, name="Goggles3-ABC")
    with pytest.raises(ServiceModeError) as ei:
        usb_link.enable_adb(settle_s=0, log=lambda _m: None)
    assert "interface 4" in str(ei.value).lower()
    assert ei.value.hint
    assert (0x01, duml.adb_enable_pkt(0x2711)) not in dev.writes


def test_identity_of_another_model_gets_nothing_but_the_identity_request(monkeypatch):
    dev = FakeUsbDevice(reply=b'<dji id="e3t_zv900" formal="01.00.0100"></dji>')
    _fake_usb(monkeypatch, dev, name=None)                 # unclassified by name
    with pytest.raises(UnsupportedModel):
        usb_link.enable_adb(settle_s=0, log=lambda _m: None)
    assert dev.writes == [(0x04, duml.identity_pkt())]     # safety rule 1


def test_unclassified_usb_device_with_no_identity_reply_is_refused(monkeypatch):
    dev = FakeUsbDevice(reply=b"")                         # no identity reply
    _fake_usb(monkeypatch, dev, name=None)
    with pytest.raises(UnsupportedModel):
        usb_link.enable_adb(settle_s=0, log=lambda _m: None)
    assert dev.writes == [(0x04, duml.identity_pkt())]     # never sent handshake or enable


def test_device_that_identifies_as_goggles3_is_enabled(monkeypatch):
    dev = FakeUsbDevice(reply=b'<dji id="e3t_zv902" formal="01.00.1600"></dji>')
    _fake_usb(monkeypatch, dev, name=None)                 # identified by its reply alone
    assert usb_link.enable_adb(settle_s=0, log=lambda _m: None) == "zv902"
    assert (0x04, duml.adb_enable_pkt(0x2711)) in dev.writes


def test_two_goggles_on_usb_are_refused_before_any_packet(monkeypatch):
    d1, d2 = FakeUsbDevice(), FakeUsbDevice()
    usb = SimpleNamespace(core=SimpleNamespace(find=lambda **_kw: [d1, d2]),
                          util=SimpleNamespace(get_string=lambda _d, _i: "Goggles3-X",
                                               dispose_resources=lambda _d: None))
    monkeypatch.setattr(usb_link, "_usb", lambda: usb)
    with pytest.raises(profiles.TwoGoggles):
        usb_link.enable_adb(settle_s=0, log=lambda _m: None)
    assert d1.writes == [] and d2.writes == []


def test_missing_libusb_backend_reads_as_usb_unavailable(monkeypatch):
    NoBackendError = type("NoBackendError", (Exception,), {})
    _fake_usb(monkeypatch, None, find_exc=NoBackendError("No backend available"))
    with pytest.raises(ServiceModeError):
        usb_link.probe()


# -- the adb wrapper -------------------------------------------------------- #
def test_adb_output_decoding_never_raises():
    # Bytes that are not valid UTF-8 (and undefined in cp1252) must not crash a call.
    a = adb_mod.Adb(sys.executable)
    out = a._run(["-c", "import sys; sys.stdout.buffer.write(b'\\x81\\xff ok')"], targeted=False)
    assert out.stdout.endswith(" ok")


def test_adb_server_is_started_once_per_process(monkeypatch):
    monkeypatch.setattr(adb_mod, "_SERVER_STARTED", set())
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        assert kw.get("encoding") == "utf-8" and kw.get("errors") == "replace"
        return subprocess.CompletedProcess(cmd, 0, "", "")

    adb_mod.Adb("adb", runner=runner).start_server()
    adb_mod.Adb("adb", runner=runner).start_server()
    assert calls == [["adb", "start-server"]]


def test_adb_push_falls_back_to_shell_on_permission_denied(tmp_path):
    src = tmp_path / "natartos_watchdog.sh"
    payload = b"#!/system/bin/sh\necho ok\n\x00\xff"
    src.write_bytes(payload)
    calls = []

    def runner(cmd, **kw):
        calls.append((cmd, kw.get("input")))
        if "push" in cmd:
            return subprocess.CompletedProcess(
                cmd, 1, "",
                "adb: error: stat failed when trying to push to /data/local/tmp/x: Permission denied",
            )
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    adb_mod.Adb("adb", serial="SER1", runner=runner).push(src, "/data/local/tmp/x")
    assert len(calls) == 2
    assert calls[0][0] == ["adb", "-s", "SER1", "push", str(src), "/data/local/tmp/x"]
    assert calls[1][0] == ["adb", "-s", "SER1", "shell", "-T", "cat > /data/local/tmp/x"]
    assert calls[1][1] == payload


def test_goggles_in_rotorlink_usb_mode_get_no_duml(monkeypatch):
    # USB mode keeps the name and VID/PID; the enable would reconfigure USB and end the mode
    def iface(n, cls, sub, proto):
        return SimpleNamespace(bInterfaceNumber=n, bInterfaceClass=cls,
                               bInterfaceSubClass=sub, bInterfaceProtocol=proto)

    class UsbModeGoggles(FakeUsbDevice):
        def get_active_configuration(self):
            return [iface(0, 0xFF, 0x54, 1), iface(1, 0xFF, 0x54, 2), iface(2, 0x08, 0x06, 0x50),
                    *(iface(n, 0xFF, 0x43, 1) for n in range(3, 8)),
                    iface(8, 0xFF, 0x42, 0x01), iface(9, 0xFF, 0x54, 3)]

    dev = UsbModeGoggles(reply=b'<dji id="e3t_zv902" formal="01.00.1600"></dji>')
    _fake_usb(monkeypatch, dev, name="Goggles3-ABC")
    with pytest.raises(ServiceModeError, match="USB mode"):
        usb_link.enable_adb(settle_s=0, log=lambda _m: None)
    assert dev.writes == []
