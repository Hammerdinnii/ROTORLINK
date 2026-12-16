"""The Companion window, driven headless: plugin cards, the banner, adding a shared plugin.

Skipped where PySide6 (or the libraries Qt needs) is not installed; the app
builds in CI also open the window (packaging/smoke_test.py).
"""
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtCore import QMimeData, QUrl  # noqa: E402
from PySide6.QtWidgets import QDialog, QPushButton  # noqa: E402
from test_plugin_manage import write_plugin, zip_folder  # noqa: E402

from opendj.core.config import AppContext  # noqa: E402
from opendj.core.events import EventBus  # noqa: E402
from opendj.device.detect import DeviceState  # noqa: E402
from opendj.plugins import build_registry, external  # noqa: E402
from opendj.plugins.context import PluginContext  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from opendj.gui.theme import QSS
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    app.setStyleSheet(QSS)
    return app


def wait_for(app, cond, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def make_window(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path / "home"))
    made = []

    def make(state=None):
        from opendj.gui.main_window import MainWindow
        ctx = AppContext.build()
        bus = EventBus()
        pctx = PluginContext(ctx.config, ctx.paths, bus)
        pctx.detect = lambda *a, **k: state or DeviceState()
        w = MainWindow(ctx, bus, pctx, build_registry(pctx))
        w.errors = []
        w._error = lambda exc, title="OPENDJ": w.errors.append(getattr(exc, "message", str(exc)))
        w.resize(1200, 800)
        w.show()
        assert wait_for(qapp, lambda: w._last_statuses is not None and not w._detecting)
        made.append(w)
        return w

    yield make
    for w in made:
        w._timer.stop()
        w.close()


def buttons(card):
    # Qt shows a widget added to a visible layout at the next event-loop pass
    QtWidgets.QApplication.processEvents()
    return [b.text() for b in card.findChildren(QPushButton) if b.isVisible()]


def settle(app, w):
    """Wait for the running operation and the next device poll to finish."""
    assert wait_for(app, lambda: not w._busy and not w.registry.busy)
    w._poll_device()
    assert wait_for(app, lambda: not w._detecting)


def test_every_plugin_gets_a_card_with_the_right_button(qapp, make_window):
    w = make_window()
    assert list(w._plugin_cards) == [p.id for p in w.registry.all()]
    assert buttons(w._plugin_cards["sim_display"]) == ["Manage in the app…"]   # the pcdisplay mod
    assert buttons(w._plugin_cards["dji_ui_theme"]) == ["Customize…"]          # PC-side studio only
    native = w._plugin_cards["native_video"]                 # research: nothing to press
    assert native.pill.text() == "Research" and buttons(native) == []
    assert w._nav["menu"].text() == "Menu && fonts"            # shown as "Menu & fonts"
    for key in ("stream", "menu", "goggles", "activity", "plugins"):
        w._go(key)
        assert w.stack.currentWidget() is w._pages[key] and w._nav[key].isChecked()


@pytest.mark.parametrize("state, title", [
    (DeviceState(adb_available=False, usb_available=False), "can't look for goggles"),
    (DeviceState(), "Connect your goggles"),
    (DeviceState(present=True, supported=True, service_mode_needed=True, usb_available=True,
                 model_name="DJI Goggles 3"), "DJI Goggles 3 found"),
])
def test_the_banner_says_what_to_do_next(qapp, make_window, state, title):
    w = make_window(state)
    assert w.banner.isVisible() and title in w.banner_title.text()
    assert w.banner_btn.isVisible() == state.present


def test_the_banner_goes_when_the_goggles_are_ready(qapp, make_window):
    w = make_window(DeviceState(present=True, adb_ready=True, supported=True, adb_available=True,
                                model_name="DJI Goggles 3", firmware_version="01.00.1600"))
    assert not w.banner.isVisible()
    assert (w.side_title.text(), w.side_sub.text()) == ("DJI Goggles 3", "Ready · 01.00.1600")


def test_add_install_uninstall_and_remove_a_shared_plugin(qapp, make_window, tmp_path, monkeypatch):
    from opendj.gui import main_window
    w = make_window()
    archive = zip_folder(write_plugin(tmp_path / "src"), tmp_path / "lap-timer.zip", prefix="lap-timer/")
    monkeypatch.setattr(main_window.ReviewPluginDialog, "exec", lambda self: QDialog.Accepted)

    w._add_plugin(str(archive))
    assert w.errors == [] and "Added Lap Timer" in w.status_msg.text()
    settle(qapp, w)
    card = w._plugin_cards["lap_timer"]
    assert card.pill.text() == "Not installed" and "Install" in buttons(card)

    w._run_op("lap_timer", "install")                          # PC-side: no risk question
    settle(qapp, w)
    assert w.registry.status("lap_timer").installed
    assert "Uninstall" in buttons(w._plugin_cards["lap_timer"])

    monkeypatch.setattr(w, "_confirm", lambda *a, **k: True)
    w._manage("lap_timer", "remove")                           # still installed: refused
    assert w.errors and "Uninstall" in w.errors[-1] and "lap_timer" in w._plugin_cards

    monkeypatch.setattr(w, "_confirm_uninstall", lambda *a: True)
    w._run_op("lap_timer", "uninstall")
    settle(qapp, w)
    w._manage("lap_timer", "remove")
    assert "lap_timer" not in w._plugin_cards
    assert not (external.plugins_dir(w.pctx.paths) / "lap_timer").exists()


