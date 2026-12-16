"""The on-goggles menu engine: navigation, input, layout, controller, readouts, profiles."""
import dataclasses
import threading
import time

import pytest

from opendj.core.config import Config, OsdPrefs
from opendj.core.errors import OpendjError
from opendj.core.events import EventBus, StatusEvent
from opendj.core.pilot_profiles import BUILTIN, ProfileStore
from opendj.osd.controller import MenuController
from opendj.osd.fonts import FontStore
from opendj.osd.input import (
    KEY_BACK,
    OPEN,
    GestureDetector,
    InputEvent,
    KeyMap,
    KeyMapStore,
    parse_getevent_line,
)
from opendj.osd.menu import Action, Choice, Info, Key, Menu, Navigator, Number, Submenu, Toggle
from opendj.osd.readouts import Readouts, format_readouts, parse_items
from opendj.osd.render import MenuRenderer
from opendj.osd.stockfont import stock_font
from opendj.osd.surface import (
    FULL_FRAME,
    ImageSurface,
    Layer,
    OverlayHub,
    content_viewport,
    frame_rect_to_screen,
)
from opendj.osd.theme import MenuStyle, theme_for


def sample_menu(state):
    def sub():
        return Menu("Style", [Choice("Theme", options=[("a", "A"), ("b", "B"), ("c", "C")],
                                     get=lambda: state["theme"], set=lambda v: state.update(theme=v))])
    return lambda: Menu("OPENDJ", [
        Toggle("Stream", get=lambda: state["on"], set=lambda v: state.update(on=v)),
        Info("Firmware", value="01.00.1600"),
        Action("Disabled", enabled=False),
        Submenu("Style", build=sub),
        Number("Bitrate", get=lambda: state["mbit"], set=lambda v: state.update(mbit=v),
               lo=10, hi=50, step=5),
        Action("Stop", run=lambda: state.update(stopped=True), confirm="Press OK again to stop"),
    ])


def goto(nav, label):
    for _ in range(20):
        if nav.selected().label == label:
            return
        nav.handle(Key.DOWN)
    raise AssertionError(f"no item {label!r}")


@pytest.fixture
def state():
    return {"on": True, "theme": "a", "mbit": 45, "stopped": False}


# -- navigation -------------------------------------------------------------- #
def test_cursor_skips_disabled_and_wraps(state):
    nav = Navigator(sample_menu(state))
    nav.open()
    assert nav.selected().label == "Stream"
    nav.handle(Key.DOWN)
    nav.handle(Key.DOWN)
    assert nav.selected().label == "Style", "the disabled row is skipped"
    nav.handle(Key.UP)
    nav.handle(Key.UP)
    nav.handle(Key.UP)
    assert nav.selected().label == "Stop", "UP from the top wraps"


def test_toggle_choice_number_return_calls_not_side_effects(state):
    nav = Navigator(sample_menu(state))
    nav.open()
    res = nav.handle(Key.OK)
    assert res.call is not None and state["on"] is True, "the navigator only asks"
    res.call()
    assert state["on"] is False
    nav.handle(Key.DOWN)
    nav.handle(Key.DOWN)
    nav.handle(Key.DOWN)                                   # Bitrate
    nav.handle(Key.RIGHT).call()
    assert state["mbit"] == 50
    assert nav.handle(Key.RIGHT).call is None, "already at the top of the range"
    nav.handle(Key.LEFT).call()
    assert state["mbit"] == 45


def test_submenu_back_and_close(state):
    nav = Navigator(sample_menu(state))
    nav.open()
    goto(nav, "Style")
    nav.handle(Key.OK)
    v = nav.view()
    assert v.path == ["OPENDJ", "Style"] and v.title == "OPENDJ › Style"
    nav.handle(Key.LEFT).call()                            # previous choice wraps a -> c
    assert state["theme"] == "c"
    assert nav.handle(Key.BACK).closed is False
    assert nav.selected().label == "Style", "the parent keeps its cursor"
    assert nav.handle(Key.BACK).closed is True


