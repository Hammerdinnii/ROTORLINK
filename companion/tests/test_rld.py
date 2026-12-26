"""The goggles client: read-only status and log over the shell, and the session, settings and
start-at-power-on requests over the control link (no install or uninstall from the Companion)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fake_adb import LINK, RLD, FakeAdb

from opendj.platform import link, rld

STATUS_CMD = f"if [ -x '{RLD}' ]; then {RLD} status 2>&1; else echo RL_NO_RLD; fi"


@pytest.fixture(autouse=True)
def instant(monkeypatch):
    monkeypatch.setattr(rld, "timing", {k: 0.0 for k in rld.timing})


def installed(**kw) -> FakeAdb:
    adb = FakeAdb()
    adb.rld_installed = True
    for k, v in kw.items():
        setattr(adb, k, v)
    return adb


# -- status ------------------------------------------------------------------
def test_status_is_none_without_rld_and_one_round_trip():
    adb = FakeAdb()
    assert rld.status(adb) is None
    assert adb.cmds == [STATUS_CMD]
    with pytest.raises(rld.NotInstalled):
        rld.require_status(adb)


def test_status_parses_rld_and_derives_the_session():
    adb = installed(armed=True)
    s = rld.status(adb)
    assert s.installed and s.version == "0.5.0" and s.boot_mode == "on"
    assert s.mod_ids == ["pcdisplay"] and s.has_mod("core.display") and s.mod_version("pcdisplay") == "1.0.0"
    assert s.session_state == "stopped" and not s.healthy and s.ui_pid is None
    assert s.summary() == ("ROTORLINK 0.5.0: pcdisplay; session stopped; start at power-on on")

    adb.session_running, adb.healthy, adb.ui_pid = True, False, 1234
    s = rld.status(adb)
    assert s.session_state == "starting" and s.ui_pid == 1234
    adb.healthy = True
    assert rld.status(adb).session_state == "healthy"
    adb.disabled = True
    assert rld.status(adb).boot_mode == "never"
    assert rld.status(adb).as_dict()["summary"].endswith("start at power-on never")


def test_suspect_comes_from_the_last_crash():
    base = "rld: 0.6.0\ninstalled: yes\nlast_crash: "
    assert rld.RldStatus.from_text(base + "x; suspect=analog; sig 6").suspect == "analog"
    assert rld.RldStatus.from_text(base + "x; suspect=unknown").suspect is None
    assert rld.RldStatus.from_text(base + "-").suspect is None


def test_every_status_line_read_is_one_rld_prints():
    src = Path(__file__).resolve().parents[2] / "device/runtime/rld/rld.c"
    if not src.is_file():
        pytest.skip("no device sources in this checkout")
    printed = set(re.findall(r'printf\("([a-z_]+):', src.read_text(encoding="utf-8")))
    code = Path(rld.__file__).read_text(encoding="utf-8")
    body = code[code.index("def from_text"):code.index("def from_json")]
    read = set(re.findall(r'(?:text|flag|v\.get)\("([a-z_]+)"', body))
    assert {"installed", "mods", "session", "last_crash"} <= read <= printed
    session = re.search(r'printf\("(session: %s, [^"]*)\\n"', src.read_text(encoding="utf-8")).group(1)
    assert session == "session: %s, rld %d (%s), ui %d, %s, dir %s"


def test_an_older_version_is_read_but_not_driven():
    adb = installed(old_rld=True, session_running=True, healthy=True, ui_pid=7)
    s = rld.status(adb)
    assert s.outdated and s.healthy and s.ui_pid == 7 and s.mod_ids == ["pcdisplay"]
    assert s.summary().endswith("update it with the ROTORLINK app")
    assert rld.log(adb) == "2026-01-01T00:00:00 rld: boot start off"
    for fn in (rld.start, rld.stop, rld.restart):
        with pytest.raises(rld.RldError, match="can only read") as e:
            fn(adb)
        assert "ROTORLINK app" in e.value.hint
    assert not adb.requests and adb.enforcing


class _Out:
    def __init__(self, out):
        self.out, self.cmds = out, []

    def shell(self, cmd, timeout=60):
        self.cmds.append(cmd)
        return self.out


def test_status_without_an_answer_is_an_error():
    for out in ("segfault\n", "{not json\n", '{"ok": false, "error": "index broken"}\n', ""):
        with pytest.raises(rld.RldError, match="no answer"):
            rld.status(_Out(out))


# -- SELinux ----------------------------------------------------------------
def test_selinux_mode_reads_a_denial_as_enforcing():
    assert rld.selinux_mode(_Out("Permissive")) == "Permissive"
    assert rld.selinux_mode(_Out("1")) == "Enforcing"
    assert rld.selinux_mode(_Out("getenforce: Permission denied")) == "Enforcing"
    probe = _Out("weird")
    assert rld.selinux_mode(probe) == "unknown" and len(probe.cmds) == 3


def test_devmem_script_tries_every_matrix_address_and_writes_only_on_a_signature():
    s = rld.devmem_script()
    assert s.startswith("for A in 0x17b6648 0x17e6888; do V=$(busybox devmem $A 32 2>/dev/null)")
    assert 'case "$V" in 0x01000100|0x01000000) busybox devmem $(printf 0x%X $((A+1))) 8 0x00' in s


# -- session ----------------------------------------------------------------
def test_reading_changes_nothing_on_the_goggles():
    adb = installed()
    rld.status(adb)
    rld.log(adb)
    assert adb.enforcing and not adb.requests and not any(LINK in c for c in adb.cmds)


def test_start_goes_over_the_link_and_waits():
    adb = installed()
    log = []
    s = rld.start(adb, log=log.append)
    assert s.healthy and adb.session_running and not adb.enforcing
    assert adb.requests == ["start"]
    assert log[0] == "starting the mods…" and "  a step" in log
    rld.start(adb)                                            # over a running session: stop first
    assert adb.requests == ["start", "stop", "start"]


def test_changes_refuse_when_selinux_stays_enforcing():
    adb = installed(selinux_known=False)
    for fn in (rld.start, rld.stop, lambda a: rld.config_get(a, "pcdisplay")):
        with pytest.raises(rld.RldError, match="stays enforcing"):
            fn(adb)
    assert not adb.requests


def test_start_names_the_suspect_when_the_mods_do_not_come_up():
    adb = installed(start_fails=True)
    with pytest.raises(rld.RldError, match=r"did not start \(suspect: pcdisplay\)"):
        rld.start(adb)


def test_start_and_stop_need_rotorlink():
    for fn in (rld.start, rld.stop, rld.restart):
        adb = FakeAdb()
        with pytest.raises(rld.NotInstalled):
            fn(adb)
        assert adb.cmds == [STATUS_CMD]


def test_stop_and_a_failed_request():
    adb = installed(session_running=True, healthy=True, ui_pid=99)
    rld.stop(adb)
    assert not adb.session_running and adb.requests == ["stop"]
    adb.fail_request["stop"] = "the UI did not end"
    with pytest.raises(rld.RldError, match="the UI did not end"):
        rld.stop(adb)


def test_restart_reloads_a_running_session():
    adb = installed(session_running=True, healthy=True, ui_pid=500, enforcing=False)
    s = rld.restart(adb)
    assert s.healthy and s.ui_pid == 501 and adb.requests == ["reload"]

    adb = installed()                                          # not running: a start
    assert rld.restart(adb).healthy and adb.requests == ["start"]


# -- start at power-on -------------------------------------------------------
def test_boot_modes():
    adb = installed(disabled=True)
    s = rld.set_boot_mode(adb, "on")
    assert s.boot_mode == "on" and adb.armed and not adb.disabled
    assert rld.set_boot_mode(adb, "off").boot_mode == "off" and not adb.armed
    adb.session_running = adb.healthy = True
    s = rld.set_boot_mode(adb, "never")
    assert s.boot_mode == "never" and adb.disabled and not adb.session_running
    assert adb.requests == ["boot"] * 3
    with pytest.raises(rld.RldError, match="Unknown boot mode"):
        rld.set_boot_mode(adb, "sometimes")


def test_boot_on_refuses_a_ram_install_and_reports_a_failure():
    adb = installed(ram=True)
    with pytest.raises(rld.RldError, match="temporary install"):
        rld.set_boot_mode(adb, "on")
    assert not adb.requests
    adb = installed(fail_request={"boot": "cannot write /cache"})
    with pytest.raises(rld.RldError, match="cannot write /cache"):
        rld.set_boot_mode(adb, "on")


# -- config, log --------------------------------------------------------------
def test_config_get_and_set():
    adb = installed()
    out = rld.config_set(adb, "pcdisplay", {"name": "my pc", "bitrate": "20"})
    assert out["config"] == {"name": "my pc", "bitrate": "20"} and out["reload"] is False
    assert rld.config_get(adb, "pcdisplay") == {"name": "my pc", "bitrate": "20"}
    adb.session_running = True
    assert rld.config_set(adb, "pcdisplay", {"name": ""})["reload"] is True
    with pytest.raises(rld.RldError, match="nope has no settings"):
        rld.config_get(adb, "nope")
    with pytest.raises(rld.RldError, match="Nothing to set"):
        rld.config_set(adb, "pcdisplay", {})
    # a field over the goggles' size would go unanswered there; the value is a password for all we know
    with pytest.raises(rld.RldError, match="psk is too long") as e:
        rld.config_set(adb, "pcdisplay", {"psk": "x" * 96})
    assert "xxx" not in str(e.value)


def test_log():
    adb = installed()
    adb.rld_log = [f"line {i}" for i in range(10)]
    assert rld.log(adb, 3) == "line 7\nline 8\nline 9"
    assert rld.log(FakeAdb()) == ""                            # no rld: empty, not an error


def test_goggles_with_another_protocol_say_which_side_to_update(monkeypatch):
    from fake_adb import FakeServer

    adb = installed()
    monkeypatch.setattr(adb, "connect_server", lambda *_a: FakeServer(adb, protocol=link.PROTOCOL + 1))
    with pytest.raises(rld.RldError, match="update the Companion"):
        rld.stop(adb)
