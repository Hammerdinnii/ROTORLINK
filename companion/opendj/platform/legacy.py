"""Find and remove what the 0.4 Companion (OPENDJ / the first ROTORLINK runtime) left on the goggles.

Only files and directories named here are touched, one by one: the 0.4 runtime lived in
``/vendor/rotorlink`` too, next to today's platform (``current``, ``v*``, ``boot.rc``),
so the directory itself is never removed, and nothing under ``/system`` ever is. Old
directories are removed with ``rmdir``, i.e. only when empty. ``/vendor`` is made
writable for the removal and read-only again right after, as the 0.4 Companion did,
and checked to be read-only at the end.

An old natartos install (``/vendor/natartos``) is not handled here: it goes with
its own uninstaller, and the ROTORLINK app refuses to install next to it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, List

from ..core.errors import OpendjError
from . import contract as c
from . import rld
from .rld import shq

Log = Callable[[str], None]

_V = c.VENDOR_ROOT
_T = "/data/local/tmp"

#: Files of the 0.4 runtime on /vendor (each also as a ``.tmp`` sibling, left by an
#: interrupted push).
_VENDOR_NAMES = [
    f"{_V}/rotorlink_loader.so",
    f"{_V}/inject.sh",
    *(f"{_V}/{d}/{m}" for d in ("mods", "enabled")
      for m in ("hook_dji_theme.so", "rotorlink_overlay.so", "mod_opendj.so")),
    f"{_V}/apps/sim/rotorlink_sim",
    f"{_V}/apps/opendj/opendj_app",
    *(f"{_V}/icons/{i}" for i in ("rotorlink_sim.rgba", "opendj_menu.rgba", "opendj_analog.rgba")),
    f"{_V}/opendj_boot.sh",
    f"{_V}/boot.conf",
    f"{_V}/internal_sdr.verified",
    "/vendor/etc/init/opendj_boot.rc",
]
VENDOR_FILES = [p for n in _VENDOR_NAMES for p in (n, f"{n}.tmp")]
#: The 0.4 runtime's directories, deepest first; removed only when empty.
VENDOR_DIRS = [f"{_V}/{d}" for d in ("apps/sim", "apps/opendj", "apps", "mods", "enabled", "icons")]

#: Directories of the 0.4 runtime in /data, removed with their content.
DATA_DIRS = ["/data/opendj", f"{_T}/opendj", f"{_T}/opendj_boot"]
DATA_FILES = [
    *(f"{_T}/rotorlink_watchdog.{s}" for s in ("sh", "pid", "state", "stop", "alive", "restore")),
    f"{_T}/rotorlink_inject.pid", f"{_T}/rotorlink_inject.log", f"{_T}/rotorlink.log",
    f"{_T}/rotorlink_restart", f"{_T}/rotorlink_disabled",
    f"{_T}/rotorlink_sim.lock", f"{_T}/rotorlink_sim.log", f"{_T}/rotorlink_pose.bin",
    f"{_T}/rotorlink_imu_axes", f"{_T}/rotorlink_imu_probe",
    f"{_T}/rotorlink_overlay.alive", f"{_T}/rotorlink_overlay_no_ew_hooks", f"{_T}/rotorlink_pip",
    f"{_T}/fb_shared", f"{_T}/fb_stop", f"{_T}/fb_override",
    f"{_T}/opendj_daemon.pid", f"{_T}/opendj_daemon.log", f"{_T}/opendj_disabled", f"{_T}/opendj_health",
    f"{_T}/opendj_guard.strikes", f"{_T}/opendj_guard.lock", f"{_T}/opendj_input_mute",
    f"{_T}/opendj_analog.lock", f"{_T}/opendj_pip.pid", f"{_T}/opendj_pip.status", f"{_T}/opendj_pip.lock",
    f"{_T}/opendj_iq.raw", f"{_T}/opendj_s2_personality_switched",
    f"{_T}/opendj_dji_theme.conf", f"{_T}/opendj_ew_menu.conf", f"{_T}/opendj_ew_dirty.conf",
    f"{_T}/opendj_theme_disabled", f"{_T}/opendj_theme.strikes", f"{_T}/opendj_theme.lock",
    f"{_T}/opendj_theme_health",
    f"{_T}/opendj_sdr_ctrl.cmd", f"{_T}/opendj_sdr_ctrl.cmd.tmp", f"{_T}/opendj_sdr_status.json",
    f"{_T}/opendj_sdr_tune.conf", f"{_T}/opendj_sparrow2.log",
    "/data/.rotorlink_bootcount", "/data/.rotorlink_status", "/data/.rotorlink_disabled",
]

#: Command lines of the 0.4 runtime's processes. Each pattern has one bracketed letter so it
#: does not match the shell or grep that carries it.
PROCESS_PATTERNS = ["rotorlink/inje[c]t.sh", "rotorlink_watchdo[g].sh", "opendj_boo[t].sh",
                    "apps/sim/rotorlink_si[m]", "apps/opendj/opendj_ap[p]"]
_EACH_PROCESS = ("for f in $(grep -ls " + " ".join(f"-e {shq(p)}" for p in PROCESS_PATTERNS)
                 + " /proc/[0-9]*/cmdline 2>/dev/null); do p=${f#/proc/}; p=${p%/cmdline}; ")
#: A dji_glasses started by the 0.4 inject loop maps its loader (today's is lib/loader.so).
_OLD_UI = ("for p in $(pidof dji_glasses 2>/dev/null); do "
           "grep -q 'rotorlink_loade[r].so' /proc/$p/maps 2>/dev/null && kill -9 $p && echo restart; "
           "done; true")


class LegacyCleanError(OpendjError):
    default_hint = "Power the goggles off and on, then run 'rotorlink legacy clean --yes' again."


@dataclass
class LegacyScan:
    vendor: List[str] = field(default_factory=list)
    dirs: List[str] = field(default_factory=list)
    data: List[str] = field(default_factory=list)
    processes: List[str] = field(default_factory=list)
    natartos: bool = False

    @property
    def found(self) -> bool:
        return bool(self.vendor or self.dirs or self.data or self.processes)

    def lines(self) -> List[str]:
        out = [f"process {p}" for p in self.processes]
        out += [f"/vendor file {p}" for p in self.vendor]
        out += [f"/vendor directory {p} (removed if empty)" for p in self.dirs]
        out += [f"/data {p}" for p in self.data]
        return out

    def as_dict(self) -> dict:
        return {"vendor": self.vendor, "dirs": self.dirs, "data": self.data,
                "processes": self.processes, "natartos": self.natartos, "found": self.found}


@dataclass
class CleanResult:
    scan: LegacyScan
    dry_run: bool
    removed: List[str] = field(default_factory=list)
    kept: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"dry_run": self.dry_run, "scan": self.scan.as_dict(), "removed": self.removed,
                "kept": self.kept, "notes": self.notes}


def _exists_loop(paths: List[str], test: str, tag: str) -> str:
    return f"for f in {' '.join(shq(p) for p in paths)}; do [ {test} \"$f\" ] && echo \"{tag} $f\"; done; "


def scan(adb) -> LegacyScan:
    """What of the 0.4 runtime is on the goggles. Read-only, one round trip."""
    cmd = (_exists_loop(VENDOR_FILES, "-e", "F")
           + _exists_loop(VENDOR_DIRS, "-d", "D")
           + _exists_loop(DATA_DIRS + DATA_FILES, "-e", "T")
           + _EACH_PROCESS + "echo \"P $p $(cat /proc/$p/comm 2>/dev/null)\"; done; "
           + f"[ -d {shq(c.LEGACY_NATARTOS)} ] && echo N; true")
    s = LegacyScan()
    for line in (adb.shell(cmd) or "").splitlines():
        tag, _, rest = line.strip().partition(" ")
        if tag == "F" and rest in VENDOR_FILES:
            s.vendor.append(rest)
        elif tag == "D" and rest in VENDOR_DIRS:
            s.dirs.append(rest)
        elif tag == "T" and rest in DATA_DIRS + DATA_FILES:
            s.data.append(rest)
        elif tag == "P" and re.match(r"\d+( |$)", rest):
            s.processes.append(rest.strip())
        elif tag == "N":
            s.natartos = True
    return s


def _vendor_ro(adb) -> bool:
    return bool(re.search(r"\sro[,\s]", adb.shell(f"grep ' {c.VENDOR_MOUNT} ' /proc/mounts") or ""))


def clean(adb, yes: bool = False, log: Log = lambda _s: None) -> CleanResult:
    """Remove the 0.4 runtime's processes and files by name. Without ``yes`` only says what
    it would remove."""
    before = scan(adb)
    res = CleanResult(before, dry_run=not yes)
    if before.natartos:
        res.notes.append(f"An old natartos install is in {c.LEGACY_NATARTOS}: remove it with its "
                         "own uninstaller, the ROTORLINK app refuses to install next to it.")
    if not yes or not before.found:
        return res

    if before.processes:
        log("stopping the 0.4 runtime…")
        out = adb.shell(_EACH_PROCESS + "kill -9 $p; done; " + _OLD_UI) or ""
        if "restart" in out:
            adb.shell("start dji_glasses 2>/dev/null; true")
            res.notes.append("The goggles' UI restarted without the 0.4 loader.")

    if before.data:
        log("removing 0.4 files from /data…")
        dirs = [p for p in before.data if p in DATA_DIRS]
        files = [p for p in before.data if p not in DATA_DIRS]
        adb.shell(" ".join(
            ([f"rm -rf {' '.join(shq(p) for p in dirs)};"] if dirs else [])
            + ([f"rm -f {' '.join(shq(p) for p in files)};"] if files else [])) + " true")

    if before.vendor or before.dirs:
        if not rld.make_permissive(adb):
            res.notes.append(rld.stayed_enforcing(rld.firmware_version(adb))
                             + "; the 0.4 files on /vendor stay (nothing starts them without the old "
                             "boot hook and the old Companion).")
        else:
            _clean_vendor(adb, before, log)

    after = scan(adb)
    left = set(after.vendor + after.dirs + after.data)
    res.removed = [p for p in before.vendor + before.dirs + before.data if p not in left]
    res.kept = sorted(left)
    res.notes += [f"process {p} still runs" for p in after.processes]
    return res


def _clean_vendor(adb, before: LegacyScan, log: Log) -> None:
    log("removing 0.4 files from /vendor…")
    out = adb.shell(f"mount -o remount,rw {c.VENDOR_MOUNT} 2>&1; echo rc=$?") or ""
    if not re.search(r"rc=0\b", out):
        adb.shell(f"mount -o remount,ro {c.VENDOR_MOUNT} 2>/dev/null; true")
        why = out.replace("rc=", "exit ").strip()[-200:]
        raise LegacyCleanError(f"/vendor could not be made writable: {why}")
    try:
        parts = []
        if before.vendor:
            parts.append(f"rm -f {' '.join(shq(p) for p in before.vendor)};")
        if before.dirs:
            parts.append(f"rmdir {' '.join(shq(p) for p in before.dirs)} 2>/dev/null;")
        adb.shell(" ".join(parts) + " sync; true")
    finally:
        adb.shell(f"mount -o remount,ro {c.VENDOR_MOUNT}")
    if not _vendor_ro(adb):
        raise LegacyCleanError("/vendor is NOT read-only after removing the 0.4 files.",
                               hint="Power-cycle the goggles: /vendor is mounted read-only at every boot.")
    log("/vendor is read-only again")