def test_left_on_an_action_goes_back(state):
    nav = Navigator(sample_menu(state))
    nav.open()
    goto(nav, "Stop")                                      # an action
    assert nav.handle(Key.LEFT).closed is True
    nav.open()
    goto(nav, "Style")                                     # a submenu
    assert nav.handle(Key.LEFT).closed is True


def test_confirm_needs_a_second_ok_and_any_other_key_cancels(state):
    nav = Navigator(sample_menu(state))
    nav.open()
    nav.handle(Key.UP)                                     # Stop
    r = nav.handle(Key.OK)
    assert r.call is None and nav.view().message == "Press OK again to stop"
    nav.handle(Key.DOWN)
    nav.handle(Key.UP)
    assert nav.handle(Key.OK).call is None, "moving away cancelled the confirmation"
    r = nav.handle(Key.OK)
    assert r.call is not None
    r.call()
    assert state["stopped"]


def test_view_survives_a_broken_getter(state):
    def broken():
        raise RuntimeError("boom")
    nav = Navigator(lambda: Menu("X", [Info("Bad", value=broken), Toggle("T", get=broken)]))
    nav.open()
    assert [r.value for r in nav.view().rows] == ["?", "?"]


def test_menu_values_are_rebuilt_on_reload(state):
    nav = Navigator(sample_menu(state))
    nav.open()
    state["on"] = False
    nav.reload()
    assert nav.view().rows[0].value == "OFF"


# -- input ------------------------------------------------------------------- #
def test_parse_getevent_raw_and_labelled():
    ev = parse_getevent_line("/dev/input/event0: 0001 009e 00000001", t=1.0)
    assert ev == InputEvent("/dev/input/event0", 1, KEY_BACK, 1, 1.0)
    ev = parse_getevent_line("[   1234.567890] /dev/input/event2: 0001 0067 00000002", t=0)
    assert (ev.device, ev.code, ev.value) == ("/dev/input/event2", 103, 2)
    assert parse_getevent_line("/dev/input/event0: 0000 0000 00000000") is None      # EV_SYN
    assert parse_getevent_line("add device 1: /dev/input/event0") is None
    ev = parse_getevent_line("/dev/input/event0: EV_KEY       KEY_BACK             DOWN", t=0)
    assert (ev.code, ev.value) == (KEY_BACK, 1)


def _press(det, code, t, open_, hold=0.1):
    out = det.feed(InputEvent("/dev/input/event0", 1, code, 1, t), open_)
    out += det.feed(InputEvent("/dev/input/event0", 1, code, 0, t + hold), open_)
    return out


def test_double_back_opens_and_single_or_long_does_not():
    det = GestureDetector(KeyMap())
    assert _press(det, KEY_BACK, 0.0, False) == []
    assert _press(det, KEY_BACK, 0.3, False) == [OPEN]
    det = GestureDetector(KeyMap())
    _press(det, KEY_BACK, 0.0, False)
    assert _press(det, KEY_BACK, 1.0, False) == [], "too slow"
    det = GestureDetector(KeyMap())
    _press(det, KEY_BACK, 0.0, False, hold=1.6)            # the overlay hook's long press
    assert _press(det, KEY_BACK, 1.8, False) == []


def test_when_closed_other_buttons_are_ignored_and_when_open_they_map():
    det = GestureDetector(KeyMap())
    assert _press(det, 108, 0, False) == []
    assert _press(det, 108, 0, True) == [Key.DOWN]
    assert det.feed(InputEvent("e", 1, 108, 2, 0), True) == [Key.DOWN], "auto-repeat scrolls"
    assert det.feed(InputEvent("e", 1, 28, 2, 0), True) == [], "OK does not repeat"
    assert _press(det, KEY_BACK, 5, True) == [Key.BACK]


