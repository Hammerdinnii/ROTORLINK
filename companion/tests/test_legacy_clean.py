"""Removing what ROTORLINK 0.4 left on the goggles: by name only, never the new platform or
/system, /vendor read-only again afterwards, and a dry run by default."""
from __future__ import annotations

import pytest
from fake_adb import RLD, FakeAdb

from opendj.__main__ import main
from opendj.platform import legacy, rld

V = "/vendor/rotorlink"
PLATFORM = [RLD, f"{V}/v0.5.0/bin/rld", f"{V}/boot.rc", "/data/rotorlink/config/pcdisplay.conf",
            "/vendor/natartos/natartos.sh", "/system/bin/dji_glasses"]


@pytest.fixture(autouse=True)
def instant(monkeypatch):
    monkeypatch.setattr(rld, "timing", {k: 0.0 for k in rld.timing})


def goggles_with_04() -> FakeAdb:
    adb = FakeAdb()
    for p in PLATFORM:
        adb.add_file(p)
    adb.dirs.add("/vendor/natartos")
    for p in (f"{V}/rotorlink_loader.so", f"{V}/inject.sh", f"{V}/inject.sh.tmp",
              f"{V}/mods/rotorlink_overlay.so", f"{V}/enabled/rotorlink_overlay.so",
              f"{V}/apps/sim/rotorlink_sim", f"{V}/icons/rotorlink_sim.rgba",
              "/vendor/etc/init/opendj_boot.rc",
              "/data/opendj/config.json", "/data/local/tmp/rotorlink_watchdog.sh",
              "/data/.rotorlink_bootcount"):
        adb.add_file(p)
    adb.add_file(f"{V}/mods/someone_elses.so")             # not ours: stays, and so does mods/
    adb.legacy_procs = {4242: "sh /vendor/rotorlink/inject.sh"}
    adb.old_ui = True
    return adb


def everything(adb):
    return set(adb.files) | adb.dirs


def test_scan_reads_only_and_finds_what_04_left(capsys):
    adb = goggles_with_04()
    s = legacy.scan(adb)
    assert len(adb.cmds) == 1 and adb.cmds[0].startswith("for f in ")
    assert f"{V}/inject.sh" in s.vendor and f"{V}/inject.sh.tmp" in s.vendor
    assert f"{V}/apps/sim" in s.dirs and f"{V}/mods" in s.dirs
    assert "/data/opendj" in s.data and "/data/.rotorlink_bootcount" in s.data
    assert s.processes == ["4242 inject.sh"] and s.natartos and s.found
    for p in PLATFORM:
        assert p not in s.vendor + s.dirs + s.data


def test_clean_is_a_dry_run_unless_told_yes():
    adb = goggles_with_04()
    before = everything(adb)
    res = legacy.clean(adb)
    assert res.dry_run and everything(adb) == before and adb.legacy_procs and not adb.vendor_rw
    assert any("natartos" in n for n in res.notes)
    assert not any(c.startswith(("rm ", "rmdir", "mount", "kill")) or "kill -9" in c for c in adb.cmds)


def test_clean_yes_removes_by_name_and_remounts_vendor_read_only():
    adb = goggles_with_04()
    res = legacy.clean(adb, yes=True)
    assert not res.dry_run and res.kept == [f"{V}/mods"]           # not empty: someone else's file
    left = everything(adb)
    for p in PLATFORM + [f"{V}/mods/someone_elses.so", f"{V}/mods", "/vendor/natartos"]:
        assert p in left, p
    for p in (f"{V}/inject.sh", f"{V}/inject.sh.tmp", f"{V}/apps/sim", f"{V}/apps", f"{V}/enabled",
              f"{V}/icons", "/vendor/etc/init/opendj_boot.rc", "/data/opendj",
              "/data/opendj/config.json", "/data/.rotorlink_bootcount"):
        assert p not in left, p
    assert f"{V}/apps/sim" in res.removed and f"{V}/mods" not in res.removed
    # the 0.4 processes are gone and the UI that ran its loader came back without it
    assert not adb.legacy_procs and adb.ui_restarts == 1
    # /vendor: rw for the removal, ro again after, and checked
    rw = adb.cmds.index("mount -o remount,rw /vendor 2>&1; echo rc=$?")
    ro = adb.cmds.index("mount -o remount,ro /vendor")
    assert rw < ro and not adb.vendor_rw and "grep ' /vendor ' /proc/mounts" in adb.cmds[ro:]
    # never the platform's directory as a whole, never /system
    for c in adb.cmds:
        assert "/system" not in c
        assert f"'{V}' " not in c and f"'{V}'" != c.split()[-1] and f"rm -rf '{V}" not in c
        assert "/vendor/rotorlink/current" not in c and "/data/rotorlink" not in c


def test_vendor_files_stay_when_selinux_cannot_be_switched():
    adb = goggles_with_04()
    adb.selinux_known = False
    res = legacy.clean(adb, yes=True)
    assert f"{V}/inject.sh" in adb.files and f"{V}/inject.sh" in res.kept
    assert "/data/opendj/config.json" not in adb.files                 # /data needs no switch
    assert any("stays enforcing" in n for n in res.notes)
    assert not any(c.startswith("mount") for c in adb.cmds)


def test_a_vendor_that_will_not_remount_is_an_error_and_is_left_read_only():
    adb = goggles_with_04()
    adb.remount_fails = True
    with pytest.raises(legacy.LegacyCleanError, match="could not be made writable"):
        legacy.clean(adb, yes=True)
    assert not adb.vendor_rw and f"{V}/inject.sh" in adb.files


def test_nothing_left_changes_nothing():
    adb = FakeAdb()
    for p in PLATFORM:
        adb.add_file(p)
    res = legacy.clean(adb, yes=True)
    assert not res.scan.found and not res.removed and len(adb.cmds) == 1


def test_cli_legacy_scan_and_clean(tmp_path, monkeypatch, capsys):
    from opendj.plugins import context as context_mod

    adb = goggles_with_04()
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path))
    monkeypatch.setattr(context_mod.PluginContext, "open_goggles", lambda self, log=None, state=None: adb)
    monkeypatch.setattr(context_mod, "detect", lambda *a, **k: context_mod.DeviceState(present=False))

    assert main(["legacy"]) == 0
    out = capsys.readouterr().out
    assert f"{V}/inject.sh" in out and "--yes" in out and f"{V}/inject.sh" in adb.files

    assert main(["legacy", "clean"]) == 0                    # still a dry run
    assert f"{V}/inject.sh" in adb.files
    capsys.readouterr()

    assert main(["legacy", "clean", "--yes", "--json"]) == 0
    out = capsys.readouterr().out
    assert '"dry_run": false' in out and f"{V}/inject.sh" not in adb.files
