"""The ROTORLINK Companion main window.

A sidebar and five pages:

* **Plugins**, the home page: a card per plugin with the one or two buttons that
  make sense now (Install; Start or Stop, and Uninstall), and **Add plugin** for
  plugins someone shared (a folder or a ``.zip``, also by dropping it on the
  window). A shared plugin is reviewed and trusted before anything in it runs;
* **Stream**: source, bitrate, key frame and picture-in-picture;
* **Menu & fonts**: work the on-goggles menu from the PC; font packs;
* **Goggles**: what is connected, the read-only check, the mods ROTORLINK runs
  there (start, stop, start at power-on) and the 0.4 leftovers;
* **Activity**: the live log.

The sidebar always shows whether the goggles are connected and opens the
ROTORLINK web app (served by this PC: it installs, updates and removes the mods);
the status bar at the bottom shows what is running and how far it got, whatever
page is open.

Threading model
---------------
Nothing that can block runs on the UI thread. Device polling and every
Install/Uninstall/Start/Stop run on a plain daemon thread. Those workers report
only through the shared :class:`~opendj.core.events.EventBus`; a :class:`BusBridge`
(a ``QObject`` living on the UI thread) turns each event into a Qt signal, so the
cross-thread hop is a queued signal emission — the documented-safe way to touch
widgets from another thread. The engine code stays completely Qt-free.

Adding, trusting and removing a third-party plugin only reads and copies files
and runs on the UI thread; the plugin's own code first runs when the registry
loads it after it is trusted.
"""
from __future__ import annotations

import html
import json
import threading
import time
import webbrowser
from pathlib import Path
from typing import Dict, Optional, Tuple

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFontDatabase, QGuiApplication, QPixmap, QTextCursor
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.errors import FilesKeptOnUnverifiedFirmware, OpendjError
from ..core.events import Event, LogEvent, ProgressEvent, StatusEvent
from ..device.auto_connect import AutoConnectController
from ..plugins import external, manage
from ..version import __version__
from .icons import app_icon_image
from .plugin_cards import BUSY_TEXT, PluginCard, PluginGrid, repolish, set_class
from .plugin_dialogs import NewPluginDialog, ReviewPluginDialog

LOG_COLORS = {"debug": "#5b6673", "info": "#cdd6e0", "warning": "#e3b341", "error": "#f26b6b"}
DOCS_PLUGINS = "https://github.com/hammerdinnii/rotorlink/blob/main/docs/legacy/PLUGINS.md"
DOCS_SAFETY = "https://github.com/hammerdinnii/rotorlink/blob/main/docs/safety.md"
LINK = "color:#79b4ff; text-decoration:none"

PAGES = (("plugins", "Plugins"), ("stream", "Stream"), ("menu", "Menu & fonts"),
         ("goggles", "Goggles"), ("activity", "Activity"))

__all__ = ["MainWindow", "BusBridge", "CheckDialog", "repolish", "set_class", "use_monospace"]


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
_MONO_PREFERRED = ("SF Mono", "Menlo", "Consolas", "Cascadia Mono", "DejaVu Sans Mono",
                   "Liberation Mono")


def use_monospace(w: QWidget) -> None:
    """Give ``w`` an installed fixed-width font. The theme's font list is not
    reliably honoured, and reports line up in columns only in a monospace font."""
    installed = set(QFontDatabase.families())
    family = next((f for f in _MONO_PREFERRED if f in installed),
                  QFontDatabase.systemFont(QFontDatabase.FixedFont).family())
    w.setStyleSheet(f'font-family: "{family}";')


def _label(text: str = "", cls: str = "", wrap: bool = False, name: str = "") -> QLabel:
    lab = QLabel(text)
    if cls:
        set_class(lab, cls)
    if name:
        lab.setObjectName(name)
    lab.setWordWrap(wrap)
    return lab