def test_keymap_learn_and_store_roundtrip(tmp_path):
    km = KeyMap()
    km.learn(Key.UP, 0x220)
    assert km.key_for(0x220) == Key.UP and km.key_for(103) is None
    store = KeyMapStore(tmp_path / "buttons.json")
    store.save(km)
    back = store.load()
    assert back.key_for(0x220) == Key.UP and back.learned and back.key_for(KEY_BACK) == Key.BACK
    (tmp_path / "buttons.json").write_text("{not json")
    assert store.load().key_for(103) == Key.UP, "a broken file falls back to the defaults"


# -- geometry + surfaces ------------------------------------------------------- #
def test_viewport_matches_the_encoder_fit():
    assert content_viewport(1920, 1080) == FULL_FRAME
    assert content_viewport(2560, 1440) == FULL_FRAME
    vp = content_viewport(3440, 1440)                       # 21:9 -> bars top and bottom
    assert vp.w == 1920 and vp.h == round(1440 * 1920 / 3440) and vp.y == (1080 - vp.h) // 2
    vp = content_viewport(1280, 1024)                       # 5:4 -> bars left and right
    assert vp.h == 1080 and vp.x == (1920 - vp.w) // 2


@pytest.mark.parametrize("screen,zoom", [((2560, 1440), 1.0), ((3440, 1440), 1.0),
                                         ((1920, 1080), 2.0), ((1280, 1024), 1.5)])
def test_frame_to_screen_round_trips_through_the_fit(screen, zoom):
    sw, sh = screen
    vp = content_viewport(sw, sh, zoom)
    rect = (vp.x + vp.w - 600, vp.y + 100, 560, 700)
    x, y, w, h = frame_rect_to_screen(rect, sw, sh, zoom)
    cw, ch = sw / max(zoom, 1), sh / max(zoom, 1)
    s = vp.w / cw
    back = (vp.x + (x - (sw - cw) / 2) * s, vp.y + (y - (sh - ch) / 2) * s, w * s, h * s)
    assert all(abs(a - b) < 1e-6 for a, b in zip(back, rect))
    assert 0 <= x and x + w <= sw + 1e-6


class _Sink:
    presents = True

    def __init__(self):
        self.shown, self.hidden = [], []

    def show(self, layer):
        self.shown.append(layer.id)

    def hide(self, layer_id):
        self.hidden.append(layer_id)

    def viewport(self):
        return None


def test_hub_replays_layers_to_a_late_sink_and_isolates_errors():
    hub = OverlayHub()
    assert not hub.presenting
    hub.show(Layer("menu", stock_font().glyph(65).canvas, 0, 0))

    class Broken(_Sink):
        def show(self, layer):
            raise RuntimeError("x")
    hub.attach(Broken())
    sink = _Sink()
    detach = hub.attach(sink)
    assert sink.shown == ["menu"] and hub.presenting
    hub.hide("menu")
    assert sink.hidden == ["menu"]
    detach()
    hub.show(Layer("osd:stats", stock_font().glyph(65).canvas, 0, 0))
    assert sink.shown == ["menu"]


def test_renderer_places_the_panel_on_the_right_inside_the_viewport(state):
    nav = Navigator(sample_menu(state))
    nav.open()
    r = MenuRenderer(stock_font(), theme_for("midnight"), MenuStyle(width=560, margin=40))
    vp = content_viewport(3440, 1440)
    layer = r.render(nav.view(), vp)
    x, y, w, h = layer.rect
    assert x + w == vp.x + vp.w - 40 and vp.y <= y and y + h <= vp.y + vp.h
    left = MenuRenderer(stock_font(), theme_for("midnight"), MenuStyle(side="left")).render(nav.view(), vp)
    assert left.x == vp.x + 40


