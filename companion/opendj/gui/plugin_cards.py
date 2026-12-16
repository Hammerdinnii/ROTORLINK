"""The plugin cards on the Plugins page, and the grid that holds them.

A card shows one plugin: its initials tile, name, maturity and origin, a status
pill, what it does, and the one or two buttons that make sense right now
(Install; Start or Stop and Uninstall; Review and trust for a plugin someone
shared; "Manage in the app" for a mod the ROTORLINK web app installs). Rarer
actions for third-party plugins (open its folder, untrust, remove) sit in the
card's "⋯" menu.

Cards never act on their own: they call ``on_action(plugin_id, op)`` for the
lifecycle (install, uninstall, start, stop) and ``on_manage(plugin_id, what)``
for the rest (third-party housekeeping, "app", "customize"), and the main window
does the work.
"""
from __future__ import annotations

from typing import Callable, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..plugins.base import Plugin
from .icons import initials, tile_color

BUSY_TEXT = {"install": "Installing…", "uninstall": "Uninstalling…", "start": "Starting…",
             "stop": "Stopping…"}


def repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()


def set_class(w: QWidget, value: str) -> None:
    w.setProperty("class", value)
    repolish(w)


def has_runtime(plugin: Plugin) -> bool:
    """Does the plugin have something to Start (a stream, a reader, a timer)?"""
    return type(plugin).start is not Plugin.start


def _friendly_detail(st: dict) -> str:
    """The status line, in plain words for the cases the window handles itself."""
    detail = (st.get("detail") or "").strip()
    maturity = st.get("maturity")
    if maturity == "untrusted":
        if "files changed" in detail:
            return "Its files changed since you trusted it. Nothing in it has run. Review it again."
        if "changed version" in detail:
            return "It changed version since you trusted it. Nothing in it has run. Review it again."
        if "another place" in detail:
            return "It was trusted in another folder. Nothing in it has run. Review it again."
        return "Added, not trusted yet: nothing in it has run. Review it before you install it."
    if maturity == "broken" and "cannot load:" in detail:
        return "Can't load: " + detail.split("cannot load:", 1)[1].strip()
    return detail


