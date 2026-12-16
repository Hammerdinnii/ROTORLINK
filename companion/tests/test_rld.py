"""The rld client: the command lines host/core sends, read-only status, and the session and
start-at-power-on commands (no install, uninstall or commit from the Companion)."""
from __future__ import annotations

import json

import pytest
from fake_adb import RLD, RUNCON, FakeAdb

from opendj.platform import rld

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


def changing(adb: FakeAdb):
    return [c for c in adb.cmds if c != STATUS_CMD and not c.startswith("getenforce")]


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
    base = {"ok": True, "rld": "0.5.0", "installed": True}
    assert rld.RldStatus.from_json({**base, "last_crash": "x; suspect=analog; sig 6"}).suspect == "analog"
    assert rld.RldStatus.from_json({**base, "last_crash": "x; suspect=unknown"}).suspect is None
    assert rld.RldStatus.from_json(base).suspect is None


class _Out:
    def __init__(self, out):
        self.out, self.cmds = out, []

    def shell(self, cmd, timeout=60):
        self.cmds.append(cmd)
        return self.out


def test_status_without_an_answer_or_with_bad_json_is_an_error():
    with pytest.raises(rld.RldError, match="no answer"):
        rld.status(_Out("segfault\n"))
    with pytest.raises(rld.RldError, match="not JSON"):
        rld.status(_Out("{not json\n"))
    with pytest.raises(rld.RldError, match="index broken"):
        rld.status(_Out(json.dumps({"ok": False, "error": "index broken"}) + "\n"))


def test_a_config_reply_is_never_repeated_in_an_error():
    r = rld.run(_Out("wifi password=hunter2 garbled"), "config get network")
    assert r["ok"] is False and "hunter2" not in r["error"] and "no answer" in r["error"]
    r = rld.run(_Out("something odd"), "log -n 5")
    assert "something odd" in r["error"]
    r = rld.run(_Out('{"ok": true, "log": "a"}\n{"ok": true, "log": "b"}\n'), "log -n 5")
    assert r["log"] == "b"                                  # the last JSON line is the answer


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
def test_start_makes_permissive_then_starts_in_the_session_domain_and_waits():
    adb = installed()
    log = []
    s = rld.start(adb, log=log.append)
    assert s.healthy and adb.session_running and not adb.enforcing
    devmem = next(i for i, c in enumerate(adb.cmds) if c.startswith("for A in"))
    start = adb.cmds.index(f"{RUNCON}{RLD} start --detach 2>&1")
    assert devmem < start
    assert f"{RLD} stop 2>&1" in adb.cmds[devmem:start]           # stop first, as host/core
    assert "starting the mods…" in log


def test_start_refuses_under_enforcing_without_a_known_address():
    adb = installed(selinux_known=False)
    with pytest.raises(rld.RldError, match="stays enforcing"):
        rld.start(adb)
    assert not any("start --detach" in c for c in adb.cmds) and not adb.session_running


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


def test_stop_works_under_enforcing_and_changes_nothing_else():
    adb = installed(session_running=True, healthy=True, ui_pid=99)
    rld.stop(adb)
    assert not adb.session_running and adb.enforcing
    assert changing(adb) == [f"{RLD} stop 2>&1"]


def test_restart_reloads_a_running_session_through_reload_req():
    adb = installed(session_running=True, healthy=True, ui_pid=500, enforcing=False)
    s = rld.restart(adb)
    assert s.healthy and s.ui_pid == 501
    assert "echo host > '/data/rotorlink/run/reload.req'" in adb.cmds
    assert not any("start --detach" in c for c in adb.cmds)

    adb = installed()                                          # not running: a start
    assert rld.restart(adb).healthy
    assert f"{RUNCON}{RLD} start --detach 2>&1" in adb.cmds


# -- start at power-on -------------------------------------------------------
def test_boot_on_arms_and_lifts_the_kill_switch_first():
    adb = installed(disabled=True)
    s = rld.set_boot_mode(adb, "on")
    assert s.boot_mode == "on" and adb.armed and not adb.disabled
    rl = [c for c in changing(adb) if c.startswith(RLD)]
    assert rl == [f"{RLD} safe off 2>&1", f"{RLD} arm 2>&1"]


def test_boot_on_refuses_a_ram_install_and_puts_the_kill_switch_back_on_failure():
    adb = installed(ram=True)
    with pytest.raises(rld.RldError, match="temporary install"):
        rld.set_boot_mode(adb, "on")
    assert not adb.armed

    class ArmFails(FakeAdb):
        def _rld(self, args, domain):
            if args[:1] == ["arm"]:
                return json.dumps({"ok": False, "error": "cannot write /cache"})
            return super()._rld(args, domain)

    adb = ArmFails()
    adb.rld_installed = adb.disabled = True
    with pytest.raises(rld.RldError, match="cannot write /cache"):
        rld.set_boot_mode(adb, "on")
    assert adb.disabled and not adb.armed


def test_boot_off_disarms_and_never_is_the_kill_switch():
    adb = installed(armed=True, disabled=False)
    assert rld.set_boot_mode(adb, "off").boot_mode == "off" and not adb.armed

    adb = installed(armed=True, session_running=True, healthy=True, ui_pid=7)
    s = rld.set_boot_mode(adb, "never")                       # needs no SELinux change
    assert s.boot_mode == "never" and adb.disabled and not adb.session_running and adb.enforcing
    assert [c for c in changing(adb)] == [f"{RLD} stop 2>&1", f"{RLD} safe on 2>&1"]

    with pytest.raises(rld.RldError, match="Unknown boot mode"):
        rld.set_boot_mode(adb, "sometimes")


# -- config, log, journal -----------------------------------------------------
def test_config_get_and_set_quote_every_pair():
    adb = installed()
    out = rld.config_set(adb, "pcdisplay", {"name": "my pc", "bitrate": "20"})
    assert out["config"] == {"name": "my pc", "bitrate": "20"} and out["reload"] is False
    assert f"{RLD} config set 'pcdisplay' 'name=my pc' 'bitrate=20' 2>&1" in adb.cmds
    assert rld.config_get(adb, "pcdisplay") == {"name": "my pc", "bitrate": "20"}
    with pytest.raises(rld.RldError, match='no mod "nope"'):
        rld.config_get(adb, "nope")
    with pytest.raises(rld.RldError, match="Nothing to set"):
        rld.config_set(adb, "pcdisplay", {})


def test_log_and_journal():
    adb = installed()
    adb.rld_log = [f"line {i}" for i in range(10)]
    assert rld.log(adb, 3) == "line 7\nline 8\nline 9"
    assert f"{RLD} log -n 3 2>&1" in adb.cmds
    rld.journal(adb, "two\nlines")
    assert adb.journal == ["two lines"]
    assert rld.log(FakeAdb()) == ""                            # no rld: empty, not an error
