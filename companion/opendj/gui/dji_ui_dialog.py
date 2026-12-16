"""Companion GUI card & interactive studio for safe RAM-only Base DJI UI theming & fonts."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ..core.errors import OpendjError
from ..dji_ui.fonts import BUILTIN_DJI_FONTS, STOCK_DJI_FONT
from ..dji_ui.presets import (
    DJI_PRESETS,
    effective_colors,
    normalize_hex_color,
    preset_for,
    render_dji_ui_preview,
)

_BUILTIN_IDS = {STOCK_DJI_FONT, *(b[0] for b in BUILTIN_DJI_FONTS)}


def _swatch_style(hex_color: str) -> str:
    c = normalize_hex_color(hex_color, "#38BDF8")
    r, g, b = int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)
    luma = (r * 77 + g * 150 + b * 29) >> 8
    fg = "#0B1324" if luma >= 150 else "#F8FAFC"
    return (
        f"background-color: {c}; color: {fg}; font-weight: 600; "
        "border: 1px solid rgba(255,255,255,0.28); border-radius: 5px; padding: 5px 10px;"
    )


def _import_dji_font_interactive(pctx, parent: QWidget) -> str | None:
    path, _ = QFileDialog.getOpenFileName(
        parent,
        "Import Base DJI UI Font (7-Gate SFNT Validated)",
        "",
        "TrueType / OpenType Fonts (*.ttf *.otf *.ttc)",
    )
    if not path:
        return None
    try:
        info = pctx.dji_fonts.import_file(Path(path))
    except OpendjError as exc:
        msg = exc.message + (f"\n\n{exc.hint}" if exc.hint else "")
        QMessageBox.warning(parent, "Font Safety Check Refused File", msg)
        return None
    pctx.update_dji_ui(font=info.id)
    return info.id


class DjiUiDialog(QDialog):
    """Full interactive Base DJI UI Color & Font Studio with live HUD preview."""

    def __init__(self, pctx, parent=None):
        super().__init__(parent)
        self.pctx = pctx
        self._syncing = False
        self.setWindowTitle("DJI Base UI · Theme & Font Studio (100% RAM-Only)")
        self.resize(980, 600)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        banner = QLabel(
            "All Base DJI UI color & font customizations run 100% in goggles RAM "
            "(never touching /system or live camera video). Unchecking 'Enable' or "
            "power-cycling always restores factory DJI UI."
        )
        banner.setWordWrap(True)
        banner.setProperty("class", "muted")
        root.addWidget(banner)

        body = QHBoxLayout()
        body.setSpacing(18)

        # ---- Left Controls Column ----
        left = QVBoxLayout()
        left.setSpacing(10)

        self.enable_cb = QCheckBox("Enable Base DJI UI customization in RAM")
        self.enable_cb.toggled.connect(self._on_enabled_toggled)
        left.addWidget(self.enable_cb)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        grid.addWidget(QLabel("Color preset"), 0, 0)
        self.preset_combo = QComboBox()
        for p in DJI_PRESETS.values():
            self.preset_combo.addItem(p.name, p.id)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        grid.addWidget(self.preset_combo, 0, 1)

        self.preset_summary = QLabel("")
        self.preset_summary.setWordWrap(True)
        self.preset_summary.setProperty("class", "faint")
        grid.addWidget(self.preset_summary, 1, 0, 1, 2)

        grid.addWidget(QLabel("Accent / highlights"), 2, 0)
        self.accent_btn = QPushButton("#38BDF8")
        self.accent_btn.clicked.connect(
            lambda: self._pick_color("accent_hex", "Choose Accent / Highlight Color")
        )
        grid.addWidget(self.accent_btn, 2, 1)

        grid.addWidget(QLabel("Menu & HUD text"), 3, 0)
        self.text_btn = QPushButton("#E0F2FE")
        self.text_btn.clicked.connect(
            lambda: self._pick_color("text_hex", "Choose Menu & Telemetry Text Color")
        )
        grid.addWidget(self.text_btn, 3, 1)

        grid.addWidget(QLabel("Dark panel tint"), 4, 0)
        self.panel_btn = QPushButton("#0B1324")
        self.panel_btn.clicked.connect(
            lambda: self._pick_color("panel_hex", "Choose Translucent Panel Color")
        )
        grid.addWidget(self.panel_btn, 4, 1)

        self.tint_label = QLabel("Panel tint (75%)")
        grid.addWidget(self.tint_label, 5, 0)
        self.tint_slider = QSlider(Qt.Horizontal)
        self.tint_slider.setRange(0, 100)
        self.tint_slider.setSingleStep(5)
        self.tint_slider.valueChanged.connect(self._on_tint_changed)
        grid.addWidget(self.tint_slider, 5, 1)

        grid.addWidget(QLabel("Base DJI UI font"), 6, 0)
        self.font_combo = QComboBox()
        self.font_combo.currentIndexChanged.connect(self._on_font_changed)
        grid.addWidget(self.font_combo, 6, 1)

        left.addLayout(grid)

        font_btns = QHBoxLayout()
        font_btns.setSpacing(8)
        self.import_font_btn = QPushButton("Import .ttf / .otf…")
        self.import_font_btn.setToolTip("Validates font through 7 SFNT safety gates before storing.")
        self.import_font_btn.clicked.connect(self._on_import_font)
        self.remove_font_btn = QPushButton("Remove font")
        self.remove_font_btn.setObjectName("danger")
        self.remove_font_btn.clicked.connect(self._on_remove_font)
        font_btns.addWidget(self.import_font_btn)
        font_btns.addWidget(self.remove_font_btn)
        font_btns.addStretch(1)
        left.addLayout(font_btns)

        self.font_desc = QLabel("")
        self.font_desc.setWordWrap(True)
        self.font_desc.setProperty("class", "faint")
        left.addWidget(self.font_desc)

        self.warn_cb = QCheckBox("Keep red/amber flight warnings (Low Battery && Link Alerts)")
        self.warn_cb.setToolTip(
            "Recommended ON: preserves DJI's critical red & amber alert badges even under custom themes."
        )
        self.warn_cb.toggled.connect(self._on_warnings_toggled)
        left.addWidget(self.warn_cb)

        left.addStretch(1)
        body.addLayout(left, 4)

        # ---- Right Live Preview Column ----
        right = QVBoxLayout()
        right.setSpacing(6)
        phead = QLabel("Live Base DJI UI Preview (VIDEO0 camera feed untouched)")
        phead.setProperty("class", "h3")
        right.addWidget(phead)

        self.preview_label = QLabel()
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setMinimumSize(520, 294)
        self.preview_label.setStyleSheet(
            "background-color: #090d14; border: 1px solid #263244; border-radius: 8px; padding: 4px;"
        )
        right.addWidget(self.preview_label, 1)

        safety_note = QLabel(
            "Safety gates active: VIDEO0 alpha=0 camera pass-through · 7-gate SFNT font validator · "
            "4-strike automatic stock fallback · microSD ROTORLINK_DISABLE kill-switch."
        )
        safety_note.setWordWrap(True)
        safety_note.setProperty("class", "faint")
        right.addWidget(safety_note)
        body.addLayout(right, 6)

        root.addLayout(body, 1)

        # ---- Bottom Action Row ----
        foot = QHBoxLayout()
        self.reset_btn = QPushButton("Reset to Stock DJI")
        self.reset_btn.clicked.connect(self._on_reset_stock)
        foot.addWidget(self.reset_btn)
        foot.addStretch(1)
        close_btn = QPushButton("Done")
        close_btn.setObjectName("primary")
        close_btn.clicked.connect(self.accept)
        foot.addWidget(close_btn)
        root.addLayout(foot)

        self.sync_from_config()

    def _reload_font_items(self) -> None:
        cur = self.pctx.config.dji_ui.font
        self.font_combo.blockSignals(True)
        self.font_combo.clear()
        sel_idx = 0
        for idx, info in enumerate(self.pctx.dji_fonts.list()):
            tag = "" if info.builtin else " (imported)"
            self.font_combo.addItem(f"{info.name}{tag}", info.id)
            if info.id.lower() == cur.lower():
                sel_idx = idx
        self.font_combo.setCurrentIndex(sel_idx)
        self.font_combo.blockSignals(False)

    def sync_from_config(self) -> None:
        self._syncing = True
        try:
            d = self.pctx.config.dji_ui
            self.enable_cb.setChecked(bool(d.enabled))
            p = preset_for(d.preset)
            p_idx = self.preset_combo.findData(p.id)
            if p_idx >= 0:
                self.preset_combo.setCurrentIndex(p_idx)
            self.preset_summary.setText(p.summary)

            (ar, ag, ab), (tr, tg, tb), (pr, pg, pb) = effective_colors(d)
            acc_hex = f"#{ar:02X}{ag:02X}{ab:02X}"
            txt_hex = f"#{tr:02X}{tg:02X}{tb:02X}"
            pnl_hex = f"#{pr:02X}{pg:02X}{pb:02X}"
            for btn, hx in ((self.accent_btn, acc_hex), (self.text_btn, txt_hex), (self.panel_btn, pnl_hex)):
                btn.setText(hx)
                btn.setStyleSheet(_swatch_style(hx))

            self.tint_slider.setValue(int(d.tint_strength))
            self.tint_label.setText(f"Panel tint ({int(d.tint_strength)}%)")
            self.warn_cb.setChecked(bool(d.preserve_warnings))

            self._reload_font_items()
            finfo = self.pctx.dji_fonts.resolve(d.font)
            self.font_desc.setText(finfo.description)
            self.remove_font_btn.setEnabled(finfo.id not in _BUILTIN_IDS)
            self._render_preview(finfo.path)
        finally:
            self._syncing = False

    def _render_preview(self, font_path: Path | None) -> None:
        png = render_dji_ui_preview(self.pctx.config.dji_ui, font_path=font_path, size=(760, 428))
        self._last_preview_pix = QPixmap()
        self._last_preview_pix.loadFromData(png, "PNG")
        self._fit_preview_pixmap()

    def _fit_preview_pixmap(self) -> None:
        pix = getattr(self, "_last_preview_pix", None)
        if pix is None or pix.isNull():
            return
        cr = self.preview_label.contentsRect()
        tw = cr.width() - 8 if (self.isVisible() and cr.width() > 100) else 528
        th = cr.height() - 8 if (self.isVisible() and cr.height() > 80) else 297
        self.preview_label.setPixmap(
            pix.scaled(tw, th, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        )

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._fit_preview_pixmap()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().showEvent(event)
        self._fit_preview_pixmap()

    def _on_enabled_toggled(self, checked: bool) -> None:
        if not self._syncing:
            self.pctx.update_dji_ui(enabled=bool(checked))
            self.sync_from_config()

    def _on_preset_changed(self) -> None:
        if self._syncing:
            return
        pid = self.preset_combo.currentData()
        if pid:
            self.pctx.update_dji_ui(preset=str(pid))
            self.sync_from_config()

    def _pick_color(self, key: str, title: str) -> None:
        cur_hex = getattr(self.pctx.config.dji_ui, key, "#38BDF8")
        chosen = QColorDialog.getColor(QColor(cur_hex), self, title)
        if not chosen.isValid():
            return
        self.pctx.update_dji_ui(**{key: chosen.name().upper(), "preset": "custom"})
        self.sync_from_config()

    def _on_tint_changed(self, val: int) -> None:
        self.tint_label.setText(f"Panel tint ({int(val)}%)")
        if not self._syncing:
            self.pctx.update_dji_ui(tint_strength=int(val))
            finfo = self.pctx.dji_fonts.resolve(self.pctx.config.dji_ui.font)
            self._render_preview(finfo.path)

    def _on_font_changed(self) -> None:
        if self._syncing:
            return
        fid = self.font_combo.currentData()
        if fid:
            self.pctx.update_dji_ui(font=str(fid))
            self.sync_from_config()

    def _on_import_font(self) -> None:
        if _import_dji_font_interactive(self.pctx, self):
            self.sync_from_config()

    def _on_remove_font(self) -> None:
        fid = self.pctx.config.dji_ui.font
        if fid in _BUILTIN_IDS:
            return
        try:
            self.pctx.dji_fonts.remove(fid)
        except OpendjError as exc:
            QMessageBox.warning(self, "ROTORLINK", exc.message)
            return
        self.pctx.update_dji_ui(font=STOCK_DJI_FONT)
        self.sync_from_config()

    def _on_warnings_toggled(self, checked: bool) -> None:
        if not self._syncing:
            self.pctx.update_dji_ui(preserve_warnings=bool(checked))
            self.sync_from_config()

    def _on_reset_stock(self) -> None:
        self.pctx.update_dji_ui(
            enabled=True,
            preset="stock",
            font=STOCK_DJI_FONT,
            preserve_warnings=True,
            tint_strength=75,
        )
        self.sync_from_config()


class DjiUiPanel(QFrame):
    """Card on the 'Menu & fonts' page for quick Base DJI UI theming, fonts & live preview."""

    def __init__(self, pctx, registry, parent=None, title: str = "DJI Base UI · Colors & Fonts"):
        super().__init__(parent)
        self.pctx = pctx
        self.registry = registry
        self._syncing = False
        self.setProperty("class", "card")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 13, 16, 13)
        lay.setSpacing(8)

        head = QHBoxLayout()
        heading = QLabel(title)
        heading.setProperty("class", "h2")
        head.addWidget(heading)
        head.addStretch(1)
        self.pill = QLabel("RAM-only")
        self.pill.setProperty("class", "pill pill-muted")
        head.addWidget(self.pill)
        lay.addLayout(head)

        self.hint = QLabel(
            "Customize DJI's base goggles menus, telemetry text & fonts 100% in RAM — never touches "
            "/system and never tints live camera video. Switchable here or inside "
            "More › ROTORLINK › DJI Base UI."
        )
        self.hint.setWordWrap(True)
        self.hint.setProperty("class", "muted")
        lay.addWidget(self.hint)

        content = QHBoxLayout()
        content.setSpacing(14)

        controls = QVBoxLayout()
        controls.setSpacing(7)

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("Color preset:"))
        self.preset_combo = QComboBox()
        for p in DJI_PRESETS.values():
            self.preset_combo.addItem(p.name, p.id)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        r1.addWidget(self.preset_combo, 1)
        controls.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("Base UI font:"))
        self.font_combo = QComboBox()
        self.font_combo.currentIndexChanged.connect(self._on_font_changed)
        r2.addWidget(self.font_combo, 1)
        controls.addLayout(r2)

        self.warn_cb = QCheckBox("Keep red/amber flight warnings (Low Battery && Link Alerts)")
        self.warn_cb.toggled.connect(self._on_warn_toggled)
        controls.addWidget(self.warn_cb)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        self.studio_btn = QPushButton("Theme && Font Studio…")
        self.studio_btn.setObjectName("primary")
        self.studio_btn.clicked.connect(self.open_studio)
        self.import_btn = QPushButton("Import .ttf / .otf…")
        self.import_btn.clicked.connect(self._on_import_font)
        self.reset_btn = QPushButton("Stock DJI")
        self.reset_btn.setToolTip("Revert Base DJI UI colors and font to factory Stock DJI.")
        self.reset_btn.clicked.connect(self._on_reset)
        btns.addWidget(self.studio_btn)
        btns.addWidget(self.import_btn)
        btns.addWidget(self.reset_btn)
        btns.addStretch(1)
        controls.addLayout(btns)
        controls.addStretch(1)
        content.addLayout(controls, 5)

        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setFixedSize(320, 180)
        self.preview.setStyleSheet(
            "background-color: #090d14; border: 1px solid #263244; border-radius: 6px; padding: 2px;"
        )
        content.addWidget(self.preview, 0, Qt.AlignVCenter)

        lay.addLayout(content)
        self.sync()
        self.update_status({})

    def sync(self) -> None:
        self._syncing = True
        try:
            d = self.pctx.config.dji_ui
            p = preset_for(d.preset)
            p_idx = self.preset_combo.findData(p.id)
            if p_idx >= 0:
                self.preset_combo.setCurrentIndex(p_idx)

            self.font_combo.clear()
            sel = 0
            for idx, info in enumerate(self.pctx.dji_fonts.list()):
                self.font_combo.addItem(info.name, info.id)
                if info.id.lower() == d.font.lower():
                    sel = idx
            self.font_combo.setCurrentIndex(sel)
            self.warn_cb.setChecked(bool(d.preserve_warnings))

            finfo = self.pctx.dji_fonts.resolve(d.font)
            png = render_dji_ui_preview(d, font_path=finfo.path, size=(560, 315))
            pix = QPixmap()
            pix.loadFromData(png, "PNG")
            self.preview.setPixmap(pix.scaled(314, 174, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        finally:
            self._syncing = False

    def update_status(self, statuses: dict) -> None:
        st = statuses.get("dji_ui_theme") or {}
        installed = bool(st.get("installed"))
        running = bool(st.get("running"))
        d = self.pctx.config.dji_ui
        pname = preset_for(d.preset).name
        if running:
            text, kind = f"active · {pname}", "ok"
        elif installed:
            text, kind = f"installed · {pname}", "ok" if d.enabled else "muted"
        else:
            text, kind = f"preview · {pname}", "muted"
        self.pill.setText(text)
        self.pill.setProperty("class", f"pill pill-{kind}")
        self.pill.style().unpolish(self.pill)
        self.pill.style().polish(self.pill)

    def _on_preset_changed(self) -> None:
        if not self._syncing:
            pid = self.preset_combo.currentData()
            if pid:
                self.pctx.update_dji_ui(preset=str(pid))
                self.sync()

    def _on_font_changed(self) -> None:
        if not self._syncing:
            fid = self.font_combo.currentData()
            if fid:
                self.pctx.update_dji_ui(font=str(fid))
                self.sync()

    def _on_warn_toggled(self, checked: bool) -> None:
        if not self._syncing:
            self.pctx.update_dji_ui(preserve_warnings=bool(checked))
            self.sync()

    def _on_import_font(self) -> None:
        if _import_dji_font_interactive(self.pctx, self):
            self.sync()

    def _on_reset(self) -> None:
        self.pctx.update_dji_ui(
            enabled=True,
            preset="stock",
            font=STOCK_DJI_FONT,
            preserve_warnings=True,
            tint_strength=75,
        )
        self.sync()

    def open_studio(self) -> None:
        DjiUiDialog(self.pctx, self).exec()
        self.sync()