class PluginCard(QFrame):
    def __init__(self, plugin: Plugin, index: int, requires_names: List[str],
                 on_action: Callable[[str, str], None], on_manage: Callable[[str, str], None]):
        super().__init__()
        self.plugin = plugin
        self.plugin_id = plugin.id
        self.on_action, self.on_manage = on_action, on_manage
        self.third_party = getattr(plugin, "origin", "built-in") != "built-in"
        manifest = getattr(plugin, "manifest", None)
        self.source = getattr(manifest, "source", "") if self.third_party else ""
        self.runtime = has_runtime(plugin)
        self._requires = requires_names
        self._sig = None
        self._buttons: List[QWidget] = []
        set_class(self, "card")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)

        info = plugin.info
        head = QHBoxLayout()
        head.setSpacing(12)
        tile = QLabel(initials(info.name))
        tile.setFixedSize(42, 42)
        tile.setAlignment(Qt.AlignCenter)
        set_class(tile, "mono")
        tile.setStyleSheet(f"background: {tile_color(info.id, index, not self.third_party)};")
        head.addWidget(tile, 0, Qt.AlignTop)

        names = QVBoxLayout()
        names.setSpacing(1)
        name = QLabel(info.name)
        set_class(name, "pluginName")
        names.addWidget(name)
        self.meta = QLabel(self._meta_text(info.maturity))
        set_class(self.meta, "meta")
        names.addWidget(self.meta)
        head.addLayout(names, 1)

        self.pill = QLabel("…")
        set_class(self.pill, "pill pill-muted")
        head.addWidget(self.pill, 0, Qt.AlignTop)
        root.addLayout(head)

        self.summary = QLabel(info.summary)
        set_class(self.summary, "muted")
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)

        self.detail = QLabel("")
        set_class(self.detail, "faint")
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(self.detail)
        root.addStretch(1)

        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        root.addLayout(self.actions)

        self.more: Optional[QToolButton] = None
        if self.third_party:
            self.more = QToolButton()
            self.more.setObjectName("more")
            self.more.setText("⋯")
            self.more.setToolTip("More for this plugin")
            self.more.setPopupMode(QToolButton.InstantPopup)
            self.more.setMenu(QMenu(self.more))

    # -- text -----------------------------------------------------------------
    def _meta_text(self, maturity: str) -> str:
        info = self.plugin.info
        if not self.third_party:
            return f"{maturity.capitalize()} · Built-in"
        bits = ["Third-party"]
        if info.version:
            bits.append(f"v{info.version}")
        if info.author:
            bits.append(f"by {info.author}")
        return " · ".join(bits)

    def _pill(self, text: str, kind: str) -> None:
        self.pill.setText(text)
        set_class(self.pill, f"pill pill-{kind}")

    # -- buttons ------------------------------------------------------------
    def _clear_buttons(self) -> None:
        while self.actions.count():
            item = self.actions.takeAt(0)
            w = item.widget()
            if w is not None and w is not self.more:
                w.setParent(None)            # gone now, not at the next event-loop pass
                w.deleteLater()
        self._buttons = []

    def _button(self, text: str, op: Optional[str], kind: str = "", enabled: bool = True,
                manage: bool = False, tip: str = "") -> QPushButton:
        b = QPushButton(text)
        if kind:
            b.setObjectName(kind)
        b.setEnabled(enabled)
        b.setCursor(Qt.PointingHandCursor)
        if tip:
            b.setToolTip(tip)
        if op:
            target = self.on_manage if manage else self.on_action
            b.clicked.connect(lambda _=False, o=op: target(self.plugin_id, o))
        self.actions.addWidget(b)
        self._buttons.append(b)
        return b

    def _fill_menu(self, installed: bool, trusted: bool, busy: bool) -> None:
        menu = self.more.menu()
        menu.clear()
        folder = self.source == "folder"
        if folder:
            menu.addAction("Open its folder", lambda: self.on_manage(self.plugin_id, "folder"))
        if trusted:
            a = menu.addAction("Stop trusting it", lambda: self.on_manage(self.plugin_id, "untrust"))
            a.setEnabled(not installed and not busy)
            if installed:
                a.setToolTip("Uninstall it first.")
        if folder:
            menu.addSeparator()
            a = menu.addAction("Remove from this PC…", lambda: self.on_manage(self.plugin_id, "remove"))
            a.setEnabled(not installed and not busy)
        menu.setToolTipsVisible(True)
        self.more.setEnabled(not menu.isEmpty())

    # -- render -------------------------------------------------------------
    def update_status(self, st: dict, busy: bool, busy_op: Optional[str]) -> None:
        available = bool(st.get("available"))
        installed = bool(st.get("installed"))
        running = bool(st.get("running"))
        maturity = st.get("maturity", "")
        managed = bool(st.get("managed_by_app"))           # a mod the ROTORLINK app installs
        installable = (st.get("data") or {}).get("installable", True) is not False
        detail = _friendly_detail(st)
        sig = (available, installed, running, maturity, detail, busy, busy_op, managed, installable)
        if sig == self._sig:
            return
        self._sig = sig

        self._clear_buttons()
        idle = not busy
        if busy_op:                                   # this card's own operation
            self._pill(BUSY_TEXT.get(busy_op, "Working…").rstrip("…"), "info")
            self._button(BUSY_TEXT.get(busy_op, "Working…"), None, "primary", enabled=False)
        elif maturity == "untrusted":
            self._pill("Needs review", "warn")
            self._button("Review and trust…", "review", "primary", enabled=idle, manage=True)
        elif maturity == "broken":
            self._pill("Can't load", "err")
        elif not available:
            self._pill(maturity.capitalize() if maturity else "Unavailable", "muted")
        elif managed:
            self._pill(("Running" if running else "Installed") if installed else "Not installed",
                       "ok" if installed else "muted")
            if installed and running:
                self._button("Stop", "stop", enabled=idle)
            elif installed and self.runtime:
                self._button("Start", "start", "primary", enabled=idle)
            self._button("Manage in the app…", "app", "" if installed else "primary", enabled=idle,
                         manage=True, tip="Install, update or remove the mod in the ROTORLINK app.")
        elif not installable:
            self._pill("PC only", "muted")
            if self.plugin_id == "dji_ui_theme":
                self._button("Customize…", "customize", enabled=idle, manage=True,
                             tip="Preview DJI UI colours & fonts on this PC.")
        elif installed:
            self._pill("Running" if running else "Installed", "ok")
            if running:
                self._button("Stop", "stop", enabled=idle)
            elif self.runtime:
                self._button("Start", "start", "primary", enabled=idle)
            if self.plugin_id == "dji_ui_theme":
                self._button("Customize…", "customize", enabled=idle, manage=True,
                             tip="Open the Base DJI UI Theme & Font Studio.")
            self._button("Uninstall", "uninstall", "danger", enabled=idle)
        else:
            self._pill("Not installed", "muted")
            self._button("Install", "install", "primary", enabled=idle)
            if self.plugin_id == "dji_ui_theme":
                self._button("Customize…", "customize", enabled=idle, manage=True,
                             tip="Preview and configure Base DJI UI colors & fonts before installing.")
            if self._requires:
                detail = (detail + "\n" if detail else "") + "Also installs: " + ", ".join(self._requires)

        self.actions.addStretch(1)
        if self.more is not None:
            trusted = maturity not in ("untrusted", "broken")
            self._fill_menu(installed, trusted, busy)
            self.actions.addWidget(self.more)
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))


class PluginGrid(QWidget):
    """Cards in two columns when there is room, one when there is not."""

    WIDE = 760

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("page")
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(14)
        self._grid.setVerticalSpacing(14)
        self._cards: List[PluginCard] = []
        self._cols = 0

    def set_cards(self, cards: List[PluginCard]) -> None:
        for c in self._cards:
            self._grid.removeWidget(c)
            c.deleteLater()
        self._cards = list(cards)
        self._cols = 0
        self._reflow()

    def cards(self) -> List[PluginCard]:
        return list(self._cards)

    def _reflow(self) -> None:
        cols = 2 if self.width() >= self.WIDE else 1
        if cols == self._cols:
            return
        self._cols = cols
        for c in self._cards:
            self._grid.removeWidget(c)
        for i, c in enumerate(self._cards):
            self._grid.addWidget(c, i // cols, i % cols)
        for col in range(2):
            self._grid.setColumnStretch(col, 1 if col < cols else 0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reflow()