def test_renderer_scrolls_long_menus_around_the_cursor():
    assert MenuRenderer.window(5, 2, 10) == (0, 5)
    assert MenuRenderer.window(30, 0, 10) == (0, 10)
    assert MenuRenderer.window(30, 15, 10) == (10, 20)
    assert MenuRenderer.window(30, 29, 10) == (20, 30)
    items = [Info(f"Item {i}") for i in range(40)]
    nav = Navigator(lambda: Menu("Long", items))
    nav.open()
    r = MenuRenderer(stock_font(), theme_for("midnight"), MenuStyle())
    layer = r.render(nav.view(), FULL_FRAME)
    assert layer.canvas.height <= 1080 - 2 * 40


def test_row_split_keeps_the_label_readable():
    r = MenuRenderer(stock_font(), theme_for("midnight"), MenuStyle(width=420))
    from opendj.osd.menu import Row
    label, value = r.split(Row("Profile", "Low latency extended", "choice", True, True), 420)
    assert label == "Profile", "the label is not cut while the value can shrink"


# -- controller --------------------------------------------------------------- #
@pytest.fixture
def controller(tmp_path, state):
    bus = EventBus()
    hub = OverlayHub()
    img = ImageSurface()
    hub.attach(img)
    prefs = OsdPrefs()
    c = MenuController(bus, hub, FontStore(tmp_path / "fonts"), lambda: prefs, sample_menu(state),
                       run_async=False)
    c._test = dict(bus=bus, hub=hub, img=img, prefs=prefs)
    return c


def test_controller_open_navigate_change_close(controller, state):
    events = []
    controller.bus.subscribe(lambda e: events.append(e) if isinstance(e, StatusEvent) else None)
    controller.open()
    assert [layer.id for layer in controller.hub.layers()] == ["menu"]
    controller.press(Key.OK)                                # toggle Stream (runs inline here)
    assert state["on"] is False
    assert controller.view().message.startswith("✓")
    controller.press(Key.BACK)
    assert not controller.is_open and controller.hub.layers() == []
    assert [(e.scope, e.state) for e in events if e.scope == "menu"] == [("menu", "open"), ("menu", "closed")]


def test_controller_shows_an_error_message_instead_of_crashing(tmp_path):
    def fail():
        raise OpendjError("The goggles did not answer.")
    c = MenuController(EventBus(), OverlayHub(), FontStore(tmp_path), lambda: OsdPrefs(),
                       lambda: Menu("X", [Action("Go", run=fail)]), run_async=False)
    c.open()
    c.press(Key.OK)
    assert c.view().message == "The goggles did not answer."
    assert c.is_open


def test_controller_ignores_keys_while_a_change_runs_except_back(tmp_path):
    started, release = threading.Event(), threading.Event()
    hits = []

    def slow():
        started.set()
        release.wait(5)
        hits.append(1)
    c = MenuController(EventBus(), OverlayHub(), FontStore(tmp_path), lambda: OsdPrefs(),
                       lambda: Menu("X", [Action("Slow", run=slow), Info("Other")]))
    c.open()
    c.press(Key.OK)
    assert started.wait(5)
    assert c.view().busy
    c.press(Key.DOWN)
    assert c.view().cursor == 0, "keys are ignored while busy"
    release.set()
    for _ in range(100):
        if not c.view().busy:
            break
        time.sleep(0.02)
    assert hits == [1] and not c.view().busy


def test_controller_redraws_on_status_events_and_restyles(controller, state):
    controller.open()
    state["on"] = False
    controller.bus.status("plugin:sim_display", "stopped")
    assert controller.view().rows[0].value == "OFF"
    first = controller.hub.layers()[0].canvas
    controller._test["prefs"].theme = "amber"
    controller.bus.status("osd", "style")
    assert controller.hub.layers()[0].canvas != first


