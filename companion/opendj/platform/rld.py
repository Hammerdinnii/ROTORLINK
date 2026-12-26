"""Client for ROTORLINK on the goggles: status, log, session start/stop, boot start, mod settings.

Reading (``rld status``, ``rld log``) runs over ``adb shell`` and changes nothing, so a poll
leaves SELinux as it is. Every change is a request on the control link (:mod:`.link`), which
``core.link`` answers by running ``rld``: the installed version's own server, started over adb
for that one operation. Like every host's it makes SELinux permissive until the next reboot
(docs/safety.md I8). Installing, updating and removing mods is not here: that is the ROTORLINK
app's (it verifies bundles and keeps a rollback).
"""
from __future__ import annotations

import json
import re
import secrets
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Dict, Iterator, List, Optional, Tuple

from ..core.errors import OpendjError
from ..device.adb import ServerNotReady
from ..version import __version__
from . import contract as c
from . import link as l

Log = Callable[[str], None]
NO_RLD = "RL_NO_RLD"

#: Poll interval and start grace of :func:`wait_healthy`; tests shorten them.
timing = {"poll_s": 1.0, "grace_s": 5.0, "settle_s": 0.2}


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
@dataclass(frozen=True)
class ModRef:
    id: str
    version: str
    kind: str          # "core" | "mod"


@dataclass(frozen=True)
class RldStatus:
    """``rld status`` (device/runtime/rld/rld.c ``status_text``)."""
    rld: str
    installed: bool
    version: Optional[str] = None
    dir: Optional[str] = None
    mods: Tuple[ModRef, ...] = ()
    index_error: Optional[str] = None
    tree: Optional[str] = None
    ram: bool = False
    armed: bool = False
    disabled: bool = False
    attempts: int = 0
    usb_active: Optional[bool] = None
    last_crash: Optional[str] = None
    session_running: bool = False
    session_healthy: bool = False
    session_ui: int = 0
    vendor_ro: Optional[bool] = None
    #: a version from before control protocol 2: it can be read, not driven
    outdated: bool = False

    @classmethod
    def from_text(cls, out: str) -> "RldStatus":
        """One ``name: value`` line per field; ``-`` for none."""
        v = {}
        for line in out.splitlines():
            m = re.match(r"([a-z_]+): ?(.*)$", line.strip())
            if m:
                v.setdefault(m.group(1), m.group(2).strip())

        def text(key: str) -> Optional[str]:
            return v[key] if v.get(key, "-") not in ("", "-") else None

        def flag(key: str) -> bool:
            return v.get(key) == "yes"

        session = v.get("session", "-")
        ui = re.search(r"\bui (\d+)", session)
        attempts = re.match(r"\d+", v.get("attempts", ""))
        return cls(
            rld=v.get("rld", ""), installed=flag("installed"), version=text("version"), dir=text("dir"),
            mods=tuple(ModRef(i, ver, "core" if core else "mod") for i, ver, core in
                       re.findall(r"([^\s,]+) ([^\s,]+)( \(core\))?(?:,|$)", v.get("mods", ""))),
            index_error=text("index_error"), tree=text("tree"), ram=flag("ram"),
            armed=flag("armed"), disabled=flag("disabled"), attempts=int(attempts.group()) if attempts else 0,
            usb_active=", active now" in v["usb"] if "usb" in v else None, last_crash=text("last_crash"),
            session_running=session != "-", session_healthy=", healthy," in session,
            session_ui=int(ui.group(1)) if ui else 0,
            vendor_ro=flag("vendor_ro") if text("vendor_ro") else None,
        )

    @classmethod
    def from_json(cls, d: dict) -> "RldStatus":
        """What ``rld`` 0.5.0 and older print."""
        session = d.get("session") or {}
        info = session.get("info") or ""
        ui = re.search(r"\bui=(\d+)", info)
        return cls(
            rld=str(d.get("rld", "")), installed=bool(d.get("installed")),
            version=d.get("version"), dir=d.get("dir"),
            mods=tuple(ModRef(str(m.get("id", "")), str(m.get("version", "")), str(m.get("kind", "mod")))
                       for m in d.get("mods") or []),
            index_error=d.get("index_error"), tree=d.get("tree"), ram=bool(d.get("ram")),
            armed=bool(d.get("armed")), disabled=bool(d.get("disabled")),
            attempts=int(d.get("attempts") or 0), usb_active=(d.get("usb") or {}).get("active"),
            last_crash=d.get("last_crash"), session_running=bool(session.get("running")),
            session_healthy="healthy=1" in info, session_ui=int(ui.group(1)) if ui else 0,
            vendor_ro=d.get("vendor_ro"), outdated=True,
        )

    # -- derived ----------------------------------------------------------------
    @property
    def healthy(self) -> bool:
        return self.session_running and self.session_healthy

    @property
    def ui_pid(self) -> Optional[int]:
        return self.session_ui or None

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
                f"start at power-on {self.boot_mode}"
                + ("; update it with the ROTORLINK app" if self.outdated else ""))

    def as_dict(self) -> dict:
        return {
            "rld": self.rld, "installed": self.installed, "version": self.version, "ram": self.ram,
            "mods": [{"id": m.id, "version": m.version, "kind": m.kind} for m in self.mods],
            "session": self.session_state, "healthy": self.healthy, "boot": self.boot_mode,
            "armed": self.armed, "disabled": self.disabled, "attempts": self.attempts,
            "usb_mode": self.usb_active, "last_crash": self.last_crash, "suspect": self.suspect,
            "tree": self.tree, "vendor_ro": self.vendor_ro, "outdated": self.outdated,
            "summary": self.summary(),
        }


