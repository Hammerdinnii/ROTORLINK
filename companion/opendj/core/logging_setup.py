"""Logging that feeds the file, the console and the web dashboard from one place.

OPENDJ's subsystems report through the :class:`~opendj.core.events.EventBus`
(progress, status and log events). This module attaches *sinks* to a bus:

- :class:`LogRing`   — a bounded, thread-safe in-memory buffer of recent events
                       the dashboard polls (``/api/logs``);
- a file writer      — appends log lines to a dated file under the log dir;
- an optional console printer for the CLI.

It also bridges the standard :mod:`logging` module into the bus, so warnings
from libraries (pyusb, etc.) surface in the same stream instead of vanishing.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable, List, Optional

from .events import Event, EventBus, LogEvent, ProgressEvent, StatusEvent

_LEVEL = {"debug": 10, "info": 20, "warning": 30, "error": 40}


class LogRing:
    """A bounded ring buffer of recent events, safe to read from any thread.

    The dashboard reads :meth:`recent` to render the log panel and to show the
    latest progress/status without holding an open connection.
    """

    def __init__(self, capacity: int = 2000) -> None:
        self._buf: deque = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._seq = 0

    def _append(self, event: Event) -> None:
        with self._lock:
            self._seq += 1
            self._buf.append((self._seq, event))

    def attach(self, bus: EventBus) -> Callable[[], None]:
        return bus.subscribe(self._append)

    def recent(self, limit: int = 200, after: int = 0, kinds: Optional[tuple] = None) -> List[dict]:
        """Up to ``limit`` events with sequence > ``after`` (for incremental polling)."""
        with self._lock:
            items = [(seq, ev) for seq, ev in self._buf if seq > after]
        if kinds:
            items = [(seq, ev) for seq, ev in items if ev.kind in kinds]
        items = items[-limit:]
        out = []
        for seq, ev in items:
            d = ev.as_dict()
            d["seq"] = seq
            out.append(d)
        return out

    @property
    def last_seq(self) -> int:
        with self._lock:
            return self._seq


@dataclass
class LoggingHandle:
    """What :func:`setup_logging` returns; keep it alive for the app's lifetime."""
    ring: LogRing
    log_path: Optional[Path]
    detach: Callable[[], None]

    def close(self) -> None:
        self.detach()


_LINE_FMT = "{ts} {level:<7} {source:<14} {msg}"


def _format_line(ev: LogEvent) -> str:
    return _LINE_FMT.format(
        ts=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ev.ts)),
        level=ev.level.upper(),
        source=ev.source,
        msg=ev.message,
    )


def _format_event(ev: Event) -> Optional[str]:
    """Human line for the console/file, or None to skip (e.g. redundant progress)."""
    if isinstance(ev, LogEvent):
        return _format_line(ev)
    if isinstance(ev, StatusEvent):
        return f"{time.strftime('%H:%M:%S')} STATUS  {ev.scope:<14} {ev.state} {ev.detail}".rstrip()
    if isinstance(ev, ProgressEvent) and ev.done:
        return f"{time.strftime('%H:%M:%S')} {'DONE' if ev.ok else 'FAIL':<7} {ev.operation:<14} {ev.message}"
    return None


class _BusLogBridge(logging.Handler):
    """Routes stdlib logging records into the EventBus as LogEvents."""

    _PY_LEVEL = {logging.DEBUG: "debug", logging.INFO: "info",
                 logging.WARNING: "warning", logging.ERROR: "error", logging.CRITICAL: "error"}

    def __init__(self, bus: EventBus) -> None:
        super().__init__()
        self._bus = bus

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = self._PY_LEVEL.get(record.levelno, "info")
            self._bus.publish(LogEvent(level=level, message=record.getMessage(),
                                       source=record.name))
        except Exception:  # noqa: BLE001 - logging must never raise
            pass


def setup_logging(
    bus: EventBus,
    log_dir: Optional[Path] = None,
    console: bool = False,
    level: str = "info",
    capacity: int = 2000,
    bridge_stdlib: bool = True,
) -> LoggingHandle:
    """Attach ring + file (+ optional console) sinks to ``bus`` and return a handle.

    ``level`` filters what reaches the file and console; the ring keeps everything
    (the dashboard can filter client-side). Safe to call once at start-up.
    """
    min_level = _LEVEL.get(level, 20)
    ring = LogRing(capacity)
    detachers: List[Callable[[], None]] = [ring.attach(bus)]

    log_path: Optional[Path] = None
    file_handler: Optional[RotatingFileHandler] = None
    if log_dir is not None:
        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"opendj-{time.strftime('%Y%m%d')}.log"
        file_handler = RotatingFileHandler(
            log_path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        file_handler.setFormatter(logging.Formatter("%(message)s"))

    def _sink(ev: Event) -> None:
        if isinstance(ev, LogEvent) and _LEVEL.get(ev.level, 20) < min_level:
            return
        line = _format_event(ev)
        if not line:
            return
        if file_handler is not None:
            record = logging.LogRecord("opendj", logging.INFO, "", 0, line, (), None)
            file_handler.handle(record)
        if console:
            print(line, flush=True)

    detachers.append(bus.subscribe(_sink))

    stdlib_handler: Optional[_BusLogBridge] = None
    if bridge_stdlib:
        stdlib_handler = _BusLogBridge(bus)
        stdlib_handler.setLevel(logging.WARNING)
        logging.getLogger().addHandler(stdlib_handler)

    def _detach() -> None:
        for d in detachers:
            d()
        if stdlib_handler is not None:
            logging.getLogger().removeHandler(stdlib_handler)
        if file_handler is not None:
            try:
                file_handler.close()
            except Exception:  # noqa: BLE001
                pass

    return LoggingHandle(ring=ring, log_path=log_path, detach=_detach)
