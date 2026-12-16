"""The overlay window: puts the menu and OSD layers on the captured monitor.

Sim Display streams one monitor to the goggles. This sink shows each layer
from :class:`~opendj.osd.surface.OverlayHub` as a small frameless,
click-through, always-on-top window placed on that monitor, so the capture
carries it into the goggles' picture. The window takes no focus and lets every
click through, so the sim below keeps the mouse and keyboard.

Geometry: a layer's rectangle is in goggles-frame pixels (1920x1080).
:func:`~opendj.osd.surface.frame_rect_to_screen` maps it back through the
encoder's fit (``media/encoder.py``) onto the monitor's *physical* pixels, which
is what the capture sees. Qt places windows in *logical* pixels, so the result
is divided by the monitor's device-pixel ratio.

Limits (docs/legacy/MENU_AND_FONTS.md):

- A game in exclusive fullscreen draws over every window, this one included.
  Run the sim borderless or windowed.
- Monitor numbering: ``stream.display`` 0 is the primary monitor. Other numbers
  follow Qt's screen order, which may differ from the capture's.
"""
from __future__ import annotations

import threading
from typing import Dict, Optional, Tuple

from PySide6.QtCore import QObject, QRect, Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtWidgets import QWidget

from ..osd.canvas import Canvas
from ..osd.surface import Layer, Surface, Viewport, content_viewport, frame_rect_to_screen

_FLAGS = (Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
          | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)


def canvas_to_qimage(c: Canvas) -> QImage:
    # QImage does not own the buffer: copy() detaches it from the bytes object.
    return QImage(bytes(c.buf), c.width, c.height, c.width * 4, QImage.Format_RGBA8888).copy()


class LayerWindow(QWidget):
    """One layer, drawn 1:1 from its RGBA pixels (straight alpha)."""

    def __init__(self) -> None:
        super().__init__(None, _FLAGS)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.setWindowTitle("OPENDJ overlay")
        self.image: Optional[QImage] = None

    def paintEvent(self, _event) -> None:
        if self.image is None:
            return
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode_Source)   # replace, don't blend twice
        p.setRenderHint(QPainter.SmoothPixmapTransform, self.image.width() != self.width())
        p.drawImage(self.rect(), self.image)
        p.end()


class QtOverlaySurface(QObject, Surface):
    """A presenting hub sink. ``show``/``hide`` may be called from any thread;
    the windows are touched on the UI thread only (queued signals)."""

    presents = True
    _shown = Signal(object)
    _hidden = Signal(str)

    def __init__(self, display: int = 0, zoom: float = 1.0, parent: Optional[QObject] = None):
        QObject.__init__(self, parent)
        self.zoom = zoom
        self._display = display
        self._windows: Dict[str, LayerWindow] = {}
        self._lock = threading.Lock()
        self._screen_px: Tuple[int, int] = (1920, 1080)   # physical size, read on the UI thread
        self._shown.connect(self._on_show, Qt.QueuedConnection)
        self._hidden.connect(self._on_hide, Qt.QueuedConnection)
        self._read_screen()

    # -- Surface (any thread) ----------------------------------------------
    def show(self, layer: Layer) -> None:
        self._shown.emit(layer)

    def hide(self, layer_id: str) -> None:
        self._hidden.emit(layer_id)

    def viewport(self) -> Optional[Viewport]:
        with self._lock:
            w, h = self._screen_px
        return content_viewport(w, h, self.zoom)

    # -- configuration (UI thread) -----------------------------------------
    def set_display(self, display: int) -> None:
        if display != self._display:
            self._display = display
            self._read_screen()

    def screen(self):
        screens = QGuiApplication.screens()
        if self._display <= 0 or self._display >= len(screens):
            return QGuiApplication.primaryScreen()
        return screens[self._display]

    def _read_screen(self) -> None:
        scr = self.screen()
        if scr is None:
            return
        g, dpr = scr.geometry(), scr.devicePixelRatio()
        with self._lock:
            self._screen_px = (round(g.width() * dpr), round(g.height() * dpr))

    def geometry_for(self, layer: Layer) -> QRect:
        """Where ``layer`` goes, in Qt's logical desktop coordinates."""
        scr = self.screen()
        g, dpr = scr.geometry(), scr.devicePixelRatio()
        sw, sh = round(g.width() * dpr), round(g.height() * dpr)
        x, y, w, h = frame_rect_to_screen(layer.rect, sw, sh, self.zoom)
        return QRect(g.x() + round(x / dpr), g.y() + round(y / dpr),
                     max(1, round(w / dpr)), max(1, round(h / dpr)))

    # -- slots (UI thread) -------------------------------------------------
    @Slot(object)
    def _on_show(self, layer: Layer) -> None:
        self._read_screen()
        win = self._windows.get(layer.id)
        if win is None:
            win = self._windows[layer.id] = LayerWindow()
        win.image = canvas_to_qimage(layer.canvas)
        geo = self.geometry_for(layer)
        if win.geometry() != geo:
            win.setGeometry(geo)
        if not win.isVisible():
            win.show()
            win.raise_()
        elif not layer.live:              # a video layer must not cover the menu 30x a second
            win.raise_()
        win.update()

    @Slot(str)
    def _on_hide(self, layer_id: str) -> None:
        win = self._windows.pop(layer_id, None)
        if win is not None:
            win.hide()
            win.deleteLater()

    def close_all(self) -> None:
        for lid in list(self._windows):
            self._on_hide(lid)