class ClickableFrame(QFrame):
    clicked = Signal()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class ElidedLabel(QLabel):
    """One line that ends in "…" when it does not fit; the whole text is the tooltip."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 - Qt naming
        self._full = text or ""
        self.setToolTip(self._full if len(self._full) > 60 else "")
        self._elide()

    def text(self) -> str:
        return self._full

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        one_line = " ".join(self._full.split())
        super().setText(self.fontMetrics().elidedText(one_line, Qt.ElideRight, max(20, self.width())))


# --------------------------------------------------------------------------- #
# the event → Qt-signal bridge (lives on the UI thread)
# --------------------------------------------------------------------------- #
class BusBridge(QObject):
    """Turns :class:`EventBus` events (any thread) into Qt signals (UI thread)."""

    logged = Signal(object)        # LogEvent
    progressed = Signal(object)    # ProgressEvent
    statused = Signal(object)      # StatusEvent
    polled = Signal(object, object, object)   # (DeviceState | None, statuses | None, RldStatus | None)
    opFinished = Signal(str, bool, str)       # label, ok, error
    checked = Signal(object, str)             # (CheckReport | None, error)
    legacyDone = Signal(object, str)          # (LegacyScan | CleanResult | None, error)
    backupFinished = Signal(object, str)      # (BackupSummary | None, error)
    radioProbed = Signal(object, str)         # (Sparrow2ProbeReport | None, error)

    def dispatch(self, event: Event) -> None:
        # Called from worker threads. Emitting is thread-safe; delivery is queued
        # onto the thread that owns this object (the UI thread).
        if isinstance(event, ProgressEvent):
            self.progressed.emit(event)
        elif isinstance(event, StatusEvent):
            self.statused.emit(event)
        elif isinstance(event, LogEvent):
            self.logged.emit(event)


class CheckDialog(QDialog):
    """Shows a ``rotorlink check`` (or backup, probe) report, with Copy."""

    def __init__(self, report, parent=None, *, title: str = "Goggles check", formatter=None):
        super().__init__(parent)
        if formatter is None:
            from ..device.check import format_report as formatter

        self.setWindowTitle(title)
        self.resize(820, 520)
        self._text = formatter(report)
        self._json = json.dumps(report.as_dict(), indent=2)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 16)
        view = QPlainTextEdit(self._text)
        view.setObjectName("report")               # dark panel (theme.py)
        use_monospace(view)
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.NoWrap)
        lay.addWidget(view, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        copy = QPushButton("Copy report")
        copy.setToolTip("Copies the report and its JSON, ready to paste into a message.")
        copy.clicked.connect(self._copy)
        close = QPushButton("Close")
        close.setObjectName("primary")
        close.clicked.connect(self.accept)
        row.addWidget(copy)
        row.addWidget(close)
        lay.addLayout(row)

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(f"{self._text}\n\n{self._json}\n")


# --------------------------------------------------------------------------- #
# the main window
# --------------------------------------------------------------------------- #
class MainWindow(QMainWindow):
    def __init__(self, ctx_app, bus, pctx, registry):
        super().__init__()
        self.ctx_app = ctx_app
        self.bus = bus
        self.pctx = pctx
        self.registry = registry
        self.autoconnect = AutoConnectController(registry, pctx, bus)

        self._busy = False
        self._busy_op: Optional[Tuple[str, str]] = None   # (plugin id, op) while one runs
        self._op_error = None            # the last operation's exception (UI thread reads it)
        self._detecting = False
        self._repoll = False             # a poll was asked for while one ran
        self._accepted_risk = bool(getattr(ctx_app.config, "accepted_risk", False))
        self._last_device = None
        self._last_statuses: Optional[dict] = None
        self._last_rld = None            # RldStatus of the connected goggles, None: none/not installed
        self._syncing_startup = False
        self._plugin_cards: Dict[str, PluginCard] = {}
        self._pages: Dict[str, QWidget] = {}
        self._nav: Dict[str, QPushButton] = {}
        self._httpd = None
        self._dash_url = ""

        self.setWindowTitle("ROTORLINK Companion")
        self.setAcceptDrops(True)
        self._build_ui()

        # The menu and OSD layers go to an overlay window on the captured monitor.
        from .overlay import QtOverlaySurface
        self.overlay = QtOverlaySurface(display=ctx_app.config.stream.display, parent=self)
        self._detach_overlay = pctx.overlay.attach(self.overlay)

        # Bridge engine events onto the UI thread.
        self.bridge = BusBridge()
        self.bridge.logged.connect(self._on_log)
        self.bridge.progressed.connect(self._on_progress)
        self.bridge.statused.connect(self._on_status)
        self.bridge.polled.connect(self._on_polled)
        self.bridge.opFinished.connect(self._on_op_finished)
        self.bridge.checked.connect(self._on_checked)
        self.bridge.legacyDone.connect(self._on_legacy_done)
        self.bridge.backupFinished.connect(self._on_backup_finished)
        self.bridge.radioProbed.connect(self._on_radio_probed)
        self._unsub = self.bus.subscribe(self.bridge.dispatch)

        # Auto-detect the goggles every few seconds (read-only).
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll_device)
        self._timer.start(2500)
        self.bus.log("ROTORLINK Companion ready. Looking for DJI Goggles 3 or N3…", source="gui")
        QTimer.singleShot(0, self._poll_device)
        # PC-side runtimes of installed plugins (the menu's button reader, the OSD).
        threading.Thread(target=self.registry.autostart, name="opendj-autostart", daemon=True).start()

    # ======================================================================= #
    # UI construction
    # ======================================================================= #
    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_sidebar())

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        right.addWidget(self._build_statusbar())
        outer.addLayout(right, 1)

        builders = {"plugins": self._build_plugins_page, "stream": self._build_stream_page,
                    "menu": self._build_menu_page, "goggles": self._build_goggles_page,
                    "activity": self._build_activity_page}
        for key, _title in PAGES:
            page = builders[key]()
            self._pages[key] = page
            self.stack.addWidget(page)
        self._go("plugins")

    # -- sidebar ------------------------------------------------------------
    def _build_sidebar(self) -> QWidget:
        side = QWidget()
        side.setObjectName("sidebar")
        side.setAttribute(Qt.WA_StyledBackground, True)
        side.setFixedWidth(228)
        col = QVBoxLayout(side)
        col.setContentsMargins(14, 20, 14, 14)
        col.setSpacing(4)

        brand = QHBoxLayout()
        brand.setContentsMargins(6, 0, 0, 0)
        brand.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(QPixmap.fromImage(app_icon_image(64)).scaled(
            34, 34, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        brand.addWidget(logo)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(_label("ROTORLINK", name="brand"))
        names.addWidget(_label("by Hammerdinnii", name="brandSub"))
        brand.addLayout(names, 1)
        col.addLayout(brand)
        col.addSpacing(22)

        group = QButtonGroup(self)
        group.setExclusive(True)
        for key, title in PAGES:
            b = QPushButton(title.replace("&", "&&"))       # a lone & would mark a shortcut key
            set_class(b, "nav")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._go(k))
            group.addButton(b)
            col.addWidget(b)
            self._nav[key] = b
        col.addStretch(1)

        self.side_app_btn = QPushButton("Open the ROTORLINK app")
        self.side_app_btn.setObjectName("primary")
        self.side_app_btn.setCursor(Qt.PointingHandCursor)
        self.side_app_btn.setToolTip(
            "Install, update and remove the mods on the goggles in your browser. This PC serves "
            "the app; it reaches the goggles over WebUSB.")
        self.side_app_btn.clicked.connect(self._open_app)
        col.addWidget(self.side_app_btn)
        col.addSpacing(8)

        chip = ClickableFrame()
        chip.setObjectName("deviceChip")
        chip.setCursor(Qt.PointingHandCursor)
        chip.setToolTip("Goggles details")
        chip.clicked.connect(lambda: self._go("goggles"))
        cl = QHBoxLayout(chip)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(10)
        self.side_dot = QLabel()
        self.side_dot.setFixedSize(8, 8)
        set_class(self.side_dot, "dot dot-muted")
        cl.addWidget(self.side_dot, 0, Qt.AlignVCenter)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        self.side_title = _label("Looking for goggles…", name="deviceTitle")
        self.side_sub = _label("DJI Goggles 3 over USB-C", name="deviceSub", wrap=True)
        texts.addWidget(self.side_title)
        texts.addWidget(self.side_sub)
        cl.addLayout(texts, 1)
        col.addWidget(chip)
        col.addSpacing(6)

        foot = QHBoxLayout()
        foot.setContentsMargins(2, 0, 4, 0)
        self.dash_btn = QPushButton("Web dashboard")
        self.dash_btn.setObjectName("link")
        self.dash_btn.setCursor(Qt.PointingHandCursor)
        self.dash_btn.setToolTip("The same controls in your browser, on this PC only.")
        self.dash_btn.clicked.connect(self._open_dashboard)
        foot.addWidget(self.dash_btn)
        foot.addStretch(1)
        foot.addWidget(_label(f"v{__version__}", name="version"))
        col.addLayout(foot)
        return side

    def _go(self, key: str) -> None:
        self.stack.setCurrentWidget(self._pages[key])
        self._nav[key].setChecked(True)

    # -- page scaffolding ---------------------------------------------------
    def _page(self, title: str, subtitle: str, actions=(), scroll: bool = True):
        inner = QWidget()
        inner.setObjectName("page")
        col = QVBoxLayout(inner)
        col.setContentsMargins(34, 28, 34, 24)
        col.setSpacing(16)
        head = QHBoxLayout()
        head.setSpacing(8)
        texts = QVBoxLayout()
        texts.setSpacing(4)
        texts.addWidget(_label(title, name="pageTitle"))
        if subtitle:
            texts.addWidget(_label(subtitle, name="pageSub", wrap=True))
        head.addLayout(texts, 1)
        for a in actions:
            head.addWidget(a, 0, Qt.AlignBottom)
        col.addLayout(head)
        col.addSpacing(2)
        if not scroll:
            return inner, col
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        area.setWidget(inner)
        return area, col

    @staticmethod
    def _card(spacing: int = 8) -> Tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        set_class(card, "card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(spacing)
        return card, lay

    # -- Plugins ------------------------------------------------------------
    def _build_plugins_page(self) -> QWidget:
        self.add_btn = QPushButton("+  Add plugin")
        self.add_btn.setCursor(Qt.PointingHandCursor)
        self.add_btn.setToolTip("Add a plugin someone shared with you, or start your own.")
        menu = QMenu(self.add_btn)
        menu.addAction("From a folder…", self._add_from_folder)
        menu.addAction("From a .zip file…", self._add_from_zip)
        menu.addSeparator()
        menu.addAction("Create a new plugin…", self._create_plugin)
        menu.addAction("Open the plugins folder", self._open_plugins_folder)
        self.add_btn.setMenu(menu)

        page, col = self._page(
            "Plugins", "Pick the features you want. Each one installs, starts and uninstalls on its "
            "own, and leaves the goggles clean when it goes.", [self.add_btn])
        col.addWidget(self._build_banner())
        self.grid = PluginGrid()
        col.addWidget(self.grid)
        hint = _label(
            "Plugins from other people run only after you review and trust them. Drop a plugin "
            f'folder or .zip on this window to add it. <a style="{LINK}" href="{DOCS_PLUGINS}">'
            f'Write your own</a> · <a style="{LINK}" href="{DOCS_SAFETY}">Safety</a>', "faint", wrap=True)
        hint.setTextFormat(Qt.RichText)
        hint.setOpenExternalLinks(True)
        col.addWidget(hint)
        col.addStretch(1)
        self._rebuild_plugin_cards()
        return page

    def _build_banner(self) -> QFrame:
        self.banner = QFrame()
        set_class(self.banner, "banner")
        lay = QHBoxLayout(self.banner)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(14)
        self.banner_dot = QLabel()
        self.banner_dot.setFixedSize(10, 10)
        set_class(self.banner_dot, "dot dot-muted")
        lay.addWidget(self.banner_dot, 0, Qt.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(3)
        self.banner_title = _label("Connect your goggles", "h3")
        self.banner_text = _label("", "muted", wrap=True)
        texts.addWidget(self.banner_title)
        texts.addWidget(self.banner_text)
        lay.addLayout(texts, 1)
        self.banner_btn = QPushButton("Check goggles")
        self.banner_btn.clicked.connect(self._on_banner_btn)
        self.banner_btn.hide()
        lay.addWidget(self.banner_btn, 0, Qt.AlignVCenter)
        self._render_banner(None)
        return self.banner

    def _rebuild_plugin_cards(self) -> None:
        plugins = self.registry.all()
        names = {p.id: p.info.name for p in plugins}
        cards = []
        for i, p in enumerate(plugins):
            requires = [names.get(r, r) for r in p.info.requires]
            cards.append(PluginCard(p, i, requires, self._run_op, self._manage))
        self._plugin_cards = {c.plugin_id: c for c in cards}
        self.grid.set_cards(cards)
        self._apply_statuses()

    # -- Stream / Menu ------------------------------------------------------
    def _build_stream_page(self) -> QWidget:
        from .stream_panel import StreamPanel
        page, col = self._page(
            "Stream", "What Sim Display sends to the goggles. Bitrate and key frame change live, "
            "without a gap; the source applies from the next start.")
        self.stream_panel = StreamPanel(self.pctx, self.registry, title="")
        col.addWidget(self.stream_panel)
        col.addStretch(1)
        return page

    def _build_menu_page(self) -> QWidget:
        from .dji_ui_dialog import DjiUiPanel
        from .menu_panel import MenuPanel

        page, col = self._page(
            "Menu & fonts",
            "The ROTORLINK joystick menu & OSD font packs, plus safe RAM-only Base DJI UI colors & fonts.",
        )
        self.menu_panel = MenuPanel(self.pctx, self.registry, self._open_fonts, title="ROTORLINK menu & OSD")
        col.addWidget(self.menu_panel)
        self.dji_ui_panel = DjiUiPanel(self.pctx, self.registry)
        col.addWidget(self.dji_ui_panel)
        col.addStretch(1)
        return page

    # -- Goggles ------------------------------------------------------------
    def _build_goggles_page(self) -> QWidget:
        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.clicked.connect(self._poll_device)
        page, col = self._page("Goggles", "What is connected, safety backups, and the mods ROTORLINK "
                               "runs on the goggles.", [self.refresh_btn])
        col.addWidget(self._build_device_card())
        col.addWidget(self._build_backup_card())
        col.addWidget(self._build_startup_card())
        col.addStretch(1)
        return page

    def _build_device_card(self) -> QFrame:
        card, lay = self._card(spacing=8)
        head = QHBoxLayout()
        self.dev_title = _label("DJI Goggles 3 / N3", "h2")
        head.addWidget(self.dev_title)
        head.addStretch(1)
        self.dev_pill = _label("—", "pill pill-muted")
        head.addWidget(self.dev_pill)
        lay.addLayout(head)

        self.dev_detail = _label("Looking for DJI Goggles 3 or Goggles N3…", "muted", wrap=True)
        lay.addWidget(self.dev_detail)
        self.dev_info = _label("", "detail", wrap=True)
        self.dev_info.setTextFormat(Qt.RichText)
        self.dev_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.dev_info)

        row = QHBoxLayout()
        note = _label("Check only reads: firmware, SELinux, and whether an install would work.",
                      "faint", wrap=True)
        row.addWidget(note, 1)
        self.check_btn = QPushButton("Check goggles")
        self.check_btn.setObjectName("primary")
        self.check_btn.setToolTip(
            "Read-only: reports the firmware, the SELinux state and whether an install "
            "would work. Changes nothing on the goggles (it may turn on developer mode, "
            "as Install does first).")
        self.check_btn.clicked.connect(self._run_check)
        row.addWidget(self.check_btn)
        lay.addLayout(row)
        return card

    def _build_backup_card(self) -> QFrame:
        card, lay = self._card(spacing=8)
        head = QHBoxLayout()
        head.addWidget(_label("Backup & radio health", "h2"))
        head.addStretch(1)
        self.backup_pill = _label("no backups yet", "pill pill-muted")
        head.addWidget(self.backup_pill)
        lay.addLayout(head)

        self.backup_detail = _label(
            "Take a read-only, double-SHA-256 verified snapshot of your goggles' partitions before "
            "modifying /vendor, or inspect the internal 5.8 GHz Sparrow2 radio die.",
            "muted", wrap=True,
        )
        lay.addWidget(self.backup_detail)

        row = QHBoxLayout()
        row.addStretch(1)
        self.radio_probe_btn = QPushButton("Probe 5.8G radio")
        self.radio_probe_btn.setToolTip(
            "Read-only: inspects the internal Sparrow2 5.8 GHz radio die, "
            "USB 3.0 link speed and Band 4 state."
        )
        self.radio_probe_btn.clicked.connect(self._run_radio_probe)
        self.backup_verify_btn = QPushButton("Verify backup…")
        self.backup_verify_btn.setToolTip(
            "Verify every partition image's size and SHA-256 digest in a saved backup folder.")
        self.backup_verify_btn.clicked.connect(self._run_backup_verify)
        self.backup_create_btn = QPushButton("Back up partitions")
        self.backup_create_btn.setToolTip(
            "Read-only: dumps named goggles partitions with pre- and post-read SHA-256 verification.")
        self.backup_create_btn.clicked.connect(self._run_backup_create)
        row.addWidget(self.radio_probe_btn)
        row.addWidget(self.backup_verify_btn)
        row.addWidget(self.backup_create_btn)
        lay.addLayout(row)
        return card

    def _build_startup_card(self) -> QFrame:
        card, lay = self._card(spacing=8)
        head = QHBoxLayout()
        head.addWidget(_label("ROTORLINK on the goggles", "h2"))
        head.addStretch(1)
        self.boot_pill = _label("—", "pill pill-muted")
        head.addWidget(self.boot_pill)
        lay.addLayout(head)

        self.boot_detail = _label("Connect the goggles to see the mods they run.", "muted", wrap=True)
        self.boot_detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.boot_detail)

        row = QHBoxLayout()
        self.app_btn = QPushButton("Open the ROTORLINK app")
        self.app_btn.setObjectName("primary")
        self.app_btn.setToolTip("Install, update and remove the mods in the ROTORLINK app, "
                                "served by this PC.")
        self.app_btn.clicked.connect(self._open_app)
        self.take_back_btn = QPushButton("Take the goggles back")
        self.take_back_btn.setToolTip("The Companion uses adb again (the app in the browser loses "
                                      "the goggles).")
        self.take_back_btn.clicked.connect(self._take_back)
        self.take_back_btn.hide()
        self.session_btn = QPushButton("Start the mods")
        self.session_btn.clicked.connect(self._toggle_session)
        row.addWidget(self.app_btn)
        row.addWidget(self.take_back_btn)
        row.addWidget(self.session_btn)
        row.addStretch(1)
        row.addWidget(_label("Start at power-on", "muted"))
        self.boot_mode = QComboBox()
        for mode, text in (("on", "on"), ("off", "off"), ("never", "never (kill switch)")):
            self.boot_mode.addItem(text, mode)
        self.boot_mode.setToolTip(
            "on: the mods start whenever the goggles power on (hold BACK while they start to skip "
            "them once). off: only when started from a PC. never: rld starts nothing, also not "
            "from a PC, until set back.")
        self.boot_mode.activated.connect(self._on_boot_mode_chosen)
        row.addWidget(self.boot_mode)
        lay.addLayout(row)

        self.auto_rearm_cb = QCheckBox("Start the mods when the goggles connect to this PC")
        self.auto_rearm_cb.setChecked(bool(getattr(self.ctx_app.config, "auto_rearm", False)))
        self.auto_rearm_cb.toggled.connect(self._on_auto_rearm_toggled)
        lay.addWidget(self.auto_rearm_cb)

        self.auto_stream_cb = QCheckBox("Also start the Sim Display stream")
        self.auto_stream_cb.setChecked(bool(getattr(self.ctx_app.config, "auto_stream", False)))
        self.auto_stream_cb.toggled.connect(self._on_auto_stream_toggled)
        lay.addWidget(self.auto_stream_cb)

        row = QHBoxLayout()
        row.addWidget(_label("Goggles that ran ROTORLINK 0.4 may still hold its files.", "faint",
                             wrap=True), 1)
        self.legacy_btn = QPushButton("Remove 0.4 leftovers…")
        self.legacy_btn.setToolTip("Looks first (read-only) and lists what it found; removes it by "
                                   "name only after you confirm.")
        self.legacy_btn.clicked.connect(self._run_legacy_scan)
        row.addWidget(self.legacy_btn)
        lay.addLayout(row)
        return card

    # -- Activity -----------------------------------------------------------
    def _build_activity_page(self) -> QWidget:
        copy = QPushButton("Copy log")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.log.toPlainText()))
        logs = QPushButton("Open logs folder")
        logs.clicked.connect(lambda: self._open_folder(self.ctx_app.paths.logs))
        page, col = self._page("Activity", "Everything ROTORLINK does, as it happens. The same log is "
                               "saved in the logs folder.", [copy, logs], scroll=False)
        self.log = QPlainTextEdit()
        self.log.setObjectName("log")
        use_monospace(self.log)
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(4000)
        col.addWidget(self.log, 1)
        col.addWidget(_label("ROTORLINK by Hammerdinnii — free software (AGPL-3.0). It talks only to your "
                             "goggles. Built on Shramko Goggles Link / natartos / Eyepiece — see NOTICE.",
                             "faint", wrap=True))
        return page

    # -- status bar ---------------------------------------------------------
    def _build_statusbar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("statusbar")
        bar.setFixedHeight(42)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(34, 0, 20, 0)
        lay.setSpacing(14)
        self.status_msg = ElidedLabel("Ready.")
        self.status_msg.setObjectName("statusMsg")
        lay.addWidget(self.status_msg, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedWidth(200)
        self.progress.hide()
        lay.addWidget(self.progress)
        link = QPushButton("View activity")
        link.setObjectName("link")
        link.setCursor(Qt.PointingHandCursor)
        link.clicked.connect(lambda: self._go("activity"))
        lay.addWidget(link)
        return bar

    # ======================================================================= #
    # device polling (worker thread)
    # ======================================================================= #
    def _poll_device(self) -> None:
        # Also skip while the dashboard runs an operation (same registry).
        if self._busy or self._detecting or self.registry.busy:
            if self._detecting:
                self._repoll = True
            return
        self._detecting = True
        self.refresh_btn.setEnabled(False)

        def work():
            state = statuses = rld_st = None
            try:
                state = self.pctx.detect()
                statuses = self.registry.statuses()
                rld_st = self.pctx.rld_status(state=state)
            except Exception as exc:  # noqa: BLE001
                self.bus.log(f"detect failed: {exc}", level="error", source="gui")
            self.bridge.polled.emit(state, statuses, rld_st)

        threading.Thread(target=work, name="opendj-detect", daemon=True).start()

    def _on_polled(self, state, statuses, rld_st=None) -> None:
        self._detecting = False
        self.refresh_btn.setEnabled(not self._busy)
        if state is not None:
            self._last_device = state
            self._last_rld = rld_st
            self._render_device(state)
            self.autoconnect.on_state(state)
        self._render_startup()
        if statuses is not None:
            self._last_statuses = statuses
            self._apply_statuses()
        if self._repoll:
            self._repoll = False
            QTimer.singleShot(0, self._poll_device)

    @staticmethod
    def _device_kind(st) -> Tuple[str, str]:
        if not st.present:
            return "muted", "not connected"
        if st.adb_ready:
            return "ok", "ready"
        if st.supported:
            return "warn", "needs setup"
        return "err", "unsupported"

    def _render_device(self, st) -> None:
        kind, label = self._device_kind(st)
        self.dev_title.setText(st.model_name or "DJI Goggles 3 / N3")
        self.dev_pill.setText(label)
        set_class(self.dev_pill, f"pill pill-{kind}")
        self.dev_detail.setText(st.detail or "")

        rows = []
        if st.model_name:
            rows.append(("Model", st.model_name))
        if st.firmware_version:
            rows.append(("Firmware", f"{st.firmware_version} ({st.firmware_confidence or '?'})"))
        if st.selinux:
            rows.append(("SELinux", st.selinux))
        if st.transport:
            rows.append(("Link", st.transport.upper()))
        if not st.adb_available:
            rows.append(("adb", "not found — see docs/legacy/INSTALL.md"))
        if not st.usb_available:
            rows.append(("USB", "pyusb/libusb missing — see docs/legacy/INSTALL.md"))
        self.dev_info.setText("<table cellspacing='0' cellpadding='2'>" + "".join(
            f"<tr><td style='color:#8b98a6; padding-right:18px'>{html.escape(k)}</td>"
            f"<td style='color:#cdd6e0'>{html.escape(str(v))}</td></tr>" for k, v in rows) + "</table>")
        self.dev_info.setVisible(bool(rows))

        set_class(self.side_dot, f"dot dot-{kind}")
        if st.present:
            self.side_title.setText(st.model_name or "DJI Goggles 3")
            fw = f" · {st.firmware_version}" if st.firmware_version else ""
            self.side_sub.setText(f"{label.capitalize()}{fw}")
        else:
            self.side_title.setText("No goggles")
            self.side_sub.setText("Plug them in with USB-C")
        self._render_banner(st)

    def _render_banner(self, st) -> None:
        """The Plugins page's banner: what to do to get the goggles ready."""
        warn, button = False, False
        handed_off = bool(getattr(self.pctx, "handed_off", False))
        if handed_off:
            title = "The goggles are with the ROTORLINK app"
            text = ("The Companion leaves adb alone so the app in the browser can reach them. "
                    "Take them back when you are done there.")
            button = True
        elif st is None:
            title = "Looking for your goggles…"
            text = "Plug DJI Goggles 3 or N3 into this PC with a USB-C cable and power them on."
        elif st.adb_ready:
            self.banner.hide()
            return
        elif not st.present and not (st.adb_available or st.usb_available):
            warn = True
            title = "ROTORLINK can't look for goggles yet"
            text = ("It needs Android platform-tools (adb) or the USB library. The download from "
                    "the Releases page includes both; from source, see docs/legacy/INSTALL.md.")
        elif not st.present:
            title = "Connect your goggles"
            text = ("Plug DJI Goggles 3 or N3 into this PC with a USB-C cable and power them on; ROTORLINK "
                    "finds them by itself. Plugins that run only on this PC can be installed now.")
        elif st.supported:
            button = True
            title = f"{st.model_name or 'Goggles'} found"
            text = ("They are in stock mode. Installing a plugin turns on developer mode first "
                    "(temporary, undone by Uninstall). Check first: it only reads.")
        else:
            warn = True
            title = "These goggles aren't supported"
            text = st.detail or "This version of ROTORLINK does not support them."
        self.banner_title.setText(title)
        self.banner_text.setText(text)
        set_class(self.banner, "banner banner-warn" if warn else "banner")
        set_class(self.banner_dot, "dot dot-warn" if warn else "dot dot-muted")
        self.banner_btn.setText("Take the goggles back" if handed_off else "Check goggles")
        self.banner_btn.setToolTip("" if handed_off else
                                   "Read-only: says whether an install would work on these goggles.")
        self.banner_btn.setVisible(button)
        self.banner_btn.setEnabled(not self._busy)
        self.banner.show()

    def _render_backup_card(self) -> None:
        st = self._last_device
        present = bool(st and st.present and st.supported)
        backups = self.registry.backup_list() if hasattr(self.registry, "backup_list") else []
        if backups:
            latest = backups[0]
            count = len(backups)
            self.backup_pill.setText(f"{count} saved")
            set_class(self.backup_pill, "pill pill-ok")
            self.backup_detail.setText(
                f"Latest verified snapshot: {latest['id']} ({latest['model_name'] or latest['product']}, "
                f"{latest['partition_count']} partitions)."
            )
        else:
            self.backup_pill.setText("no backups yet")
            set_class(self.backup_pill, "pill pill-muted")
            self.backup_detail.setText(
                "Take a read-only, double-SHA-256 verified snapshot of your goggles' partitions before "
                "modifying /vendor, or inspect the internal 5.8 GHz Sparrow2 radio die."
            )
        self.backup_create_btn.setEnabled(not self._busy and present)
        self.backup_verify_btn.setEnabled(not self._busy)
        self.radio_probe_btn.setEnabled(not self._busy and present)

    def _render_startup(self) -> None:
        self._render_backup_card()
        self._syncing_startup = True
        try:
            self.auto_rearm_cb.setChecked(bool(getattr(self.ctx_app.config, "auto_rearm", False)))
            self.auto_stream_cb.setChecked(bool(getattr(self.ctx_app.config, "auto_stream", False)))
        finally:
            self._syncing_startup = False
        self.auto_rearm_cb.setEnabled(not self._busy)
        self.auto_stream_cb.setEnabled(not self._busy)

        st = self._last_device
        r = self._last_rld
        handed_off = bool(getattr(self.pctx, "handed_off", False))
        ready = bool(st and st.adb_ready)
        if r is not None:
            kind = "ok" if r.healthy else ("info" if r.session_state == "starting" else "muted")
            label, detail = f"mods {r.session_state}", r.summary()
        elif handed_off:
            kind, label = "info", "with the app"
            detail = "The ROTORLINK app in the browser has the goggles."
        elif ready:
            kind, label = "warn", "not installed"
            detail = ("ROTORLINK is not installed on these goggles. Open the ROTORLINK app, connect "
                      "the goggles there and install it.")
        else:
            kind, label = "muted", "not connected"
            detail = "Connect the goggles to see the mods they run."
        self.boot_pill.setText(label)
        set_class(self.boot_pill, f"pill pill-{kind}")
        self.boot_detail.setText(detail)

        idle = not self._busy
        running = bool(r and r.session_state != "stopped")
        self.session_btn.setText("Stop the mods" if running else "Start the mods")
        self.session_btn.setObjectName("" if running else "primary")
        repolish(self.session_btn)
        self.session_btn.setEnabled(idle and r is not None and r.installed)
        self.session_btn.setToolTip(
            "End the session: the goggles' own UI comes back." if running else
            "Start the mods now, as at power-on (rld start).")
        self.boot_mode.setEnabled(idle and r is not None)
        if r is not None:
            i = self.boot_mode.findData(r.boot_mode)
            if i >= 0 and i != self.boot_mode.currentIndex():
                self.boot_mode.setCurrentIndex(i)
        self.app_btn.setEnabled(idle)
        self.side_app_btn.setEnabled(idle)
        self.take_back_btn.setVisible(handed_off)
        self.legacy_btn.setEnabled(idle and ready)

    def _on_auto_rearm_toggled(self, checked: bool) -> None:
        if self._syncing_startup:
            return
        if checked and not self._accepted_risk and not self._confirm_risk():
            self._render_startup()
            return
        changes = {"auto_rearm": bool(checked)}
        if not checked:
            changes["auto_stream"] = False
        else:
            self.autoconnect.reset()
        self.pctx.update_startup(**changes)
        self._render_startup()
        if checked and self._last_device is not None:
            self.autoconnect.on_state(self._last_device)

    def _on_auto_stream_toggled(self, checked: bool) -> None:
        if self._syncing_startup:
            return
        if checked and not self._accepted_risk and not self._confirm_risk():
            self._render_startup()
            return
        changes = {"auto_stream": bool(checked)}
        if checked:
            changes["auto_rearm"] = True
            self.autoconnect.reset()
        self.pctx.update_startup(**changes)
        self._render_startup()
        if checked and self._last_device is not None:
            self.autoconnect.on_state(self._last_device)

    def _apply_statuses(self) -> None:
        self.add_btn.setEnabled(not self._busy)
        if not self._last_statuses:
            return
        for pid, card in self._plugin_cards.items():
            st = self._last_statuses.get(pid)
            if st is not None:
                own = self._busy_op[1] if self._busy_op and self._busy_op[0] == pid else None
                card.update_status(st, self._busy, own)
        self.menu_panel.update_status(self._last_statuses)
        self.dji_ui_panel.update_status(self._last_statuses)
        self.stream_panel.update_status(self._last_statuses)

    def _open_fonts(self) -> None:
        from .fonts_dialog import FontsDialog
        FontsDialog(self.pctx, self).exec()
        self._poll_device()

    def _open_dji_ui(self) -> None:
        from .dji_ui_dialog import DjiUiDialog

        DjiUiDialog(self.pctx, self).exec()
        self.dji_ui_panel.sync()
        self._poll_device()

    # ======================================================================= #
    # busy state and the status bar
    # ======================================================================= #
    def _begin(self, message: str, op: Optional[Tuple[str, str]] = None) -> None:
        self._busy = True
        self._busy_op = op
        self._apply_statuses()
        self._render_startup()
        for b in (self.refresh_btn, self.check_btn, self.banner_btn):
            b.setEnabled(False)
        self.progress.setRange(0, 0)         # indeterminate until the first step lands
        self.progress.show()
        self.status_msg.setText(message)

    def _end(self, ok: bool) -> None:
        self._busy = False
        self._busy_op = None
        for b in (self.refresh_btn, self.check_btn, self.banner_btn):
            b.setEnabled(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(100 if ok else 0)
        QTimer.singleShot(1600, self._reset_progress)
        self._apply_statuses()
        self._render_startup()

    def _reset_progress(self) -> None:
        if not self._busy:
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
            self.progress.hide()

    # ======================================================================= #
    # read-only goggles checks (worker thread)
    # ======================================================================= #
    def _needs_consent_first(self) -> bool:
        """The check may turn developer mode on first, as Install does."""
        return bool(self._last_device and getattr(self._last_device, "service_mode_needed", False)
                    and not self._accepted_risk and not self._confirm_risk())

    def _run_check(self) -> None:
        if self._busy or self.registry.busy or self._needs_consent_first():
            return
        self._begin("Checking the goggles (read-only)…")

        def work():
            report, err = None, ""
            try:
                report = self.registry.check_device()
            except Exception as exc:  # noqa: BLE001
                err = getattr(exc, "message", None) or str(exc)
                hint = getattr(exc, "hint", "")
                if hint:
                    err = f"{err}\n\n{hint}"
            self.bridge.checked.emit(report, err)

        threading.Thread(target=work, name="opendj-check", daemon=True).start()

    def _on_checked(self, report, err: str) -> None:
        self._end(report is not None)
        if report is None:
            self.status_msg.setText("Check failed.")
            QMessageBox.warning(self, "ROTORLINK", err or "The check failed. See Activity.")
        else:
            self.status_msg.setText(f"Check: {report.verdict.upper()}")
            self.bus.log(f"check: {report.verdict.upper()}: {report.reason}", source="check")
            CheckDialog(report, self).exec()
        self._poll_device()

    def _run_backup_create(self) -> None:
        if self._busy or self.registry.busy or self._needs_consent_first():
            return
        self._begin("Backing up goggles partitions (read-only, double SHA-256)…")

        def work():
            summary, err = None, ""
            try:
                summary = self.registry.backup_create()
            except Exception as exc:  # noqa: BLE001
                err = getattr(exc, "message", None) or str(exc)
                hint = getattr(exc, "hint", "")
                if hint:
                    err = f"{err}\n\n{hint}"
            self.bridge.backupFinished.emit(summary, err)

        threading.Thread(target=work, name="opendj-backup", daemon=True).start()

    def _on_backup_finished(self, summary, err: str) -> None:
        from ..device.backup import format_backup_report

        self._end(summary is not None)
        if summary is None:
            self.status_msg.setText("Partition backup failed.")
            QMessageBox.warning(self, "ROTORLINK", err or "Partition backup failed. See Activity.")
        else:
            self.status_msg.setText(f"Backed up {len(summary.partitions)} partitions.")
            CheckDialog(
                summary, self, title="Partition backup verified", formatter=format_backup_report
            ).exec()
        self._poll_device()

    def _run_backup_verify(self) -> None:
        from ..device.backup import format_verify_report

        if self._busy or self.registry.busy:
            return
        start_dir = str(self.registry.backups_root) if self.registry.backups_root.is_dir() else ""
        folder = QFileDialog.getExistingDirectory(self, "Choose a partition backup folder", start_dir)
        if not folder:
            return
        rep = self.registry.backup_verify(folder, check_live=False)
        self.status_msg.setText("Backup verified OK." if rep.ok else "Backup verification failed.")
        CheckDialog(rep, self, title="Backup verification", formatter=format_verify_report).exec()

    def _run_radio_probe(self) -> None:
        if self._busy or self.registry.busy or self._needs_consent_first():
            return
        self._begin("Probing internal 5.8 GHz Sparrow2 radio die (read-only)…")

        def work():
            report, err = None, ""
            try:
                report = self.registry.sparrow2_probe()
            except Exception as exc:  # noqa: BLE001
                err = getattr(exc, "message", None) or str(exc)
                hint = getattr(exc, "hint", "")
                if hint:
                    err = f"{err}\n\n{hint}"
            self.bridge.radioProbed.emit(report, err)

        threading.Thread(target=work, name="opendj-sparrow2-probe", daemon=True).start()

    def _on_radio_probed(self, report, err: str) -> None:
        from ..device.sparrow2 import format_sparrow2_report

        self._end(report is not None)
        if report is None:
            self.status_msg.setText("Radio probe failed.")
            QMessageBox.warning(self, "ROTORLINK", err or "Radio probe failed. See Activity.")
        else:
            self.status_msg.setText(f"Sparrow2 radio: {report.die_state.upper()}")
            CheckDialog(report, self, title="Sparrow2 5.8 GHz Radio Probe",
                        formatter=format_sparrow2_report).exec()
        self._poll_device()

    # ======================================================================= #
    # ROTORLINK on the goggles: the web app, the session, start at power-on
    # ======================================================================= #
    def _on_banner_btn(self) -> None:
        if getattr(self.pctx, "handed_off", False):
            self._take_back()
        else:
            self._run_check()

    def _open_app(self) -> None:
        """Serve the ROTORLINK web app and open it; offer to leave the goggles to it."""
        from ..platform import webapp

        try:
            launch = webapp.serve()
        except OpendjError as exc:
            self._error(exc, "Can't open the ROTORLINK app")
            return
        self.bus.log(f"ROTORLINK app: {launch.url}" + ("" if launch.here else " (another Companion "
                     "serves it)"), source="app")
        if launch.adb_server_running and not getattr(self.pctx, "handed_off", False):
            choice = self._ask_hand_off()
            if choice is None:
                return
            if choice:
                self.pctx.hand_off(True)
                self._render_device(self.pctx.detect())
                self._last_rld = None
                self._render_startup()
                self.status_msg.setText("The goggles are with the ROTORLINK app.")
        webapp.open_browser(launch.url)

    def _ask_hand_off(self) -> Optional[bool]:
        """True: hand the goggles to the app; False: open it anyway; None: cancel."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("Open the ROTORLINK app")
        box.setTextFormat(Qt.RichText)
        box.setText("<b>Let the app in the browser have the goggles?</b>")
        box.setInformativeText(
            "An adb server is running on this PC. It holds the goggles' USB connection, so the "
            "app cannot reach them while it runs, and the Companion starts it again whenever it "
            "looks at the goggles.<br><br><b>Hand them to the app</b> stops the adb server and "
            "pauses the Companion's use of adb until you click <b>Take the goggles back</b>.")
        hand = box.addButton("Hand them to the app", QMessageBox.AcceptRole)
        anyway = box.addButton("Open it anyway", QMessageBox.ActionRole)
        cancel = box.addButton("Cancel", QMessageBox.RejectRole)
        box.setDefaultButton(hand)
        box.setEscapeButton(cancel)
        box.exec()
        clicked = box.clickedButton()
        return True if clicked is hand else (False if clicked is anyway else None)

    def _take_back(self) -> None:
        self.pctx.hand_off(False)
        self.status_msg.setText("The Companion has the goggles again.")
        self._render_banner(self._last_device)
        self._render_startup()
        self._poll_device()

    def _toggle_session(self) -> None:
        r = self._last_rld
        if r is not None and r.session_state != "stopped":
            self._run_goggles_op("stop", "Stopping the mods…", self.registry.session_stop)
        else:
            self._run_goggles_op("start", "Starting the mods…", self.registry.session_start)

    def _on_boot_mode_chosen(self, index: int) -> None:
        mode = self.boot_mode.itemData(index)
        r = self._last_rld
        if r is None or mode == r.boot_mode:
            return
        if mode == "on" and not self._confirm(
                "Start the mods at every power-on?",
                "rld starts them as the goggles boot. Hold BACK while they start to skip them "
                "once; after repeated failed starts rld pauses boot start by itself. 'never' is "
                "the kill switch.", "Start at power-on"):
            self._render_startup()
            return
        self._run_goggles_op(f"boot-{mode}", f"Start at power-on: {mode}…",
                             lambda: self.registry.set_boot_mode(mode))

    def _run_goggles_op(self, op: str, message: str, fn) -> None:
        if self._busy or self.registry.busy:
            return
        if not self._accepted_risk and not self._confirm_risk():
            self._render_startup()
            return
        self._begin(message)
        self._op_error = None

        def work():
            ok, err = True, ""
            try:
                fn()
            except Exception as exc:  # noqa: BLE001 - shown in the message box
                ok, err = False, getattr(exc, "message", None) or str(exc)
                self._op_error = exc
            self.bridge.opFinished.emit(f"{op}:goggles", ok, err)

        threading.Thread(target=work, name=f"opendj-{op}", daemon=True).start()

    def _run_legacy_scan(self) -> None:
        if self._busy or self.registry.busy:
            return
        self._begin("Looking for ROTORLINK 0.4 leftovers (read-only)…")
        self._run_legacy(False)

    def _run_legacy(self, yes: bool) -> None:
        def work():
            res, err = None, ""
            try:
                res = self.registry.legacy_clean(yes=yes)
            except Exception as exc:  # noqa: BLE001
                err = getattr(exc, "message", None) or str(exc)
                hint = getattr(exc, "hint", "")
                if hint:
                    err = f"{err}\n\n{hint}"
            self.bridge.legacyDone.emit(res, err)

        threading.Thread(target=work, name="opendj-legacy", daemon=True).start()

    def _on_legacy_done(self, res, err: str) -> None:
        self._end(res is not None)
        if res is None:
            self.status_msg.setText("Looking for 0.4 leftovers failed.")
            QMessageBox.warning(self, "ROTORLINK", err or "It failed. See Activity.")
            return
        listing = "\n".join(res.scan.lines()) if res.dry_run else "\n".join(
            [f"removed {p}" for p in res.removed] + [f"kept {p}" for p in res.kept] + res.notes)
        if not res.dry_run:
            self.status_msg.setText(f"0.4 leftovers: {len(res.removed)} removed, {len(res.kept)} kept.")
            QMessageBox.information(self, "ROTORLINK 0.4 leftovers", listing or "Nothing left.")
            self._poll_device()
            return
        if not res.scan.found:
            self.status_msg.setText("No ROTORLINK 0.4 leftovers on these goggles.")
            QMessageBox.information(self, "ROTORLINK 0.4 leftovers",
                                    "\n".join(["Nothing from ROTORLINK 0.4 on these goggles."] + res.notes))
            return
        if self._confirm("Remove the ROTORLINK 0.4 leftovers?",
                         html.escape(listing).replace("\n", "<br>") + "<br><br>Each is removed by "
                         "name; /vendor is remounted read-only afterwards. The new ROTORLINK and "
                         "/system are not touched.", "Remove them", danger=True):
            self._begin("Removing ROTORLINK 0.4 leftovers…")
            self._run_legacy(True)
        else:
            self.status_msg.setText("0.4 leftovers kept.")

    # ======================================================================= #
    # plugin operations (worker thread)
    # ======================================================================= #
    def _run_op(self, plugin_id: str, op: str, **options) -> None:
        if self._busy or self.registry.busy:
            return
        plugin = self.registry.get(plugin_id)
        name = plugin.info.name
        pc_only = plugin.info.pc_only                 # nothing on the goggles changes
        if op == "install" and not pc_only and not self._accepted_risk and not self._confirm_risk():
            return
        if op == "uninstall" and not options and not self._confirm_uninstall(name, pc_only):
            return
        self._begin(f"{BUSY_TEXT.get(op, op.capitalize() + '…').rstrip('…')} {name}…",
                    (plugin_id, op))
        self._op_error = None

        def work():
            ok, err = True, ""
            try:
                getattr(self.registry, op)(plugin_id, **options)
            except Exception as exc:  # noqa: BLE001 - already surfaced on the bus
                ok, err = False, str(exc)
                self._op_error = exc         # read on the UI thread once opFinished lands
            self.bridge.opFinished.emit(f"{op}:{plugin_id}", ok, err)

        threading.Thread(target=work, name=f"opendj-{op}", daemon=True).start()

    def _on_op_finished(self, label: str, ok: bool, err: str) -> None:
        op, _, pid = label.partition(":")
        if ok and op == "install" and getattr(self.registry.get(pid), "autostart", False):
            self._busy = False
            self._busy_op = None
            self._run_op(pid, "start")          # a PC-side runtime: start it right away
            return
        exc, self._op_error = self._op_error, None
        self._end(ok)
        if ok:
            if not self.status_msg.text().strip().endswith("."):
                self.status_msg.setText(self._done_text(op, pid))
        else:
            self.status_msg.setText(err or f"{label} failed.")
            if isinstance(exc, FilesKeptOnUnverifiedFirmware):
                if self._confirm_unverified_removal(exc):
                    self._run_op(pid, "uninstall", allow_unverified_firmware=True)
                    return
            else:
                hint = getattr(exc, "hint", "")
                QMessageBox.warning(self, "ROTORLINK", (err or f"{label} failed.")
                                    + (f"\n\n{hint}" if hint and hint not in err else "")
                                    + "\n\nSee Activity for details.")
        self._poll_device()

    def _done_text(self, op: str, pid: str) -> str:
        if pid == "goggles":
            return {"start": "The mods are running.", "stop": "The mods are stopped."}.get(
                op, f"Start at power-on: {op[len('boot-'):]}." if op.startswith("boot-") else "Done.")
        try:
            name = self.registry.get(pid).info.name
        except OpendjError:
            name = pid
        return {"install": f"{name} installed.", "uninstall": f"{name} removed.",
                "start": f"{name} started.", "stop": f"{name} stopped."}.get(op, "Done.")

    # ======================================================================= #
    # third-party plugins: add, review and trust, untrust, remove
    # ======================================================================= #
    def _plugin_or_none(self, plugin_id: str):
        try:
            return self.registry.get(plugin_id)
        except OpendjError:
            return None

    def _can_manage(self) -> bool:
        if self._busy or self.registry.busy:
            QMessageBox.information(self, "ROTORLINK", "Wait for the current operation to finish.")
            return False
        return True

    def _add_from_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose the plugin's folder")
        if path:
            self._add_plugin(path)

    def _add_from_zip(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose a plugin", "", "Plugin archives (*.zip)")
        if path:
            self._add_plugin(path)

    def _add_plugin(self, path: str) -> None:
        if not self._can_manage():
            return
        built_in = {p.id for p in self.registry.all() if getattr(p, "origin", "built-in") == "built-in"}
        try:
            staged = manage.stage(self.pctx.paths, path, built_in)
        except OpendjError as exc:
            self._error(exc, "Can't add this plugin")
            return
        m = staged.manifest
        try:
            dialog = ReviewPluginDialog(staged, adding=True, parent=self)
            if dialog.exec() != QDialog.Accepted or not dialog.ok:
                return
            current = self._plugin_or_none(m.id)
            if current is not None and current.is_running():
                raise OpendjError(f"Stop {current.info.name} first.",
                                  hint="Then add the new version again.")
            manage.add(self.pctx.paths, staged, replace=staged.replaces is not None)
        except OpendjError as exc:
            self._error(exc, "Can't add this plugin")
            return
        finally:
            staged.discard()
        self.bus.log(f"added third-party plugin '{m.id}' {m.version} from {staged.source}", source="plugins")
        self._reload_plugin(m.id, f"Added {m.name}. Install it when you're ready.")

    def _create_plugin(self) -> None:
        if not self._can_manage():
            return
        from ..plugins import scaffold

        dialog = NewPluginDialog({p.id for p in self.registry.all()}, self)
        if dialog.exec() != QDialog.Accepted:
            return
        pid, name, author = dialog.values()
        try:
            folder = scaffold.write(external.plugins_dir(self.pctx.paths) / pid, pid, name, author)
            external.TrustStore(self.pctx.paths).trust(external.read_manifest(folder), pinned=False)
        except (ValueError, OSError) as exc:
            self._error(OpendjError(str(exc)), "Can't create the plugin")
            return
        self.bus.log(f"created plugin '{pid}' in {folder}", source="plugins")
        self._reload_plugin(pid, f"Created {name or pid}.")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("Your plugin is ready")
        box.setTextFormat(Qt.RichText)
        box.setText(f"<b>{html.escape(name or pid)}</b> is in<br><code>{html.escape(str(folder))}</code>")
        box.setInformativeText("It is trusted for development, so it runs as you edit it. Install it "
                               "from its card. Before you share it, review and trust it again "
                               "so trust is pinned to its files.")
        open_btn = box.addButton("Open its folder", QMessageBox.ActionRole)
        box.addButton(QMessageBox.Ok)
        box.exec()
        if box.clickedButton() is open_btn:
            self._open_folder(folder)

    def _manage(self, plugin_id: str, what: str) -> None:
        if what == "customize" and plugin_id == "dji_ui_theme":
            self._open_dji_ui()
            return
        if what == "app":
            self._open_app()
            return
        if what == "folder":
            self._open_folder(external.plugins_dir(self.pctx.paths) / plugin_id)
            return
        if not self._can_manage():
            return
        plugin = self._plugin_or_none(plugin_id)
        name = plugin.info.name if plugin is not None else plugin_id
        installed = bool(plugin is not None and self.pctx.is_recorded_installed(plugin_id))
        try:
            if what == "review":
                staged = manage.inspect(self.pctx.paths, plugin_id)
                dialog = ReviewPluginDialog(staged, adding=False, parent=self)
                if dialog.exec() != QDialog.Accepted or not dialog.ok:
                    return
                manage.trust(self.pctx.paths, plugin_id)
                self.bus.log(f"trusted third-party plugin '{plugin_id}' ({staged.source})", source="plugins")
                self._reload_plugin(plugin_id, f"Trusted {name}.")
            elif what == "untrust":
                if installed:
                    raise OpendjError(f"Uninstall {name} first.")
                external.TrustStore(self.pctx.paths).untrust(plugin_id)
                self.bus.log(f"stopped trusting '{plugin_id}'", source="plugins")
                self._reload_plugin(plugin_id, f"{name} will not run any more.")
            elif what == "remove":
                if not self._confirm(f"Remove {name} from this PC?",
                                     "Its folder is deleted. What it saved stays in ROTORLINK's "
                                     "plugin-data folder.", "Remove", danger=True):
                    return
                manage.remove(self.pctx.paths, plugin_id, installed=installed)
                self.bus.log(f"removed third-party plugin '{plugin_id}'", source="plugins")
                self._reload_plugin(plugin_id, f"Removed {name}.")
        except OpendjError as exc:
            self._error(exc)

    def _reload_plugin(self, plugin_id: str, message: str) -> None:
        try:
            self.registry.reload_third_party(plugin_id)
        except OpendjError as exc:
            self._error(exc)
        self._rebuild_plugin_cards()
        self.status_msg.setText(message)
        self._poll_device()

    def _open_plugins_folder(self) -> None:
        folder = external.plugins_dir(self.pctx.paths)
        folder.mkdir(parents=True, exist_ok=True)
        self._open_folder(folder)

    @staticmethod
    def _open_folder(folder) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # -- drop a plugin on the window ----------------------------------------
    @staticmethod
    def _dropped_plugin(mime) -> Optional[str]:
        if not mime.hasUrls():
            return None
        urls = [u for u in mime.urls() if u.isLocalFile()]
        if len(urls) != 1:
            return None
        p = Path(urls[0].toLocalFile())
        return str(p) if p.is_dir() or p.suffix.lower() == ".zip" else None

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if self._dropped_plugin(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt naming
        path = self._dropped_plugin(event.mimeData())
        if path:
            event.acceptProposedAction()
            self._go("plugins")
            QTimer.singleShot(0, lambda: self._add_plugin(path))

    # ======================================================================= #
    # bus event slots
    # ======================================================================= #
    def _on_progress(self, ev: ProgressEvent) -> None:
        self.progress.show()
        if ev.done:
            self.progress.setRange(0, 100)
            self.progress.setValue(100)
        elif ev.percent < 0:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(ev.percent)
        if ev.message:
            self.status_msg.setText(ev.message)
        if ev.done and not self._busy:
            QTimer.singleShot(1600, self._reset_progress)

    def _on_log(self, ev: LogEvent) -> None:
        color = LOG_COLORS.get(ev.level, "#cdd6e0")
        t = time.strftime("%H:%M:%S", time.localtime(ev.ts))
        self._append(
            f'<span style="color:#5b6673">{t}</span> '
            f'<span style="color:#4ea1ff">{html.escape(ev.source or "")}</span> '
            f'<span style="color:{color}">{html.escape(ev.message)}</span>')

    def _on_status(self, ev: StatusEvent) -> None:
        if ev.scope == "menu":
            self.menu_panel.sync()
        if ev.scope == "dji_ui":
            self.dji_ui_panel.sync()
        if (ev.scope, ev.state) in (("osd", "settings"), ("pip", "settings"), ("profile", "applied")):
            self.stream_panel.sync()            # changed from the goggles' menu or the dashboard
        elif ev.scope == "stream" and ev.state == "streaming":
            self.overlay.set_display(self.ctx_app.config.stream.display)
        t = time.strftime("%H:%M:%S", time.localtime(ev.ts))
        extra = f" — {html.escape(ev.detail)}" if ev.detail else ""
        self._append(
            f'<span style="color:#5b6673">{t}</span> '
            f'<span style="color:#39d0a3">{html.escape(ev.scope)} → {html.escape(ev.state)}</span>{extra}')

    def _append(self, html_line: str) -> None:
        sb = self.log.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4
        self.log.appendHtml(html_line)
        if at_bottom:
            self.log.moveCursor(QTextCursor.End)
            self.log.ensureCursorVisible()

    # ======================================================================= #
    # questions and messages
    # ======================================================================= #
    def _error(self, exc, title: str = "ROTORLINK") -> None:
        msg = getattr(exc, "message", None) or str(exc)
        hint = getattr(exc, "hint", "")
        QMessageBox.warning(self, title, msg + (f"\n\n{hint}" if hint else ""))

    def _confirm(self, title: str, text: str, yes: str, danger: bool = False) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(title)
        box.setText(f"<b>{html.escape(title)}</b>")
        box.setTextFormat(Qt.RichText)
        box.setInformativeText(text)
        go = box.addButton(yes, QMessageBox.DestructiveRole if danger else QMessageBox.AcceptRole)
        cancel = box.addButton("Cancel", QMessageBox.RejectRole)
        box.setDefaultButton(cancel if danger else go)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is go

    def _confirm_uninstall(self, name: str, pc_only: bool) -> bool:
        where = ("Its settings on this PC are removed."
                 if pc_only else "Its files are removed from the goggles and they go back to stock. "
                                 "Keep them plugged in until it finishes.")
        return self._confirm(f"Uninstall {name}?", f"{where} You can install it again at any time.",
                             "Uninstall")

    def _confirm_risk(self) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setTextFormat(Qt.RichText)
        box.setWindowTitle("Before you continue")
        box.setText("<b>ROTORLINK enables developer features on your DJI Goggles 3 / N3.</b>")
        box.setInformativeText(
            "<ul>"
            "<li>This may <b>void your warranty</b>.</li>"
            "<li>ROTORLINK lives in <code>/vendor/rotorlink</code> and <code>/data/rotorlink</code> "
            "— <b>never</b> <code>/system</code>. The ROTORLINK app installs and removes it.</li>"
            "<li>Starting the mods switches SELinux to permissive until the next power-off.</li>"
            "<li><b>Do not unplug or power off</b> the goggles while something is being installed.</li>"
            "</ul>Continue only if you accept these risks.")
        cont = box.addButton("I understand — continue", QMessageBox.AcceptRole)
        box.addButton("Cancel", QMessageBox.RejectRole)
        box.setDefaultButton(cont)
        box.exec()
        if box.clickedButton() is cont:
            self._accepted_risk = True
            try:
                self.ctx_app.config.accepted_risk = True
                self.ctx_app.config.save(self.ctx_app.paths)
            except Exception:  # noqa: BLE001
                pass
            return True
        return False

    def _confirm_unverified_removal(self, exc: FilesKeptOnUnverifiedFirmware) -> bool:
        """Uninstall kept ROTORLINK's files because this firmware is not verified:
        ask whether to remove them anyway. The default is to leave them."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setTextFormat(Qt.RichText)
        box.setWindowTitle("Remove ROTORLINK anyway?")
        box.setText(f"<b>{html.escape(exc.message)}</b>")
        box.setInformativeText(
            "Removing them means switching SELinux off for a moment by writing one byte "
            "of kernel memory, at an address found by ROTORLINK's memory scan. The scan has "
            "<b>not been checked on this firmware</b>.<br><br>"
            "ROTORLINK writes only if the scan finds exactly one match holding the expected "
            "bytes, and puts the byte back if the goggles do not confirm the switch. If "
            "anything goes wrong, power the goggles off and on: that always undoes the write.")
        leave = box.addButton("Leave the files", QMessageBox.RejectRole)
        go = box.addButton("Remove anyway", QMessageBox.DestructiveRole)
        box.setDefaultButton(leave)
        box.setEscapeButton(leave)
        box.exec()
        return box.clickedButton() is go

    def _open_dashboard(self) -> None:
        if self._httpd is not None:
            webbrowser.open(self._dash_url)
            return
        host = getattr(self.ctx_app.config, "dashboard_host", "127.0.0.1")
        port = int(getattr(self.ctx_app.config, "dashboard_port", 8765))
        try:
            from ..dashboard.server import start_background_server
            self._httpd, self._dash_url = start_background_server(
                self.registry, self.pctx, self.bus, host=host, port=port)
        except Exception as exc:  # noqa: BLE001
            self.bus.log(f"dashboard failed to start on {host}:{port}: {exc}",
                         level="error", source="dashboard")
            QMessageBox.warning(self, "ROTORLINK", f"Could not start the local dashboard on "
                                f"{host}:{port}:\n{exc}")
            return
        self.bus.log(f"dashboard serving on {self._dash_url}", source="dashboard")
        webbrowser.open(self._dash_url)

    # ======================================================================= #
    # teardown
    # ======================================================================= #
    def _confirm_close_while_busy(self) -> bool:
        """Ask before closing while an operation that changes the goggles runs.

        The work runs on a daemon thread that dies with the app, part-way through.
        A read-only check needs no question."""
        cur = self.registry.current_op or {}
        op = cur.get("op")
        if not self.registry.busy or op == "check":
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setTextFormat(Qt.RichText)
        box.setWindowTitle("ROTORLINK is still working")
        box.setText(f"<b>{html.escape((op or 'An operation').capitalize())} is still running.</b>")
        box.setInformativeText(
            "Closing now stops it part-way and can leave the goggles' protection switched "
            "off. If you close anyway, power the goggles off and on afterwards (that always "
            "restores it), then run it again.")
        keep = box.addButton("Keep ROTORLINK open", QMessageBox.RejectRole)
        leave = box.addButton("Close anyway", QMessageBox.DestructiveRole)
        box.setDefaultButton(keep)
        box.setEscapeButton(keep)
        box.exec()
        return box.clickedButton() is leave

    def closeEvent(self, event) -> None:
        if not self._confirm_close_while_busy():
            event.ignore()
            return
        try:
            self._timer.stop()
            self._unsub()
            self._detach_overlay()
            self.overlay.close_all()
        except Exception:  # noqa: BLE001
            pass
        if self._httpd is not None:
            httpd, self._httpd = self._httpd, None
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:  # noqa: BLE001
                pass
        # Stop any stream so FFmpeg and the sockets are released now rather than
        # orphaned; the goggles' watchdog then returns them to stock on its own.
        try:
            self.registry.shutdown()
        except Exception:  # noqa: BLE001
            pass
        event.accept()
