"""The "Stream" card: what goes into the goggles, at what bitrate, and the PiP.

- **Source**: the desktop, or a capture device (a camera, an HDMI capture card,
  or a USB 5.8 GHz analog receiver, which presents itself as a camera). Applies
  from the next stream start.
- **Bitrate** and **key frame**: applied to a running stream at once, without
  reconnecting (the encoder is swapped at its next key frame; see
  docs/legacy/PIP_AND_BITRATE.md). The slider applies when it is released.
- **Picture-in-picture**: source, corner, size, show/hide. Needs the PiP
  plugin installed (it adds no program to the goggles).

Device lists come from FFmpeg, which can take a second on Windows, so they are
read on a worker thread.
"""
from __future__ import annotations

import threading
import time
from typing import List, Optional

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
)

from ..core.errors import OpendjError, ToolNotFound
from ..media import devices as dv
from ..media import pip as pipm
from ..media.streamer import MBIT_MAX, MBIT_MIN


class _Bridge(QObject):
    devices = Signal(list)
    note = Signal(str)


def _combo_select(combo: QComboBox, value) -> None:
    i = combo.findData(value)
    if i >= 0:
        combo.setCurrentIndex(i)


class StreamPanel(QFrame):
    def __init__(self, pctx, registry, parent=None, title: str = "Stream"):
        super().__init__(parent)
        self.pctx, self.registry = pctx, registry
        self._devices: List[dv.VideoDevice] = []
        self._syncing = False
        self._last_bytes: Optional[tuple] = None
        self._bridge = _Bridge()
        self._bridge.devices.connect(self._on_devices)
        self._bridge.note.connect(self._set_note)
        self.setProperty("class", "card")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 13, 16, 13)
        lay.setSpacing(8)
        head = QHBoxLayout()
        if title:
            heading = QLabel(title)
            heading.setProperty("class", "h2")
            head.addWidget(heading)
        head.addStretch(1)
        self.pill = QLabel("idle")
        self.pill.setProperty("class", "pill pill-muted")
        head.addWidget(self.pill)
        lay.addLayout(head)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        row = 0

        grid.addWidget(self._label("Source"), row, 0)
        self.source = QComboBox()
        self.source.setToolTip("The desktop, or a camera / capture card / USB analog receiver. "
                               "Applies from the next start.")
        self.source.currentIndexChanged.connect(self._source_changed)
        grid.addWidget(self.source, row, 1, 1, 2)
        refresh = QPushButton("Refresh")
        refresh.setToolTip("Look for capture devices again")
        refresh.clicked.connect(self.refresh_devices)
        grid.addWidget(refresh, row, 3)
        row += 1

        grid.addWidget(self._label("Bitrate"), row, 0)
        self.bitrate = QSlider(Qt.Horizontal)
        self.bitrate.setRange(int(MBIT_MIN), int(MBIT_MAX))
        self.bitrate.setSingleStep(1)
        self.bitrate.setPageStep(5)
        self.bitrate.setToolTip("Applies to a running stream at once, without dropping it.")
        self.bitrate.valueChanged.connect(self._bitrate_moved)
        self.bitrate.sliderReleased.connect(self._bitrate_apply)
        grid.addWidget(self.bitrate, row, 1, 1, 2)
        self.bitrate_val = QLabel("")
        self.bitrate_val.setMinimumWidth(70)
        grid.addWidget(self.bitrate_val, row, 3)
        row += 1

        grid.addWidget(self._label("Key frame"), row, 0)
        self.keyframe = QSpinBox()
        self.keyframe.setRange(1, 10)
        self.keyframe.setSuffix(" s")
        self.keyframe.setToolTip("How often the goggles get a full picture. Applies live.")
        self.keyframe.valueChanged.connect(self._keyframe_changed)
        grid.addWidget(self.keyframe, row, 1)
        row += 1
        lay.addLayout(grid)

        self.note = QLabel("")
        self.note.setProperty("class", "muted")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.stats = QLabel("")
        self.stats.setProperty("class", "detail")
        lay.addWidget(self.stats)
        self.note.setVisible(False)
        self.stats.setVisible(False)

        # -- picture-in-picture ------------------------------------------------
        pip_head = QHBoxLayout()
        pip_title = QLabel("Picture-in-picture")
        pip_title.setProperty("class", "h2")
        pip_head.addWidget(pip_title)
        pip_head.addStretch(1)
        self.pip_btn = QPushButton("Show")
        self.pip_btn.clicked.connect(self._pip_toggle)
        pip_head.addWidget(self.pip_btn)
        lay.addLayout(pip_head)
        prow = QHBoxLayout()
        prow.setSpacing(6)
        self.pip_source = QComboBox()
        self.pip_source.setToolTip("Real View (the goggles' own cameras) is research: not yet.")
        self.pip_source.currentIndexChanged.connect(self._pip_changed)
        self.pip_corner = QComboBox()
        for c in pipm.CORNERS:
            self.pip_corner.addItem(c.replace("-", " "), c)
        self.pip_corner.currentIndexChanged.connect(self._pip_changed)
        self.pip_size = QComboBox()
        for n in pipm.SIZES:
            self.pip_size.addItem(f"{n}% wide", n)
        self.pip_size.currentIndexChanged.connect(self._pip_changed)
        prow.addWidget(self.pip_source, 3)
        prow.addWidget(self.pip_corner, 2)
        prow.addWidget(self.pip_size, 1)
        lay.addLayout(prow)
        self.pip_hint = QLabel("")
        self.pip_hint.setProperty("class", "muted")
        self.pip_hint.setWordWrap(True)
        lay.addWidget(self.pip_hint)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000)
        self.sync()
        self.refresh_devices()

    @staticmethod
    def _label(text: str) -> QLabel:
        lab = QLabel(text)
        lab.setProperty("class", "muted")
        return lab

    # -- devices (worker thread) --------------------------------------------
    def refresh_devices(self) -> None:
        def work():
            from ..media.encoder import find_ffmpeg
            try:
                ffmpeg = find_ffmpeg(self.pctx.config.ffmpeg_path())
            except ToolNotFound:
                ffmpeg = None
            self._bridge.devices.emit(dv.list_devices(ffmpeg))
        threading.Thread(target=work, name="opendj-devices", daemon=True).start()

    def _on_devices(self, devices: list) -> None:
        self._devices = devices
        self.sync()

    # -- state -> widgets ---------------------------------------------------
    def sync(self) -> None:
        """Show the saved settings (they may change from the menu or the dashboard)."""
        self._syncing = True
        try:
            s, p = self.pctx.config.stream, self.pctx.config.pip
            self.source.clear()
            self.source.addItem(f"Desktop (monitor {s.display})", ("desktop", ""))
            for d in self._devices:
                self.source.addItem(f"Device: {d.name}", ("device", d.name))
            if s.source == "device" and dv.find_device(self._devices, s.device) is None and s.device:
                self.source.addItem(f"Device: {s.device} (not connected)", ("device", s.device))
            _combo_select(self.source, (s.source, s.device if s.source == "device" else ""))
            self.bitrate.setValue(int(round(min(MBIT_MAX, max(MBIT_MIN, s.mbit)))))
            self.bitrate_val.setText(f"{s.mbit:g} Mbit")
            self.keyframe.setValue(int(s.keyframe_s))

            self.pip_source.clear()
            self.pip_source.addItem("Test card", "test")
            for d in self._devices:
                self.pip_source.addItem(d.name, d.name)
            if p.url:
                self.pip_source.addItem(f"Address: {p.url}", "url")
            if self.pip_source.findData(p.source) < 0 and p.source not in ("realview",):
                self.pip_source.addItem(f"{p.source} (not connected)", p.source)
            _combo_select(self.pip_source, p.source)
            _combo_select(self.pip_corner, p.corner)
            _combo_select(self.pip_size, p.size)
        finally:
            self._syncing = False
        self._update_pip_state()

    def _streaming(self) -> bool:
        try:
            return self.registry.get("sim_display").is_running()
        except Exception:  # noqa: BLE001
            return False

    def _update_pip_state(self) -> None:
        try:
            pip = self.registry.get("pip")
        except OpendjError:
            return
        installed = self.pctx.is_recorded_installed("pip")
        running = pip.is_running()
        self.pip_btn.setEnabled(installed)
        self.pip_btn.setText("Hide" if running else "Show")
        if not installed:
            self.pip_hint.setText("Install Picture-in-picture on the Plugins page to use it. "
                                  "It adds no program to the goggles.")
        elif self.pctx.config.stream.source != "desktop":
            self.pip_hint.setText("The PiP is drawn into the desktop picture, so it does not show "
                                  "while a capture device is the source.")
        else:
            self.pip_hint.setText("Shown in a corner of the goggles' view while Sim Display streams "
                                  "the desktop. It turns off when the stream stops.")

    # -- widgets -> settings ------------------------------------------------
    def _set_note(self, text: str) -> None:
        self.note.setText(text)
        self.note.setVisible(bool(text))

    def _source_changed(self) -> None:
        if self._syncing:
            return
        data = self.source.currentData()
        if not data:
            return
        source, device = data
        changes = {"source": source}
        if source == "device":
            changes["device"] = device
        self.pctx.update_stream(**changes)
        self._set_note("Saved · applies from the next start" if self._streaming() else "Saved")
        self._update_pip_state()

    def _bitrate_moved(self, value: int) -> None:
        self.bitrate_val.setText(f"{value} Mbit")
        if not self._syncing and not self.bitrate.isSliderDown():
            self._bitrate_apply()                     # keyboard / click on the track

    def _bitrate_apply(self) -> None:
        if self._syncing:
            return
        note = self.pctx.apply_stream(mbit=float(self.bitrate.value()))
        self._set_note(note or "Saved · applies when the stream starts")

    def _keyframe_changed(self, value: int) -> None:
        if self._syncing:
            return
        note = self.pctx.apply_stream(keyframe_s=int(value))
        self._set_note(note or "Saved · applies when the stream starts")

    def _pip_changed(self) -> None:
        if self._syncing:
            return
        changes = dict(source=self.pip_source.currentData(), corner=self.pip_corner.currentData(),
                       size=self.pip_size.currentData())
        changes = {k: v for k, v in changes.items() if v is not None}
        pip = self.registry.get("pip")

        def work():
            msg = pip.update(self.pctx, **changes)
            if msg:
                self._bridge.note.emit(msg)
        threading.Thread(target=work, name="opendj-pip-update", daemon=True).start()

    def _pip_toggle(self) -> None:
        pip = self.registry.get("pip")
        op = "stop" if pip.is_running() else "start"

        def work():
            try:
                getattr(self.registry, op)("pip")
            except Exception as exc:  # noqa: BLE001 - shown in the card and the log
                self._bridge.note.emit(str(exc))
        threading.Thread(target=work, name="opendj-pip", daemon=True).start()

    # -- live counters ------------------------------------------------------
    def _tick(self) -> None:
        streaming = self._streaming()
        self.pill.setText("streaming" if streaming else "idle")
        self.pill.setProperty("class", "pill pill-ok" if streaming else "pill pill-muted")
        self.pill.style().unpolish(self.pill)
        self.pill.style().polish(self.pill)
        self._update_pip_state()
        if not streaming:
            self.stats.setText("")
            self.stats.setVisible(False)
            self._last_bytes = None
            return
        try:
            t = self.registry.telemetry()
        except Exception:  # noqa: BLE001
            return
        now = time.monotonic()
        sent = ""
        if self._last_bytes is not None:
            then, b0 = self._last_bytes
            if now > then:
                sent = f" · {(t.get('bytes_sent', 0) - b0) * 8 / (now - then) / 1e6:.1f} Mbit sent"
        self._last_bytes = (now, t.get("bytes_sent", 0))
        rtt = t.get("rtt_ms")
        parts = [f"{t.get('send_fps', 0):.0f} fps{sent}",
                 f"encoder {t.get('mbit', 0):g} Mbit"]
        if rtt is not None:
            parts.append(f"link {rtt:.0f} ms")
        if t.get("handovers"):
            parts.append(f"{t['handovers']} live change{'s' if t['handovers'] != 1 else ''}")
        if t.get("pip_fps"):
            parts.append(f"PiP {t['pip_fps']:.0f} fps")
        self.stats.setText(" · ".join(parts))
        self.stats.setVisible(True)

    def update_status(self, statuses: dict) -> None:
        self._update_pip_state()