def test_a_plugin_waiting_for_review_is_trusted_from_its_card(qapp, make_window, monkeypatch):
    from opendj.core.config import AppPaths
    from opendj.gui import main_window
    write_plugin(external.plugins_dir(AppPaths.resolve()) / "lap_timer")
    w = make_window()
    card = w._plugin_cards["lap_timer"]
    assert card.pill.text() == "Needs review" and buttons(card) == ["Review and trust…"]
    monkeypatch.setattr(main_window.ReviewPluginDialog, "exec", lambda self: QDialog.Accepted)
    w._manage("lap_timer", "review")
    settle(qapp, w)
    assert w.registry.get("lap_timer").available()[0]
    assert "Install" in buttons(w._plugin_cards["lap_timer"])

    w._manage("lap_timer", "untrust")
    settle(qapp, w)
    assert w._plugin_cards["lap_timer"].pill.text() == "Needs review"


def test_a_bad_zip_is_refused_with_a_message(qapp, make_window, tmp_path):
    w = make_window()
    (tmp_path / "notes.zip").write_bytes(b"not a zip")
    w._add_plugin(str(tmp_path / "notes.zip"))
    assert w.errors and "not a plugin folder or a .zip" in w.errors[-1]


def test_dropping_one_folder_or_zip_adds_it(qapp, make_window, tmp_path):
    w = make_window()
    folder = write_plugin(tmp_path / "src")
    (tmp_path / "notes.txt").write_text("x")

    def mime(*paths):
        m = QMimeData()
        m.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
        return m

    assert w._dropped_plugin(mime(folder)) == str(folder)
    assert w._dropped_plugin(mime(tmp_path / "a.ZIP")) is not None
    assert w._dropped_plugin(mime(tmp_path / "notes.txt")) is None
    assert w._dropped_plugin(mime(folder, folder)) is None


def test_stream_card_pip_hint(qapp, make_window):
    w = make_window()
    panel = w.stream_panel
    panel.sync()
    assert not panel.pip_btn.isEnabled()                                # PiP not installed
    assert "adds no program to the goggles" in panel.pip_hint.text()
    w.pctx.record_installed("pip", True, name="Picture-in-picture")
    panel.sync()
    assert panel.pip_btn.isEnabled() and not hasattr(panel, "pip_goggles")


READY = DeviceState(present=True, adb_ready=True, supported=True, adb_available=True, serial="FAKEZV902",
                    model_name="DJI Goggles 3", firmware_version="01.00.1600")


def test_the_goggles_page_shows_rotorlink_from_rld(qapp, make_window, monkeypatch):
    from fake_adb import FakeAdb

    from opendj.plugins.context import PluginContext

    adb = FakeAdb()
    adb.rld_installed = adb.armed = True
    monkeypatch.setattr(PluginContext, "adb_for", lambda self, st: adb)
    w = make_window(READY)
    assert wait_for(qapp, lambda: w._last_rld is not None)
    assert w.boot_pill.text() == "mods stopped" and "ROTORLINK 0.5.0: pcdisplay" in w.boot_detail.text()
    assert w.session_btn.text() == "Start the mods" and w.session_btn.isEnabled()
    assert w.boot_mode.currentData() == "on" and w.legacy_btn.isEnabled()
    card = w._plugin_cards["sim_display"]
    assert card.pill.text() == "Installed" and "Start" in buttons(card)

    adb.rld_installed = False
    w.pctx.invalidate_detect()
    settle(qapp, w)
    assert w.boot_pill.text() == "not installed" and not w.session_btn.isEnabled()


def test_open_the_app_and_hand_the_goggles_over(qapp, make_window, monkeypatch):
    from opendj.platform import webapp

    opened = []
    url = "http://127.0.0.1:47391/ROTORLINK/"
    monkeypatch.setattr(webapp, "serve", lambda: webapp.Launch(url, True, True))
    monkeypatch.setattr(webapp, "open_browser", lambda u: opened.append(u) or True)
    w = make_window(READY)
    assert w.side_app_btn.text() == "Open the ROTORLINK app" and w.app_btn.text() == "Open the ROTORLINK app"

    monkeypatch.setattr(w, "_ask_hand_off", lambda: None)              # cancelled: nothing happens
    w._open_app()
    assert opened == [] and not w.pctx.handed_off

    monkeypatch.setattr(w, "_ask_hand_off", lambda: True)
    w._plugin_cards["sim_display"].on_manage("sim_display", "app")      # the card's "Manage in the app…"
    assert opened == [url] and w.pctx.handed_off
    assert "with the ROTORLINK app" in w.banner_title.text() and w.banner.isVisible()
    assert w.banner_btn.text() == "Take the goggles back" and not w.take_back_btn.isHidden()
    assert w.boot_pill.text() == "with the app"

    w.banner_btn.click()
    assert not w.pctx.handed_off and w.take_back_btn.isHidden()


def test_legacy_cleanup_lists_first_and_removes_only_after_confirming(qapp, make_window, monkeypatch):
    from fake_adb import FakeAdb

    from opendj.gui import main_window
    from opendj.plugins.context import PluginContext

    adb = FakeAdb()
    adb.add_file("/data/opendj/config.json")
    monkeypatch.setattr(PluginContext, "adb_for", lambda self, st: adb)
    monkeypatch.setattr(PluginContext, "open_goggles", lambda self, log=None, state=None: adb)
    monkeypatch.setattr(main_window.QMessageBox, "information", lambda *a, **k: None)
    w = make_window(READY)
    asked = []
    monkeypatch.setattr(w, "_confirm", lambda title, text, yes, danger=False: asked.append(text) or False)
    w._run_legacy_scan()
    assert wait_for(qapp, lambda: asked and not w._busy)
    assert "/data/opendj" in asked[0] and "/data/opendj/config.json" in adb.files

    monkeypatch.setattr(w, "_confirm", lambda *a, **k: True)
    w._run_legacy_scan()
    assert wait_for(qapp, lambda: "/data/opendj/config.json" not in adb.files)
    assert wait_for(qapp, lambda: "1 removed" in w.status_msg.text())
