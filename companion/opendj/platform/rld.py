"""Client for ``rld`` on the goggles: status, log, session start/stop, boot start, mod settings.

Every command prints one JSON object; the command lines are the ones ``host/core``
(``rld.ts``, ``install.ts``, ``selinux.ts``) runs, so the Companion and the web app drive
the goggles the same way. Installing, updating and removing mods is not here: that is
the ROTORLINK app's (it verifies bundles and keeps a rollback).
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from ..core.errors import OpendjError
from . import contract as c

Log = Callable[[str], None]
NO_RLD = "RL_NO_RLD"

#: Poll interval and start grace of :func:`wait_healthy`; tests shorten them.
timing = {"poll_s": 1.0, "grace_s": 5.0, "retry_s": 1.0, "settle_s": 0.2}


class RldError(OpendjError):
    """``rld`` refused a command or did not answer."""
    default_hint = ("Check that the goggles are connected, then try again. "
                    "'rotorlink logs' shows what rld did.")


class NotInstalled(RldError):
    default_hint = ("Install ROTORLINK on the goggles with the ROTORLINK app: run "
                    "'rotorlink app' or click 'Open the ROTORLINK app'.")


def shq(s: str) -> str:
    """Single-quote for the goggles' shell (as host/core's ``shq``)."""
    return "'" + str(s).replace("'", "'\\''") + "'"


# --------------------------------------------------------------------------- #
# Status
# --------------------------------------------------------------------------- #
def kv(line: Optional[str]) -> Dict[str, int]:
    """``"a=1 b=2"`` → ``{"a": 1, "b": 2}`` (numbers only), as session.ts ``kv``."""
    return {m.group(1): int(m.group(2)) for m in re.finditer(r"([a-z_]+)=(-?\d+)", line or "")}


@dataclass(frozen=True)
class ModRef:
    id: str
    version: str
    kind: str          # "core" | "mod"


@dataclass(frozen=True)
class RldStatus:
    """``rld status`` (device/runtime/rld/rld.c ``cmd_status``)."""
    rld: str
    installed: bool
    version: Optional[str] = None
    dir: Optional[str] = None
    mods: Tuple[ModRef, ...] = ()
    index_error: Optional[str] = None
    tree: Optional[str] = None
    ram: bool = False
    other_versions: Tuple[str, ...] = ()
    boot_start_installed: bool = False
    boot_trigger: Optional[bool] = None
    armed: bool = False
    disabled: bool = False
    attempts: int = 0
    attempts_max: int = 0
    usb_enabled: Optional[bool] = None
    usb_active: Optional[bool] = None
    build_current: str = ""
    build_installed: Optional[str] = None
    last_boot: Optional[str] = None
    last_crash: Optional[str] = None
    battery: Optional[dict] = None
    session_running: bool = False
    session_info: Optional[str] = None
    session_health: Optional[str] = None
    stock_ui: str = ""
    vendor_ro: Optional[bool] = None
    raw: dict = field(default_factory=dict, compare=False, repr=False)

    @classmethod
    def from_json(cls, d: dict) -> "RldStatus":
        usb = d.get("usb") or {}
        build = d.get("build") or {}
        session = d.get("session") or {}
        return cls(
            rld=str(d.get("rld", "")), installed=bool(d.get("installed")),
            version=d.get("version"), dir=d.get("dir"),
            mods=tuple(ModRef(str(m.get("id", "")), str(m.get("version", "")), str(m.get("kind", "mod")))
                       for m in d.get("mods") or []),
            index_error=d.get("index_error"), tree=d.get("tree"), ram=bool(d.get("ram")),
            other_versions=tuple(d.get("other_versions") or ()),
            boot_start_installed=bool(d.get("boot_start_installed")), boot_trigger=d.get("boot_trigger"),
            armed=bool(d.get("armed")), disabled=bool(d.get("disabled")),
            attempts=int(d.get("attempts") or 0), attempts_max=int(d.get("attempts_max") or 0),
            usb_enabled=usb.get("enabled"), usb_active=usb.get("active"),
            build_current=str(build.get("current") or ""), build_installed=build.get("installed"),
            last_boot=d.get("last_boot"), last_crash=d.get("last_crash"), battery=d.get("battery"),
            session_running=bool(session.get("running")), session_info=session.get("info"),
            session_health=session.get("health"), stock_ui=str(d.get("stock_ui") or ""),
            vendor_ro=d.get("vendor_ro"), raw=dict(d),
        )

    # -- derived (rld.ts / session.ts) ----------------------------------------
    @property
    def healthy(self) -> bool:
        return self.session_running and bool(re.search(r"healthy=1", self.session_info or ""))

    @property
    def ui_pid(self) -> Optional[int]:
        ui = kv(self.session_info).get("ui", 0)
        return ui if ui > 0 else None

    @property
    def suspect(self) -> Optional[str]:
        """The module the last crash points at ("…; suspect=<id>; …")."""
        m = re.search(r"suspect=([A-Za-z0-9._-]+)", self.last_crash or "")
        return m.group(1) if m and m.group(1) != "unknown" else None

    @property
    def mod_ids(self) -> List[str]:
        return [m.id for m in self.mods if m.kind == "mod"]

    def has_mod(self, mod_id: str) -> bool:
        return any(m.id == mod_id for m in self.mods)

    def mod_version(self, mod_id: str) -> Optional[str]:
        return next((m.version for m in self.mods if m.id == mod_id), None)

    @property
    def boot_mode(self) -> str:
        """``never`` (kill switch on), ``on`` (armed) or ``off``: what ``rl boot`` sets."""
        return "never" if self.disabled else "on" if self.armed else "off"

    @property
    def session_state(self) -> str:
        if not self.session_running:
            return "stopped"
        return "healthy" if self.healthy else "starting"

    def summary(self) -> str:
        if not self.installed:
            why = f" ({self.index_error})" if self.index_error else ""
            return f"rld is there, but no version is installed{why}"
        ram = " (temporary RAM install)" if self.ram else ""
        mods = ", ".join(self.mod_ids) or "no mods"
        return (f"ROTORLINK {self.version}{ram}: {mods}; session {self.session_state}; "
                f"start at power-on {self.boot_mode}")

    def as_dict(self) -> dict:
        return {
            "rld": self.rld, "installed": self.installed, "version": self.version, "ram": self.ram,
            "mods": [{"id": m.id, "version": m.version, "kind": m.kind} for m in self.mods],
            "session": self.session_state, "healthy": self.healthy, "boot": self.boot_mode,
            "armed": self.armed, "disabled": self.disabled, "attempts": self.attempts,
            "usb_mode": self.usb_active, "last_crash": self.last_crash, "suspect": self.suspect,
            "tree": self.tree, "vendor_ro": self.vendor_ro, "summary": self.summary(),
        }


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def _answer(out: str) -> Optional[str]:
    lines = [ln for ln in (out or "").strip().split("\n") if ln.startswith("{")]
    return lines[-1] if lines else None


def run(adb, args: str, bin: str = c.RLD, timeout: int = 60) -> dict:
    """``<bin> <args> 2>&1``; the last JSON line, or ``{"ok": False, "error": …}``."""
    out = adb.shell(f"{bin} {args} 2>&1", timeout=timeout) or ""
    line = _answer(out)
    cmd = args.split(" ")[0]
    # a config reply carries passwords: never repeated in an error, whole or cut short
    raw = "" if args.startswith("config") else out.strip()[-200:]
    if line is None:
        return {"ok": False, "error": f"rld {cmd}: no answer ({raw or 'no output'})"}
    try:
        j = json.loads(line)
    except ValueError:
        return {"ok": False, "error": f"rld {cmd}: bad answer ({len(line)} bytes, not JSON)"}
    return j if isinstance(j, dict) else {"ok": False, "error": f"rld {cmd}: bad answer (not an object)"}


def run_ok(adb, args: str, bin: str = c.RLD, timeout: int = 60) -> dict:
    r = run(adb, args, bin, timeout)
    if not r.get("ok"):
        raise RldError(str(r.get("error") or f"rld {args.split(' ')[0]} failed"))
    return r


def _retrying(fn, log: Log, tries: int = 4):
    """Stopping the UI can re-enumerate USB and lose an answer: try again a few times."""
    for i in range(tries):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - the last one is raised
            if i == tries - 1:
                raise
            log(f"  retrying: {getattr(exc, 'message', exc)}")
            time.sleep(timing["retry_s"])


def status(adb) -> Optional[RldStatus]:
    """``None`` when ROTORLINK is not installed (no rld on the goggles)."""
    out = adb.shell(f"if [ -x {shq(c.RLD)} ]; then {c.RLD} status 2>&1; else echo {NO_RLD}; fi") or ""
    if NO_RLD in out:
        return None
    line = _answer(out)
    if line is None:
        raise RldError(f"rld status: no answer ({out.strip()[-200:] or 'no output'})")
    try:
        j = json.loads(line)
    except ValueError:
        raise RldError(f"rld status: bad answer ({len(line)} bytes, not JSON)") from None
    if not j.get("ok"):
        raise RldError(str(j.get("error") or "rld status failed"))
    return RldStatus.from_json(j)


def require_status(adb) -> RldStatus:
    s = status(adb)
    if s is None:
        raise NotInstalled("ROTORLINK is not installed on these goggles.")
    return s


def log(adb, lines: int = 300) -> str:
    r = run(adb, f"log -n {int(lines)}")
    return str(r.get("log") or "") if r.get("ok") else ""


def journal(adb, text: str) -> None:
    one_line = re.sub(r"[\r\n]", " ", text)[:300]
    run(adb, f"journal {shq(one_line)}")


def config_get(adb, mod: str) -> dict:
    return dict(run_ok(adb, f"config get {shq(mod)}").get("config") or {})


def config_set(adb, mod: str, values: Dict[str, str]) -> dict:
    """Save settings of one mod; the answer's ``reload`` says whether a running session must reload."""
    if not values:
        raise RldError("Nothing to set.", hint="Give settings as key=value.")
    pairs = " ".join(shq(f"{k}={v}") for k, v in values.items())
    return run_ok(adb, f"config set {shq(mod)} {pairs}")


