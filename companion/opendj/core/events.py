"""A tiny, thread-safe, framework-agnostic event bus.

The engine (device detection, deploy, streaming) runs on worker threads and
reports progress by publishing events. Front ends subscribe:

- the GUI wraps a subscription in a Qt signal so updates land on the UI thread;
- the web dashboard keeps the last events and streams them to the browser;
- the CLI just prints them.

Nothing here imports Qt, HTTP or the device layer, so it is safe everywhere.

Three event kinds cover everything OPENDJ needs to surface:

``LogEvent``      a line for the log view / file (level, message, source).
``ProgressEvent`` a step of a named operation (step/total + percent + message).
``StatusEvent``   a durable state change (device connected, plugin installed...).
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List


# --------------------------------------------------------------------------- #
# Event types
# --------------------------------------------------------------------------- #
@dataclass
class Event:
    """Base event. ``ts`` is wall-clock seconds (for ordering/age in the UI)."""
    ts: float = field(default_factory=time.time)

    @property
    def kind(self) -> str:
        return type(self).__name__

    def as_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items()}
        d["kind"] = self.kind
        return d


@dataclass
class LogEvent(Event):
    level: str = "info"          # debug | info | warning | error
    message: str = ""
    source: str = "opendj"       # which subsystem (device, media, plugin id...)


@dataclass
class ProgressEvent(Event):
    operation: str = ""          # e.g. "install:sim_display"
    step: int = 0                # 1-based current step (0 = indeterminate)
    total: int = 0               # total steps (0 = indeterminate)
    message: str = ""
    done: bool = False           # operation finished (success or failure)
    ok: bool = True              # meaningful only when done=True

    @property
    def percent(self) -> int:
        """0..100, or -1 for an indeterminate operation."""
        if self.done:
            return 100
        if self.total <= 0:
            return -1
        return max(0, min(100, round(100 * self.step / self.total)))


@dataclass
class StatusEvent(Event):
    scope: str = ""              # "device" | "plugin:<id>" | "stream" | "dashboard"
    state: str = ""              # free-form, e.g. "connected", "installed", "streaming"
    detail: str = ""             # one line of human context
    data: dict = field(default_factory=dict)   # structured extras for the API


# --------------------------------------------------------------------------- #
# The bus
# --------------------------------------------------------------------------- #
Subscriber = Callable[[Event], None]


class EventBus:
    """Fan-out of events to any number of subscribers.

    ``subscribe`` returns a zero-argument callable that unsubscribes. Publishing
    is thread-safe; a subscriber that raises is isolated (its exception is
    swallowed and reported once to stderr) so one bad listener cannot take down
    a worker thread mid-deploy.
    """

    def __init__(self) -> None:
        self._subs: List[Subscriber] = []
        self._lock = threading.RLock()

    def subscribe(self, callback: Subscriber) -> Callable[[], None]:
        with self._lock:
            self._subs.append(callback)

        def _unsub() -> None:
            with self._lock:
                try:
                    self._subs.remove(callback)
                except ValueError:
                    pass

        return _unsub

    def publish(self, event: Event) -> None:
        with self._lock:
            subs = list(self._subs)
        for cb in subs:
            try:
                cb(event)
            except Exception as exc:  # noqa: BLE001 - never let a listener break a worker
                import sys
                print(f"[opendj.events] subscriber error: {exc!r}", file=sys.stderr)

    # Convenience publishers -------------------------------------------------
    def log(self, message: str, level: str = "info", source: str = "opendj") -> None:
        self.publish(LogEvent(level=level, message=message, source=source))

    def status(self, scope: str, state: str, detail: str = "", **data) -> None:
        self.publish(StatusEvent(scope=scope, state=state, detail=detail, data=data))


class ProgressReporter:
    """Helper for a multi-step operation (e.g. the 6-step Sim Display install).

    Usage::

        p = ProgressReporter(bus, "install:sim_display", total=6)
        p.step("Enabling developer mode")
        ...
        p.step("Deploying receiver")
        ...
        p.finish(ok=True, message="Sim Display installed")

    Each ``step`` publishes a ``ProgressEvent`` *and* an ``info`` log line, so a
    front end that only watches logs still sees progress.
    """

    def __init__(self, bus: EventBus, operation: str, total: int = 0, source: str | None = None):
        self.bus = bus
        self.operation = operation
        self.total = total
        self.source = source or operation
        self._n = 0

    def step(self, message: str) -> None:
        self._n += 1
        self.bus.publish(ProgressEvent(operation=self.operation, step=self._n,
                                       total=self.total, message=message))
        prefix = f"[{self._n}/{self.total}] " if self.total else ""
        self.bus.log(prefix + message, level="info", source=self.source)

    def note(self, message: str, level: str = "info") -> None:
        """A sub-step message that does not advance the step counter."""
        self.bus.log("      " + message, level=level, source=self.source)

    def finish(self, ok: bool, message: str) -> None:
        self.bus.publish(ProgressEvent(operation=self.operation, step=self._n,
                                       total=self.total, message=message, done=True, ok=ok))
        self.bus.log(message, level="info" if ok else "error", source=self.source)
