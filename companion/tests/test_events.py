"""The event bus and the multi-step progress reporter."""
from opendj.core.events import (
    EventBus,
    LogEvent,
    ProgressEvent,
    ProgressReporter,
    StatusEvent,
)


def test_subscribe_publish_unsubscribe():
    bus = EventBus()
    seen = []
    unsub = bus.subscribe(seen.append)
    bus.log("hello", level="warning", source="dev")
    bus.status("device", "connected", "a g3")
    assert isinstance(seen[0], LogEvent) and seen[0].message == "hello" and seen[0].level == "warning"
    assert isinstance(seen[1], StatusEvent) and seen[1].scope == "device" and seen[1].state == "connected"
    unsub()
    bus.log("after")
    assert len(seen) == 2                                    # no delivery after unsubscribe


def test_a_raising_subscriber_is_isolated():
    bus = EventBus()
    good = []
    bus.subscribe(lambda _ev: (_ for _ in ()).throw(RuntimeError("boom")))
    bus.subscribe(good.append)
    bus.log("still delivered")                               # must not raise
    assert len(good) == 1


def test_progress_percent_semantics():
    assert ProgressEvent(total=0).percent == -1             # indeterminate
    assert ProgressEvent(step=3, total=6).percent == 50
    assert ProgressEvent(step=1, total=6, done=True).percent == 100


def test_progress_reporter_emits_steps_and_finish():
    bus = EventBus()
    progress, logs = [], []
    bus.subscribe(lambda e: progress.append(e) if isinstance(e, ProgressEvent) else logs.append(e))
    p = ProgressReporter(bus, "install:sim_display", total=3)
    p.step("one")
    p.step("two")
    p.finish(ok=True, message="done")
    # finish() reports the last completed step count (2), not the total.
    assert [(e.step, e.done) for e in progress] == [(1, False), (2, False), (2, True)]
    assert progress[-1].ok is True
    assert any(e.message == "done" for e in logs)            # finish also logs
    assert all(isinstance(e, LogEvent) for e in logs)