# --------------------------------------------------------------------------- #
# SELinux (host/core/src/selinux.ts)
# --------------------------------------------------------------------------- #
def selinux_mode(adb) -> str:
    """``Permissive``, ``Enforcing`` or ``unknown``. A denial means enforcing: the ADB root
    shell may not read the mode while enforcing, a permissive kernel denies nothing."""
    denied = False
    for _ in range(3):
        t = (adb.shell("getenforce 2>&1 || cat /sys/fs/selinux/enforce 2>&1") or "").strip()
        low = t.lower()
        if low == "permissive" or t == "0":
            return "Permissive"
        if low == "enforcing" or t == "1":
            return "Enforcing"
        if "permission denied" in low:
            denied = True
    return "Enforcing" if denied else "unknown"


def devmem_script() -> str:
    addrs = " ".join(c.SELINUX_STATE)
    return (f"for A in {addrs}; do V=$(busybox devmem $A 32 2>/dev/null) || continue; "
            f"case \"$V\" in {'|'.join(c.SELINUX_SIGNATURE)}) "
            f"busybox devmem $(printf 0x%X $((A+{c.SELINUX_ENFORCE_OFFSET}))) 8 0x00; break;; esac; done")


def firmware_version(adb) -> Optional[str]:
    build = (adb.shell("getprop ro.dji.build.version") or "").strip().split("|")[0].strip()
    return c.FIRMWARE_BUILDS.get(build)


