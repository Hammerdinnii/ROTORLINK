"""The font pack manager: import, preview, choose and remove font packs.

Packs live on this PC in ``<data>/fonts`` (:class:`~opendj.osd.fonts.FontStore`).
Importing validates a pack completely before anything is moved into place, so
a broken pack is refused with the reason and never half-installed. The stock
font is always listed and cannot be removed.
"""
from __future__ import annotations

import html
import re
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
)

from ..core.errors import OpendjError
from ..osd.fonts import STOCK_ID
from ..osd.preview import font_specimen
from ..osd.theme import theme_for
from .overlay import canvas_to_qimage


class FontsDialog(QDialog):
    def __init__(self, pctx, parent=None):
        super().__init__(parent)
        self.pctx = pctx
        self.store = pctx.fonts
        self.setWindowTitle("Font packs")
        self.resize(860, 560)

        lay = QVBoxLayout(self)
        self.notice = QLabel("")
        self.notice.setWordWrap(True)
        self.notice.setProperty("class", "muted")
        lay.addWidget(self.notice)

        body = QHBoxLayout()
        self.list = QListWidget()
        self.list.setObjectName("packs")
        self.list.setMinimumWidth(260)
        self.list.currentItemChanged.connect(lambda *_: self._show_selected())
        body.addWidget(self.list, 2)

        right = QVBoxLayout()
        self.preview = QLabel()
        self.preview.setObjectName("specimen")
        self.preview.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.preview.setWordWrap(True)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.preview)
        right.addWidget(scroll, 1)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.RichText)
        right.addWidget(self.info)
        body.addLayout(right, 3)
        lay.addLayout(body, 1)

        row = QHBoxLayout()
        imp_dir = QPushButton("Import folder…")
        imp_dir.setToolTip("A folder with font.json and its PNG glyph sheets.")
        imp_dir.clicked.connect(self._import_folder)
        imp_file = QPushButton("Import .zip or PNG…")
        imp_file.setToolTip("A .zip of a pack, or one PNG glyph sheet (common OSD layouts are recognised).")
        imp_file.clicked.connect(self._import_file)
        self.use_btn = QPushButton("Use this font")
        self.use_btn.setObjectName("primary")
        self.use_btn.clicked.connect(self._use)
        self.remove_btn = QPushButton("Remove")
        self.remove_btn.setObjectName("danger")
        self.remove_btn.clicked.connect(self._remove)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        for b in (imp_dir, imp_file):
            row.addWidget(b)
        row.addStretch(1)
        for b in (self.use_btn, self.remove_btn, close):
            row.addWidget(b)
        lay.addLayout(row)

        self.reload()

    # -- list ---------------------------------------------------------------
    def reload(self, select: Optional[str] = None) -> None:
        current = self.pctx.config.osd.font
        select = select or current
        enabled = self.pctx.is_recorded_installed("osd_font")
        self.notice.setText(
            "Packs are kept on this PC and drawn into the stream; nothing is sent to the goggles."
            + ("" if enabled else "  The OSD / Font Engine is not installed, so the goggles use "
               "the stock font until you install it."))
        self.list.clear()
        for info in self.store.list():
            mark = "✓ " if info.id == current else "    "
            item = QListWidgetItem(f"{mark}{info.name}")
            item.setData(Qt.UserRole, info)
            item.setToolTip(info.detail)
            if not info.ok:
                item.setForeground(QColor("#f26b6b"))
            self.list.addItem(item)
            if info.id == select:
                self.list.setCurrentItem(item)
        if self.list.currentItem() is None and self.list.count():
            self.list.setCurrentRow(0)

    def _selected(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _show_selected(self) -> None:
        info = self._selected()
        self.use_btn.setEnabled(bool(info and info.ok))
        self.remove_btn.setEnabled(bool(info and not info.builtin))
        if info is None:
            self.preview.clear()
            self.info.setText("")
            return
        rows = [("Id", info.id), ("Status", info.detail)]
        if info.author:
            rows.append(("Author", info.author))
        if info.license:
            rows.append(("Licence", info.license))
        self.info.setText("<br>".join(f'<span style="color:#8b98a6">{html.escape(k)}</span>&nbsp; '
                                      f'{html.escape(str(v))}' for k, v in rows))
        if not info.ok:
            self.preview.setText("This pack cannot be used. The menu falls back to the stock font.")
            return
        try:
            font = self.store.load(info.id)
            osd = self.pctx.config.osd
            # Drawn at the goggles' size: 1 px here is 1 px of the 1080p panel.
            img = canvas_to_qimage(font_specimen(font, text_px=min(osd.text_px, 30),
                                                 theme=theme_for(osd.theme, osd.accent)))
            self.preview.setPixmap(QPixmap.fromImage(img))
        except OpendjError as exc:
            self.preview.setText(exc.message)

    # -- actions ------------------------------------------------------------
    def _import(self, path: str, **kw) -> None:
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            info = self.store.import_path(path, **kw)
        except OpendjError as exc:
            QGuiApplication.restoreOverrideCursor()
            if path.lower().endswith(".png") and "cell" not in kw:
                cell = self._ask_cell(exc)
                if cell:
                    self._import(path, cell=cell)
                return
            QMessageBox.warning(self, "Import failed", str(exc))
            return
        QGuiApplication.restoreOverrideCursor()
        self.pctx.bus.log(f"font pack '{info.id}' imported", source="fonts")
        self.reload(select=info.id)

    def _ask_cell(self, exc) -> Optional[tuple]:
        text, ok = QInputDialog.getText(
            self, "Glyph size",
            f"{exc.message}\n\nGive the size of one glyph cell in pixels (for example 12x18):")
        m = re.fullmatch(r"\s*(\d{1,3})\s*[x×]\s*(\d{1,3})\s*", text or "")
        return (int(m.group(1)), int(m.group(2))) if ok and m else None

    def _import_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose a font pack folder")
        if path:
            self._import(path)

    def _import_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose a font pack", "",
                                              "Font packs (*.zip *.png)")
        if path:
            self._import(path)

    def _use(self) -> None:
        info = self._selected()
        if info and info.ok:
            self.pctx.update_osd(font=info.id)
            self.reload(select=info.id)

    def _remove(self) -> None:
        info = self._selected()
        if not info or info.builtin:
            return
        if QMessageBox.question(self, "Remove font pack",
                                f"Remove '{info.name}' from this PC?") != QMessageBox.Yes:
            return
        try:
            self.store.remove(info.id)
        except OpendjError as exc:
            QMessageBox.warning(self, "Remove failed", str(exc))
            return
        if self.pctx.config.osd.font == info.id:
            self.pctx.update_osd(font=STOCK_ID)
        self.reload()
