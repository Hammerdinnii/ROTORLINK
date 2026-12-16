"""Windows for adding plugins: review one before it may run, or start a new one.

:class:`ReviewPluginDialog` is shown before a shared plugin is added (from a
folder or a ``.zip``) and before a plugin already in the plugins folder is
trusted. It shows what the plugin says about itself, every file it holds, and
what trusting it means. Nothing in the plugin has run when it opens.

:class:`NewPluginDialog` asks for an id and a name and writes the working
starting point that ``opendj plugins new`` writes.
"""
from __future__ import annotations

import re

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
)

from ..plugins import external
from ..plugins.manage import StagedPlugin
from .icons import initials, tile_color
from .plugin_cards import set_class


def _size(n: int) -> str:
    if n < 1024:
        return f"{n} bytes"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


class ReviewPluginDialog(QDialog):
    """Review a third-party plugin. ``adding``: it is being added (else trusted)."""

    def __init__(self, staged: StagedPlugin, adding: bool, parent=None):
        super().__init__(parent)
        m = staged.manifest
        self.setWindowTitle("Add a plugin" if adding else "Review a plugin")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(14)
        tile = QLabel(initials(m.name))
        tile.setFixedSize(52, 52)
        tile.setAlignment(Qt.AlignCenter)
        set_class(tile, "mono")
        tile.setStyleSheet(f"background: {tile_color(m.id, 0, False)}; font-size: 17px; border-radius: 13px;")
        head.addWidget(tile)
        names = QVBoxLayout()
        names.setSpacing(2)
        title = QLabel(m.name)
        title.setObjectName("pageTitle")
        title.setStyleSheet("font-size: 19px;")
        names.addWidget(title)
        bits = [f"v{m.version}" if m.version else "", f"by {m.author}" if m.author else "author unknown",
                f"id {m.id}"]
        meta = QLabel(" · ".join(b for b in bits if b))
        set_class(meta, "muted")
        names.addWidget(meta)
        head.addLayout(names, 1)
        lay.addLayout(head)

        if m.summary:
            summary = QLabel(m.summary)
            summary.setWordWrap(True)
            lay.addWidget(summary)

        where = QLabel(f"From {staged.source}")
        set_class(where, "faint")
        where.setWordWrap(True)
        lay.addWidget(where)

        if staged.files:
            files_head = QLabel(f"{len(staged.files)} files, {_size(staged.total_bytes)}")
            set_class(files_head, "h3")
            lay.addWidget(files_head)
            files = QListWidget()
            files.setObjectName("files")
            files.addItems(staged.files[:500])
            files.setFocusPolicy(Qt.NoFocus)
            files.setSelectionMode(QListWidget.NoSelection)
            files.setFixedHeight(min(150, 26 + 22 * len(staged.files)))
            lay.addWidget(files)

        if staged.replaces is not None and adding:
            old = staged.replaces
            ver = f" (v{old.version})" if old.version else ""
            lay.addWidget(self._notice(
                f"This replaces the {old.name}{ver} you added before. "
                "What it saved on this PC is kept.", "notice"))

        self.ok = not staged.problems
        if staged.problems:
            lay.addWidget(self._notice(
                "<b>This plugin can't be used:</b><br>" + "<br>".join(f"• {p}" for p in staged.problems),
                "notice notice-err"))
        else:
            lay.addWidget(self._notice(
                "<b>Only add plugins from people you trust.</b> A plugin is Python code: on this PC "
                "it runs with your permissions. On the goggles ROTORLINK limits it to its own folder, "
                "and refuses system areas, flashing, SELinux and reboots for it. Trust is pinned to "
                "these files: if they change, it stops running until you review it again.",
                "notice"))

        lay.addStretch(1)
        row = QHBoxLayout()
        if staged.folder is not None and not adding:
            open_btn = QPushButton("Open its folder")
            open_btn.setObjectName("ghost")
            open_btn.clicked.connect(
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(staged.folder))))
            row.addWidget(open_btn)
        row.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        if self.ok:
            go = QPushButton("Add and trust" if adding else "Trust it")
            go.setObjectName("primary")
            go.clicked.connect(self.accept)
            row.addWidget(go)
            cancel.setDefault(False)
            go.setDefault(True)
        lay.addLayout(row)

    @staticmethod
    def _notice(html: str, cls: str) -> QFrame:
        box = QFrame()
        set_class(box, cls)
        inner = QVBoxLayout(box)
        inner.setContentsMargins(14, 11, 14, 11)
        text = QLabel(html)
        text.setWordWrap(True)
        text.setTextFormat(Qt.RichText)
        inner.addWidget(text)
        return box


class NewPluginDialog(QDialog):
    """Ask for the id, name and author of a new plugin."""

    def __init__(self, taken_ids, parent=None):
        super().__init__(parent)
        self.taken = set(taken_ids)
        self.setWindowTitle("Create a plugin")
        self.setMinimumWidth(500)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)

        intro = QLabel("OPENDJ writes a small working plugin (a flight timer) for you to change "
                       "into your own feature. It is trusted for development: it runs as you edit it.")
        intro.setWordWrap(True)
        set_class(intro, "muted")
        lay.addWidget(intro)

        form = QFormLayout()
        form.setSpacing(10)
        self.name = QLineEdit()
        self.name.setPlaceholderText("Flight timer")
        self.pid = QLineEdit()
        self.pid.setPlaceholderText("flight_timer")
        self.author = QLineEdit()
        self.author.setPlaceholderText("optional")
        form.addRow("Name", self.name)
        form.addRow("Id", self.pid)
        form.addRow("Author", self.author)
        lay.addLayout(form)

        self.error = QLabel("")
        set_class(self.error, "detail")
        self.error.setStyleSheet("color: #f26b6b;")
        lay.addWidget(self.error)

        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.go = QPushButton("Create")
        self.go.setObjectName("primary")
        self.go.clicked.connect(self.accept)
        self.go.setDefault(True)
        row.addWidget(cancel)
        row.addWidget(self.go)
        lay.addLayout(row)

        self._id_edited = False
        self.name.textEdited.connect(self._name_changed)
        self.pid.textEdited.connect(self._id_changed)
        self._validate()

    def _name_changed(self, text: str) -> None:
        if not self._id_edited:
            self.pid.setText(re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40])
        self._validate()

    def _id_changed(self, _text: str) -> None:
        self._id_edited = True
        self._validate()

    def _validate(self) -> None:
        pid = self.pid.text().strip()
        msg = ""
        if pid and not external.ID_RE.match(pid):
            msg = "The id: 2-40 characters, a-z, 0-9 and _, starting with a letter."
        elif pid in self.taken:
            msg = f"There is already a plugin with the id '{pid}'."
        self.error.setText(msg)
        self.go.setEnabled(bool(pid) and not msg)

    def values(self):
        return self.pid.text().strip(), self.name.text().strip(), self.author.text().strip()