def stayed_enforcing(fw: Optional[str]) -> str:
    return (f"SELinux stays enforcing: firmware {fw or 'unknown'} has no known selinux_state address; "
            "status, logs and the shell work, installing and starting the mods don't")


def make_permissive(adb) -> bool:
    """Permissive until the next reboot (what every ``rl`` and web-app connection does, docs/safety.md I8)."""
    if selinux_mode(adb) == "Permissive":
        return True
    adb.shell(devmem_script())
    for _ in range(30):
        if selinux_mode(adb) == "Permissive":
            return True
        time.sleep(timing["settle_s"])
    return False


def require_permissive(adb) -> None:
    if not make_permissive(adb):
        raise RldError(stayed_enforcing(firmware_version(adb)),
                       hint="Status and logs still work. Starting the mods needs a firmware "
                            "the ROTORLINK app supports.")


# --------------------------------------------------------------------------- #
# Session
# --------------------------------------------------------------------------- #
def wait_healthy(adb, log: Log = lambda _s: None, timeout_s: float = 90.0,
                 not_ui: Optional[int] = None) -> Optional[RldStatus]:
    """Poll until rld's health check passed or the session ended (session.ts ``waitHealthy``)."""
    t0 = time.monotonic()
    last: Optional[RldStatus] = None
    seen = False
    first = True
    while time.monotonic() - t0 < timeout_s:
        if not first:
            time.sleep(timing["poll_s"])
        first = False
        try:
            s = status(adb)
        except Exception as exc:  # noqa: BLE001 - the goggles may re-enumerate while the UI restarts
            log(f"  waiting: {getattr(exc, 'message', exc)}")
            continue
        last = s
        if s is None:
            return None
        if not_ui is not None and s.ui_pid == not_ui:
            seen = True
            continue
        if s.healthy:
            return s
        if s.session_running:
            seen = True
        elif seen or time.monotonic() - t0 >= timing["grace_s"]:
            return s
    return last


