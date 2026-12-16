"""A thin, safe wrapper around the ``adb`` executable.

Every adb call in OPENDJ goes through :class:`Adb`. That keeps three things in
one place: how adb is located, how commands are targeted at one serial, and the
small set of operations the deploy/stream code is allowed to use. The deploy
code depends only on this class's public interface
(``shell``/``exec_out``/``push``/``forward``/``devices``/``product_of``/``online``),
so tests drive the whole install flow against a drop-in fake with no hardware.

The ``find_goggles`` gate implements **device-safety rule 1** on the adb side:
a serial is used only if ``getprop ro.product.device`` is exactly ``e3t_zv902``.

Ported/cleaned from Shramko Goggles Link ``orchestrator/deploy_goggles3.py``
(the ``Adb`` class and ``find_adb``), AGPL-3.0.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from ..core.bundled import bundled_tool
from ..core.errors import DeviceNotFound, ToolNotFound, UnsupportedModel
from ..core.subproc import TEXT, no_window
from . import profiles

Runner = Callable[..., subprocess.CompletedProcess]

#: adb executables whose server this process already started. ``adb devices``
#: restarts a dead server on its own, so ``start-server`` is needed once, not on
#: every device poll.
_SERVER_STARTED: set = set()

_ADB_COMMON = [
    r"C:\platform-tools\adb.exe",
    r"C:\Android\platform-tools\adb.exe",
    str(Path.home() / "platform-tools" / "adb"),
    "/usr/local/bin/adb",
    "/usr/bin/adb",
    "/opt/platform-tools/adb",
]


def find_adb(explicit: Optional[str] = None) -> str:
    """Locate the adb executable: explicit → ``ROTORLINK_ADB``/``OPENDJ_ADB`` →
    the packaged app's own copy → PATH → common spots.

    Raises :class:`ToolNotFound` if nothing usable is found.
    """
    for c in [explicit, os.environ.get("ROTORLINK_ADB"), os.environ.get("OPENDJ_ADB")]:
        if c and Path(c).is_file():
            return str(Path(c))
    bundled = bundled_tool("adb")             # the packaged app's own copy
    if bundled:
        return bundled
    w = shutil.which("adb")
    if w:
        return w
    for c in _ADB_COMMON:
        if c and Path(c).is_file():
            return c
    raise ToolNotFound("adb")


class Adb:
    """adb bound to one optional serial. All methods are read-only unless named otherwise."""

    def __init__(self, adb: str, serial: Optional[str] = None, runner: Optional[Runner] = None):
        self.adb = adb
        self.serial = serial
        self._run_impl: Runner = runner or subprocess.run

    # -- low level ----------------------------------------------------------
    def _target(self) -> List[str]:
        return ["-s", self.serial] if self.serial else []

    def _run(self, args: List[str], timeout: int = 60, targeted: bool = True) -> subprocess.CompletedProcess:
        cmd = [self.adb] + (self._target() if targeted else []) + args
        return self._run_impl(cmd, capture_output=True, timeout=timeout, **TEXT, **no_window())

    # -- shell / exec -------------------------------------------------------
    def shell(self, cmd: str, check: bool = False, timeout: int = 60) -> str:
        """Run ``adb shell <cmd>`` and return stdout (text). ``check`` raises on non-zero."""
        r = self._run(["shell", cmd], timeout=timeout)
        if check and r.returncode != 0:
            raise RuntimeError(f"adb shell failed ({r.returncode}): {(r.stderr or r.stdout).strip()}")
        return r.stdout or ""

    def exec_out(self, cmd: str, timeout: int = 120) -> bytes:
        """Run ``adb exec-out <cmd>`` and return raw stdout bytes (for binary: dd, etc.)."""
        proc = self._run_impl([self.adb] + self._target() + ["exec-out", cmd],
                              capture_output=True, timeout=timeout, **no_window())
        return proc.stdout or b""

    # -- file / port (state-changing) ---------------------------------------
    def push(self, local, remote: str) -> None:
        r = self._run(["push", str(local), remote])
        if r.returncode == 0:
            return
        err = (r.stderr or r.stdout or "").strip()
        if "permission denied" in err.lower():
            # On DJI Goggles 3 while SELinux is enforcing, adbd's sync service
            # (u:r:adbd:s0) can get EACCES on /data/local/tmp while `adb shell`
            # runs as root (u:r:su:s0). Stream raw bytes over `adb shell -T`.
            data = Path(local).read_bytes()
            cmd = [self.adb] + self._target() + ["shell", "-T", f"cat > {shlex.quote(remote)}"]
            sr = self._run_impl(cmd, input=data, capture_output=True, timeout=120, **no_window())
            if sr.returncode == 0:
                return
            serr = sr.stderr.decode("utf-8", "replace") if isinstance(sr.stderr, bytes) else (sr.stderr or "")
            sout = sr.stdout.decode("utf-8", "replace") if isinstance(sr.stdout, bytes) else (sr.stdout or "")
            raise RuntimeError(f"adb push failed: {(serr or sout or err).strip()}")
        raise RuntimeError(f"adb push failed: {err}")

    def forward(self, port: int, remote_port: Optional[int] = None) -> None:
        target = port if remote_port is None else remote_port
        r = self._run(["forward", f"tcp:{port}", f"tcp:{target}"])
        if r.returncode != 0:
            raise RuntimeError(f"adb forward failed: {(r.stderr or r.stdout).strip()}")

    def remove_forward(self, port: int) -> None:
        self._run(["forward", "--remove", f"tcp:{port}"])

    # -- discovery ----------------------------------------------------------
    def devices(self) -> List[Tuple[str, str]]:
        """``[(serial, state)]`` from ``adb devices`` (state: device/offline/unauthorized)."""
        out = self._run(["devices"], targeted=False).stdout or ""
        result = []
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2:
                result.append((parts[0], parts[1]))
        return result

    def product_of(self, serial: str) -> str:
        """``ro.product.device`` of one device (read-only), or '' if it does not answer."""
        r = self._run_impl([self.adb, "-s", serial, "shell", "getprop ro.product.device"],
                           capture_output=True, timeout=10, **TEXT, **no_window())
        return (r.stdout or "").strip()

    def online(self) -> bool:
        return any(s == self.serial and st == "device" for s, st in self.devices())

    def find_goggles(self, allowed_products=profiles.SUPPORTED_PRODUCTS) -> str:
        """Serial of the single attached supported DJI headset (e3t_zv902 or e3t_zv300).

        Raises :class:`DeviceNotFound` if no adb device answers, or
        :class:`UnsupportedModel` if a device is present but is not supported.
        """
        devs = [s for s, st in self.devices() if st == "device"]
        if not devs:
            raise DeviceNotFound("No goggles are visible over adb yet.")
        allowed = set(allowed_products)
        matched = [s for s in devs if self.product_of(s) in allowed]
        if not matched:
            raise UnsupportedModel(
                "A device is connected over adb but it does not identify as DJI Goggles 3 or Goggles N3.")
        if len(matched) > 1:
            raise profiles.TwoGoggles(matched)
        self.serial = matched[0]
        return matched[0]

    # -- server -------------------------------------------------------------
    def start_server(self, force: bool = False) -> None:
        """Start the adb server (once per process unless ``force``)."""
        if not force and self.adb in _SERVER_STARTED:
            return
        if self._run(["start-server"], targeted=False, timeout=30).returncode == 0:
            _SERVER_STARTED.add(self.adb)

    def kill_server(self) -> None:
        self._run(["kill-server"], targeted=False, timeout=30)
        _SERVER_STARTED.discard(self.adb)
