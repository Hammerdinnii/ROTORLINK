"""Where rendered layers go: the overlay hub, and the frame <-> screen mapping.

The engine draws **layers** (an RGBA canvas at a position on the goggles' fixed
1920x1080 frame) and hands them to :class:`OverlayHub`. It never knows how they
reach the glass. Front ends attach *sinks* to the hub:

- the GUI attaches a presenting sink (:mod:`opendj.gui.overlay`): a frameless,
  click-through, always-on-top window on the captured monitor. Sim Display's
  capture picks it up, so it reaches the goggles inside the same video frames,
  which the goggles' existing overlay hook (``hook_overlay.so``) already puts on
  the panel. No extra encode work and no extra latency;
- the dashboard attaches an :class:`ImageSurface` (a non-presenting preview).

A future goggles-side compositor would be one more presenting sink
(docs/legacy/MENU_AND_FONTS.md, "Native path").

Layer positions are in *frame* coordinates. :func:`content_viewport` is the part
of the frame the PC screen fills once the encoder has cropped (zoom), scaled and
padded it (``media/encoder.py``: ``_fit_filter``). Layers are laid out inside it,
so they never land in the black bars. :func:`frame_rect_to_screen` maps a frame
rectangle back onto the screen for the presenting window.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from .canvas import Canvas

FRAME_W, FRAME_H = 1920, 1080        # the goggles' panel, as Sim Display encodes it


@dataclass(frozen=True)
class Viewport:
    x: int
    y: int
    w: int
    h: int


FULL_FRAME = Viewport(0, 0, FRAME_W, FRAME_H)


@dataclass
class Layer:
    id: str                 # "menu", "osd:stats", "pip", ...
    canvas: Canvas
    x: int                  # frame coordinates
    y: int
    live: bool = False      # video: redrawn many times a second, never raised over the menu

    @property
    def rect(self) -> Tuple[int, int, int, int]:
        return self.x, self.y, self.canvas.width, self.canvas.height


# --------------------------------------------------------------------------- #
# Geometry
# --------------------------------------------------------------------------- #
def _crop(screen_w: int, screen_h: int, zoom: float) -> Tuple[float, float]:
    z = zoom if zoom > 1.0 else 1.0
    return screen_w / z, screen_h / z


def content_viewport(screen_w: int, screen_h: int, zoom: float = 1.0) -> Viewport:
    """The frame area the screen fills: crop to 1/zoom, fit inside 1920x1080, centre."""
    if screen_w <= 0 or screen_h <= 0:
        return FULL_FRAME
    cw, ch = _crop(screen_w, screen_h, zoom)
    s = min(FRAME_W / cw, FRAME_H / ch)
    w, h = min(FRAME_W, round(cw * s)), min(FRAME_H, round(ch * s))
    return Viewport((FRAME_W - w) // 2, (FRAME_H - h) // 2, w, h)


def frame_rect_to_screen(rect, screen_w: int, screen_h: int,
                         zoom: float = 1.0) -> Tuple[float, float, float, float]:
    """A frame rectangle ``(x, y, w, h)`` -> where it is on the screen (px from the
    screen's top-left), so that after capture + fit it lands back on ``rect``."""
    x, y, w, h = rect
    vp = content_viewport(screen_w, screen_h, zoom)
    cw, ch = _crop(screen_w, screen_h, zoom)
    s = vp.w / cw                                   # frame px per screen px
    cx0, cy0 = (screen_w - cw) / 2, (screen_h - ch) / 2
    return cx0 + (x - vp.x) / s, cy0 + (y - vp.y) / s, w / s, h / s


# --------------------------------------------------------------------------- #
# Surfaces
# --------------------------------------------------------------------------- #
class Surface:
    """Anything that can show layers. Methods may be called from any thread."""

    presents = False        # True: this sink puts pixels in front of the pilot

    def show(self, layer: Layer) -> None:
        raise NotImplementedError

    def hide(self, layer_id: str) -> None:
        raise NotImplementedError

    def viewport(self) -> Optional[Viewport]:
        """The frame area this sink can show (None: no opinion)."""
        return None


class OverlayHub(Surface):
    """The one surface the engine draws to; fans layers out to attached sinks.

    It remembers the current layers, so a sink attached later (the GUI window
    opening after the menu) shows them at once."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._layers: Dict[str, Layer] = {}
        self._sinks: List[Surface] = []

    def attach(self, sink: Surface) -> Callable[[], None]:
        with self._lock:
            self._sinks.append(sink)
            current = list(self._layers.values())
        for layer in current:
            self._safe(sink.show, layer)

        def detach() -> None:
            with self._lock:
                if sink in self._sinks:
                    self._sinks.remove(sink)
        return detach

    @property
    def presenting(self) -> bool:
        with self._lock:
            return any(s.presents for s in self._sinks)

    def viewport(self) -> Viewport:
        with self._lock:
            sinks = [s for s in self._sinks if s.presents]
        for s in sinks:
            try:
                vp = s.viewport()
            except Exception:  # noqa: BLE001
                vp = None
            if vp is not None:
                return vp
        return FULL_FRAME

    def layers(self) -> List[Layer]:
        with self._lock:
            return list(self._layers.values())

    def show(self, layer: Layer) -> None:
        with self._lock:
            self._layers[layer.id] = layer
            sinks = list(self._sinks)
        for s in sinks:
            self._safe(s.show, layer)

    def hide(self, layer_id: str) -> None:
        with self._lock:
            had = self._layers.pop(layer_id, None) is not None
            sinks = list(self._sinks)
        if had:
            for s in sinks:
                self._safe(s.hide, layer_id)

    def hide_prefix(self, prefix: str) -> None:
        for layer in self.layers():
            if layer.id.startswith(prefix):
                self.hide(layer.id)

    @staticmethod
    def _safe(fn, arg) -> None:
        try:
            fn(arg)
        except Exception as exc:  # noqa: BLE001 - one broken sink must not stop the others
            import sys
            print(f"[opendj.osd] overlay sink error: {exc!r}", file=sys.stderr)


class ImageSurface(Surface):
    """Composes layers into a 1920x1080 frame: previews, docs, tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._layers: Dict[str, Layer] = {}

    def show(self, layer: Layer) -> None:
        with self._lock:
            self._layers[layer.id] = layer

    def hide(self, layer_id: str) -> None:
        with self._lock:
            self._layers.pop(layer_id, None)

    def frame(self, background: Optional[Canvas] = None) -> Canvas:
        out = background.copy() if background else _backdrop()
        with self._lock:
            layers = sorted(self._layers.values(), key=lambda layer: layer.id)
        for layer in layers:
            out.blit_over(layer.canvas, layer.x, layer.y)
        return out

    def png(self, background: Optional[Canvas] = None) -> bytes:
        return self.frame(background).to_png()


def _backdrop() -> Canvas:
    """A dark, gently striped stand-in for the sim picture behind the layers."""
    c = Canvas(FRAME_W, FRAME_H, (38, 52, 70, 255))
    for y in range(0, FRAME_H, 120):
        c.fill_rect(0, y, FRAME_W, 60, (44, 60, 80, 255))
    c.fill_rect(0, FRAME_H * 2 // 3, FRAME_W, FRAME_H // 3, (52, 70, 48, 255))
    return c