# --------------------------------------------------------------------------- #
# Reading (adb shell; changes nothing)
# --------------------------------------------------------------------------- #
def _old_answer(out: str) -> Optional[dict]:
    """The JSON object ``rld`` 0.5.0 and older answer with. A newer one ends its status with one
    that says ``ok: false``, for hosts of those versions: not an answer."""
    try:
        j = json.loads(out.strip().split("\n")[-1])
    except ValueError:
        return None
    return j if isinstance(j, dict) and j.get("ok") else None


def status(adb) -> Optional[RldStatus]:
    """``None`` when ROTORLINK is not installed (no rld on the goggles)."""
    out = adb.shell(f"if [ -x {shq(c.RLD)} ]; then {c.RLD} status 2>&1; else echo {NO_RLD}; fi") or ""
    if NO_RLD in out:
        return None
    old = _old_answer(out)
    if old is not None:
        return RldStatus.from_json(old)
    if not re.search(r"^installed: (yes|no)\s*$", out, re.M):
        raise RldError(f"rld status: no answer ({out.strip()[-200:] or 'no output'})")
    return RldStatus.from_text(out)


def require_status(adb) -> RldStatus:
    s = status(adb)
    if s is None:
        raise NotInstalled("ROTORLINK is not installed on these goggles.")
    return s


def log(adb, lines: int = 300) -> str:
    out = adb.shell(f"if [ -x {shq(c.RLD)} ]; then {c.RLD} log -n {int(lines)} 2>&1; fi") or ""
    old = _old_answer(out)
    return str(old.get("log") or "") if old is not None else out.rstrip("\n")


# --------------------------------------------------------------------------- #
# Changing (the control link)
# --------------------------------------------------------------------------- #
#: Seconds a request may take on the goggles (host/core/src/link.ts TIMEOUTS)
READ_S, START_S, STOP_S = 8, 30, 40


@contextmanager
def _link(adb, log: Log = lambda _s: None) -> "Iterator[Tuple[RldStatus, l.Link]]":
    """The goggles' status and a link to them, for one operation."""
    s = require_status(adb)
    if s.outdated:
        raise RldError(f"The goggles run ROTORLINK {s.version or s.rld}, which this Companion can only read.",
                       hint="Update it with the ROTORLINK app: run 'rotorlink app' or click "
                            "'Open the ROTORLINK app'.")
    name = f"rotorlink-{secrets.token_hex(8)}"
    try:
        pipe = adb.connect_server(f"{shq(c.LINK)} --socket {name}", f"listening {name}", name)
    except ServerNotReady as exc:
        if re.search(r"(^|\s)enforcing\s*$", exc.output):
            raise RldError(stayed_enforcing(firmware_version(adb)),
                           hint="Status and logs still work. Changing anything needs a firmware "
                                "the ROTORLINK app supports.") from exc
        raise RldError(str(exc)) from exc
    link = l.Link(pipe, on_progress=lambda step: log(f"  {step}"))
    try:
        link.hello(f"ROTORLINK Companion {__version__}", 10)
        yield s, link
    except (l.LinkError, OSError) as exc:
        raise RldError(str(exc)) from exc
    finally:
        link.close()