def stop(adb, log: Log = lambda _s: None) -> dict:
    """End the session: the stock UI comes back. Needs no SELinux change."""
    require_status(adb)
    return _retrying(lambda: run_ok(adb, "stop"), log)


def start(adb, log: Log = lambda _s: None, wait: bool = True, timeout_s: float = 90.0) -> Optional[RldStatus]:
    """(Re)start the session as at boot: rld in the stock UI's domain, SELinux permissive."""
    require_status(adb)
    require_permissive(adb)
    log("starting the mods…")
    try:
        _retrying(lambda: run_ok(adb, "stop"), log)
    except Exception:  # noqa: BLE001 - a session that is not running is fine
        pass
    _retrying(lambda: run_ok(adb, "start --detach", bin=f"runcon {c.SESSION_DOMAIN} {c.RLD}"), log)
    if not wait:
        return status(adb)
    s = wait_healthy(adb, log, timeout_s)
    _check_healthy(s)
    return s


def restart(adb, log: Log = lambda _s: None, timeout_s: float = 90.0) -> Optional[RldStatus]:
    """Apply changed settings: a running session reloads its UI, anything else starts one."""
    s = require_status(adb)
    ui = s.ui_pid
    if not s.session_running or not ui:
        return start(adb, log, timeout_s=timeout_s)
    log("reloading the mods…")
    adb.shell(f"echo host > {shq(c.RELOAD_REQ)}")
    after = wait_healthy(adb, log, timeout_s, not_ui=ui)
    _check_healthy(after)
    return after


def _check_healthy(s: Optional[RldStatus]) -> None:
    if s is not None and s.healthy:
        return
    who = f" (suspect: {s.suspect})" if s is not None and s.suspect else ""
    raise RldError(f"The mods did not start{who}.",
                   hint="The goggles went back to their own UI. 'rotorlink logs' shows why; "
                        "the ROTORLINK app can turn the suspect mod off.")


BOOT_MODES = ("on", "off", "never")


def set_boot_mode(adb, mode: str, log: Log = lambda _s: None) -> RldStatus:
    """Start at power-on (install.ts ``setBootMode``): ``on``, ``off``, or ``never`` (kill switch)."""
    if mode not in BOOT_MODES:
        raise RldError(f"Unknown boot mode {mode!r}.", hint="Use on, off or never.")
    if mode == "never":
        run(adb, "stop")
        run_ok(adb, "safe on")
        return require_status(adb)
    s = require_status(adb)
    require_permissive(adb)
    if mode == "off":
        run_ok(adb, "disarm")
        if s.disabled:
            run_ok(adb, "safe off")
        return require_status(adb)
    if s.ram:
        raise RldError("A temporary install is running: end it first (restart the goggles), "
                       "then turn start at power-on on.")
    if s.disabled:
        run_ok(adb, "safe off")
    try:
        run_ok(adb, "arm")
    except RldError:
        if s.disabled:
            run(adb, "safe on")
        raise
    log("start at power-on is on")
    return require_status(adb)
