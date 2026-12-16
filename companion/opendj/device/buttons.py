"""Read the goggles' buttons over adb, read-only.

:class:`ButtonReader` runs ``adb -s SERIAL shell getevent`` and turns each line
into an :class:`~opendj.osd.input.InputEvent` for the menu controller. It only
reads input events. It never enters service mode, writes nothing on the goggles
and changes no setting. If the goggles are not ready on adb (the Sim Display
receiver is not installed or running), it waits and tries again. It never makes
them ready itself.

The goggles are found through the caller's ``serial()`` callable, normally
:meth:`PluginContext.detect`. That snapshot has already applied the
``e3t_zv902`` gate (device-safety rule 1), so no other device is ever read.

**Assumptions** (see RE.md §8):

- ``getevent`` is on the goggles' path and the adb user may read
  ``/dev/input/*``. If not, the reader stops with ``state == "unavailable"``.
- The menu sees presses only while ``hook_overlay.so`` is loaded (Sim Display
  running), because the hook makes the UI's exclusive grab a no-op. Outside
  that time ``getevent`` may see nothing.

A PTY is requested (``shell -tt``) so ``getevent`` writes each event at once
instead of in 4 KiB blocks. A goggles adbd without PTY support falls back to a
plain shell.
"""
from __future__ import annotations

import subprocess
import threading
from typing import Callable, List, Optional

from ..core.subproc import no_window
from ..osd.input import InputEvent, parse_getevent_line

Log = Callable[[str], None]

RETRY_S = 3.0
_NOT_FOUND = ("not found", "no such file", "inaccessible or not found")
_NO_PTY = ("pty", "doesn't support")


def getevent_command(adb: str, serial: str, pty: bool = True) -> List[str]:
    return [adb, "-s", serial, "shell"] + (["-tt"] if pty else []) + ["getevent"]


class ButtonReader:
    """Streams goggles button events to ``on_event`` until :meth:`stop`.

    ``state``: ``stopped`` | ``waiting`` (no goggles on adb) | ``reading`` |
    ``unavailable`` (``getevent`` missing or refused; the reader has stopped).
    """

    def __init__(self, adb: str, serial: Callable[[], Optional[str]],
                 on_event: Callable[[InputEvent], None], log: Log = lambda _m: None,
                 retry_s: float = RETRY_S, popen=subprocess.Popen):
        self.adb = adb
        self._serial = serial
        self._on_event = on_event
        self._log = log
        self.retry_s = retry_s
        self._popen = popen
        self._halt = threading.Event()
        self._lock = threading.Lock()
        self._proc = None
        self._thread: Optional[threading.Thread] = None
        self._pty = True
        self.state = "stopped"
        self.detail = ""
        self.events = 0

    # -- lifecycle ----------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._halt.clear()
        self.state, self.detail = "waiting", "waiting for the goggles on adb"
        self._thread = threading.Thread(target=self._loop, name="opendj-buttons", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._halt.set()
        self._kill()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=3.0)
        self._thread = None
        if self.state != "unavailable":
            self.state, self.detail = "stopped", ""

    def _kill(self) -> None:
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:  # noqa: BLE001 - already gone, or would not exit
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    # -- the loop -----------------------------------------------------------
    def _loop(self) -> None:
        while not self._halt.is_set():
            try:
                serial = self._serial()
            except Exception as exc:  # noqa: BLE001 - a failed probe is "not ready yet"
                serial = None
                self.detail = f"device check failed: {exc}"
            if not serial:
                self.state = "waiting"
                self.detail = self.detail or "waiting for the goggles on adb"
                self._halt.wait(self.retry_s)
                continue
            outcome = self._read(serial)
            if outcome == "unavailable":
                self.state = "unavailable"
                self._log(f"goggles buttons: {self.detail}")
                return
            if outcome == "retry_no_pty":
                continue
            self.state, self.detail = "waiting", "button stream ended; retrying"
            self._halt.wait(self.retry_s)

    def _read(self, serial: str) -> str:
        cmd = getevent_command(self.adb, serial, self._pty)
        try:
            proc = self._popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, **no_window())
        except OSError as exc:
            self.detail = f"could not run adb: {exc}"
            return "unavailable"
        with self._lock:
            self._proc = proc
        if self._halt.is_set():          # stop() ran while this was starting
            self._kill()
        self.state, self.detail = "reading", f"reading buttons on {serial}"
        self._log(f"goggles buttons: reading on {serial}")
        other: List[str] = []
        seen = 0
        try:
            for raw in iter(proc.stdout.readline, b""):
                if self._halt.is_set():
                    break
                line = raw.decode("utf-8", "replace")
                ev = parse_getevent_line(line)
                if ev is None:
                    if len(other) < 20 and line.strip():
                        other.append(line.strip().lower())
                    continue
                self.events += 1
                seen += 1
                try:
                    self._on_event(ev)
                except Exception as exc:  # noqa: BLE001 - a menu bug must not end the reader
                    self._log(f"goggles buttons: handler error: {exc}")
        finally:
            self._kill()
            with self._lock:
                self._proc = None
        if self._halt.is_set():
            return "stopped"
        text = " ".join(other)
        if self._pty and seen == 0 and any(s in text for s in _NO_PTY):
            self._pty = False            # adbd without PTY support: plain shell instead
            return "retry_no_pty"
        if seen == 0 and any(s in text for s in _NOT_FOUND):
            self.detail = "getevent is not available on these goggles"
            return "unavailable"
        if seen == 0 and "permission denied" in text:
            self.detail = "the goggles refused to let adb read input events"
            return "unavailable"
        return "ended"