def config_get(adb, mod: str) -> Dict[str, str]:
    with _link(adb) as (_s, link):
        return _config(link, mod)


def _config(link: l.Link, mod: str) -> Dict[str, str]:
    r = link.request(l.R_GET_CONFIG, l.f_str(1, mod), f"read the settings of {mod}", READ_S)
    return _settings(l.get_msg(l.get_msg(r, l.A_CONFIG), 1), 2)


def _settings(msg: dict, fno: int) -> Dict[str, str]:
    pairs = (l.parse(x) for x in msg.get(fno, []))
    return {l.get_str(p, 1): l.get_str(p, 2) for p in pairs}


#: What the goggles take (device/core/link/nanopb.options); more goes unanswered there
SETTINGS_MAX, KEY_MAX, VALUE_MAX = 32, 39, 95


def config_set(adb, mod: str, values: Dict[str, str]) -> dict:
    """Save settings of one mod; the answer's ``reload`` says whether a running session must reload."""
    if not values:
        raise RldError("Nothing to set.", hint="Give settings as key=value.")
    if len(values) > SETTINGS_MAX:
        raise RldError(f"Too many settings at once: at most {SETTINGS_MAX}.")
    for k, v in values.items():
        if len(k.encode()) > KEY_MAX or len(str(v).encode()) > VALUE_MAX:
            raise RldError(f"The setting {k[:KEY_MAX]} is too long for the goggles "
                           f"(at most {VALUE_MAX} bytes).")
    body = l.f_str(1, mod) + b"".join(
        l.f_bytes(2, l.f_str(1, k) + l.f_str(2, str(v))) for k, v in values.items())
    with _link(adb) as (s, link):
        r = link.request(l.R_SET_CONFIG, body, f"save the settings of {mod}", READ_S)
        reload = bool(l.get_int(l.get_msg(r, l.A_CONFIG_SET), 2))
        return {"ok": True, "mod": mod, "reload": reload and s.session_running, "config": _config(link, mod)}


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
    """Permissive until the next reboot, without ROTORLINK's own server: for goggles that have none
    installed (:mod:`.legacy`)."""
    if selinux_mode(adb) == "Permissive":
        return True
    adb.shell(devmem_script())
    for _ in range(30):
        if selinux_mode(adb) == "Permissive":
            return True
        time.sleep(timing["settle_s"])
    return False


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


def stop(adb, log: Log = lambda _s: None) -> None:
    """End the session: the stock UI comes back."""
    with _link(adb, log) as (_s, link):
        link.request(l.R_STOP, b"", "stop the mods", STOP_S)


def start(adb, log: Log = lambda _s: None, timeout_s: float = 90.0) -> Optional[RldStatus]:
    """(Re)start the session as at boot."""
    with _link(adb, log) as (s, link):
        log("starting the mods…")
        if s.session_running:
            link.request(l.R_STOP, b"", "stop the mods", STOP_S)
        link.request(l.R_START, b"", "start the mods", START_S)
    after = wait_healthy(adb, log, timeout_s)
    _check_healthy(after)
    return after


def restart(adb, log: Log = lambda _s: None, timeout_s: float = 90.0) -> Optional[RldStatus]:
    """Apply changed settings: a running session reloads its UI, anything else starts one."""
    ui = require_status(adb).ui_pid
    if not ui:
        return start(adb, log, timeout_s=timeout_s)
    with _link(adb, log) as (_s, link):
        log("reloading the mods…")
        link.request(l.R_RELOAD, b"", "reload the mods", READ_S)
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


def set_boot_mode(adb, mode: str, log: Log = lambda _s: None) -> RldStatus:
    """Start at power-on: ``on``, ``off``, or ``never`` (kill switch; a running session stops)."""
    if mode not in l.BOOT_MODES:
        raise RldError(f"Unknown boot mode {mode!r}.", hint="Use on, off or never.")
    with _link(adb, log) as (s, link):
        if mode == "on" and s.ram:
            raise RldError("A temporary install is running: end it first (restart the goggles), "
                           "then turn start at power-on on.")
        link.request(l.R_BOOT, l.f_varint(1, l.BOOT_MODES[mode]), "set start at power-on", STOP_S)
    log(f"start at power-on: {mode}")
    return require_status(adb)
