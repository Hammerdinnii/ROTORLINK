"""The "On-goggles menu" card: drive and check the menu from the PC.

The pilot normally works the menu with the goggles' joystick. These buttons
send the same keys, which helps when setting things up at the desk or when the
goggles' button codes are not learned yet (``rotorlink buttons --learn``).
"""
from __future__ import annotations

from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ..osd.menu import Key


class MenuPanel(QFrame):
    KEYS = ((Key.LEFT, "◀"), (Key.UP, "▲"), (Key.DOWN, "▼"), (Key.RIGHT, "▶"),
            (Key.OK, "OK"), (Key.BACK, "Back"))

    def __init__(self, pctx, registry, on_fonts, parent=None, title: str = "On-goggles menu"):
        super().__init__(parent)
        self.pctx, self.registry = pctx, registry
        self.setProperty("class", "card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 13, 16, 13)
        lay.setSpacing(6)

        head = QHBoxLayout()
        if title:
            heading = QLabel(title)
            heading.setProperty("class", "h2")
            head.addWidget(heading)
        head.addStretch(1)
        self.pill = QLabel("—")
        self.pill.setProperty("class", "pill pill-muted")
        head.addWidget(self.pill)
        lay.addLayout(head)

        self.hint = QLabel("")
        self.hint.setProperty("class", "muted")
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.open_btn = QPushButton("Open menu")
        self.open_btn.setObjectName("primary")
        self.open_btn.clicked.connect(self._toggle)
        row.addWidget(self.open_btn)
        row.addStretch(1)
        fonts = QPushButton("Font packs…")
        fonts.clicked.connect(on_fonts)
        row.addWidget(fonts)
        lay.addLayout(row)

        # the joystick keys on their own row, so the panel fits the narrowest window
        keys = QHBoxLayout()
        keys.setSpacing(6)
        self.key_btns = []
        for key, text in self.KEYS:
            b = QPushButton(text)
            b.setFixedWidth(48 if len(text) == 1 else 66)
            b.clicked.connect(lambda _=False, k=key: self._press(k))
            keys.addWidget(b)
            self.key_btns.append(b)
        keys.addStretch(1)
        lay.addLayout(keys)
        self.update_status({})

    def _controller(self):
        return self.registry.get("osd_menu").controller(self.pctx)

    def _toggle(self) -> None:
        self._controller().toggle()
        self.sync()

    def _press(self, key: Key) -> None:
        self._controller().press(key)
        self.sync()

    def sync(self) -> None:
        """Match the buttons to the menu (it may have been opened from the goggles)."""
        is_open = self._controller().is_open
        self.open_btn.setText("Close menu" if is_open else "Open menu")
        for b in self.key_btns:
            b.setEnabled(is_open)

    def update_status(self, statuses: dict) -> None:
        st = statuses.get("osd_menu") or {}
        installed = bool(st.get("installed"))
        self.open_btn.setEnabled(installed)
        if not installed:
            text, kind = "not installed", "muted"
            self.hint.setText("Install the On-goggles Menu on the Plugins page. It is drawn into "
                              "the Sim Display stream; the goggles' own ROTORLINK menu comes with "
                              "ROTORLINK itself.")
        else:
            reader = (st.get("data") or {}).get("reader", "stopped")
            text, kind = {"reading": ("buttons live", "ok"),
                          "waiting": ("waiting for goggles", "muted"),
                          "unavailable": ("no buttons", "warn")}.get(reader, (reader, "muted"))
            self.hint.setText("While Sim Display streams, double-press Back on the goggles to open "
                              "it on the right of the view. These buttons work it from the PC too. "
                              "With no PC attached, the same double press (or More › ROTORLINK Menu) "
                              "opens the goggles' own menu.")
        self.pill.setText(text)
        self.pill.setProperty("class", f"pill pill-{kind}")
        self.pill.style().unpolish(self.pill)
        self.pill.style().polish(self.pill)
        if installed:
            self.sync()
        else:
            for b in self.key_btns:
                b.setEnabled(False)