def test_controller_feeds_raw_events_through_the_gesture(controller):
    ev = lambda code, v, t: InputEvent("/dev/input/event0", 1, code, v, t)  # noqa: E731
    for e in (ev(KEY_BACK, 1, 0), ev(KEY_BACK, 0, .1), ev(KEY_BACK, 1, .3), ev(KEY_BACK, 0, .4)):
        controller.feed(e)
    assert controller.is_open
    controller.feed(ev(108, 1, 1.0))                        # KEY_DOWN
    assert controller.view().rows[controller.view().cursor].label == "Firmware"
    controller.feed(ev(108, 1, 1.1))
    assert controller.view().rows[controller.view().cursor].label == "Style", "disabled row skipped"


def test_bad_font_pack_falls_back_and_warns_once(controller):
    logs = []
    controller.bus.subscribe(lambda e: logs.append(e) if getattr(e, "level", "") == "warning" else None)
    controller._test["prefs"].font = "missing-pack"
    controller.open()
    assert controller.hub.layers()[0].id == "menu"
    assert "not installed" in controller.font_warning
    controller.press(Key.DOWN)
    assert len(logs) == 1


# -- readouts ------------------------------------------------------------------ #
def test_format_readouts_from_deltas():
    prev = dict(frames_sent=0, bytes_sent=0)
    now = dict(frames_sent=100, bytes_sent=5_000_000, rtt_ms=3.4, decode_us=4100, dropped=2, pose_hz=100)
    out = format_readouts(parse_items("fps,bitrate,link,decode,dropped,headtrack,bogus"), now, prev, 1.0)
    assert out == ["100 fps", "40.0 Mb", "3 ms", "dec 4.1", "drop 2", "HT 100 Hz"]
    assert format_readouts(["fps", "bitrate"], now, None, 0) == [], "no rate without a previous poll"
    untunneled = dict(now, convert_us=2300)
    assert format_readouts(["decode"], untunneled, prev, 1.0) == ["dec 4.1+2.3"]


def test_readouts_show_only_while_streaming_and_enabled(tmp_path):
    hub = OverlayHub()
    prefs = dataclasses.replace(OsdPrefs(), readouts=True)
    tel = {"streaming": True, "frames_sent": 0, "bytes_sent": 0, "rtt_ms": 2}
    r = Readouts(hub, FontStore(tmp_path), lambda: prefs, lambda: tel)
    r.tick(now_t=0)
    assert [layer.id for layer in hub.layers()] == ["osd:stats"]
    tel = dict(tel, streaming=False)
    r._telemetry = lambda: tel
    r.tick(now_t=1)
    assert hub.layers() == []


# -- profiles ------------------------------------------------------------------ #
def test_profiles_apply_save_delete(tmp_path):
    store = ProfileStore(tmp_path / "profiles.json")
    cfg = Config()
    assert [p.id for p in store.list()] == [p.id for p in BUILTIN]
    changed = store.apply("light", cfg)
    assert cfg.stream.fps == 60 and cfg.profile == "light" and set(changed) == {"fps", "mbit"}
    cfg.osd.theme = "amber"
    mine = store.save_current(cfg, "My Sim")
    assert mine.id == "my-sim" and store.get("my-sim").osd["theme"] == "amber"
    assert store.save_current(cfg, "My Sim").id == "my-sim-2"
    cfg2 = Config()
    store.apply("my-sim", cfg2)
    assert cfg2.osd.theme == "amber" and cfg2.stream.fps == 60
    store.delete("my-sim")
    with pytest.raises(KeyError):
        store.get("my-sim")
    with pytest.raises(ValueError):
        store.delete("default")


def test_profile_values_go_through_config_validation(tmp_path):
    store = ProfileStore(tmp_path / "profiles.json")
    (tmp_path / "profiles.json").write_text(
        '{"profiles": [{"id": "x", "name": "X", "stream": {"fps": 9999, "mbit": "lots"}, '
        '"osd": {"opacity": 5, "theme": "amber"}}]}')
    cfg = Config()
    store.apply("x", cfg)
    assert cfg.stream.fps == 100 and cfg.stream.mbit == 40.0, "out-of-range values are ignored"
    assert cfg.osd.opacity == 92 and cfg.osd.theme == "amber"
