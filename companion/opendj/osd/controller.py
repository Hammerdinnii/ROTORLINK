"""The menu controller: buttons -> navigation -> pixels, wired to the EventBus.

::

    goggles buttons ──getevent──► GestureDetector ──► press(key) / open()
                                                         │
    GUI / dashboard / CLI ──────────────────────────────►│
                                                         ▼
                        Navigator ── a change? ──► worker thread runs it
                            │                          │ (registry, config…)
                            ▼                          ▼
                      MenuRenderer ──► Layer ──► OverlayHub ──► sinks (GUI window…)

    EventBus  ◄── StatusEvent("menu", "open"/"closed") + LogEvents ("menu")
    EventBus  ──► StatusEvent("plugin:*" | "stream" | "profile" | "osd") ─► redraw

Every entry point is thread-safe: the buttons arrive on a reader thread, the
GUI on the UI thread, the dashboard on an HTTP thread. Only one change runs at
a time; keys pressed while one runs are ignored except Back. A change that
raises shows its message in the footer instead of crashing the menu.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Optional

from ..core.errors import OpendjError
from ..core.events import EventBus, StatusEvent
from .fonts import FontStore
from .input import OPEN, GestureDetector, InputEvent, KeyMap
from .menu import CLOSE, Call, Key, Menu, MenuView, Navigator
from .render import MenuRenderer
from .surface import OverlayHub
from .theme import style_from

FLASH_S = 2.5
REFRESH_SCOPES = ("plugin:", "stream", "profile", "osd")
CHECK = "✓"


class MenuController:
    def __init__(self, bus: EventBus, hub: OverlayHub, fonts: FontStore,
                 prefs: Callable[[], object], root: Callable[[], Menu],
                 keymap: Optional[KeyMap] = None, run_async: bool = True):
        self.bus, self.hub, self.fonts = bus, hub, fonts
        self._prefs = prefs
        self.nav = Navigator(root)
        self.gestures = GestureDetector(keymap or KeyMap())
        self._run_async = run_async
        self._lock = threading.RLock()
        self._renderer: Optional[MenuRenderer] = None
        self._renderer_key = None
        self._font_warning: Optional[str] = None
        self._busy = False
        self._flash = ""
        self._flash_until = 0.0
        self._timer: Optional[threading.Timer] = None
        self._unsub = bus.subscribe(self._on_event)

    # -- public -------------------------------------------------------------
    @property
    def is_open(self) -> bool:
        with self._lock:
            return self.nav.is_open

    def open(self) -> None:
        with self._lock:
            if self.nav.is_open:
                return
            self.nav.open()
            self._draw()
        self.bus.status("menu", "open", "OPENDJ menu opened")

    def close(self) -> None:
        with self._lock:
            if not self.nav.is_open:
                return
            self.nav.close()
        self._closed()

    def _closed(self) -> None:
        """The navigator is closed (by close() or by Back at the top): tidy up."""
        with self._lock:
            self._flash = ""
            self.hub.hide("menu")
        self.bus.status("menu", "closed", "OPENDJ menu closed")

    def toggle(self) -> None:
        if self.is_open:
            self.close()
        else:
            self.open()

    def press(self, key) -> None:
        """One joystick key (from the goggles, the GUI or the dashboard)."""
        key = Key(key)
        with self._lock:
            if not self.nav.is_open:
                return
            if self._busy and key != Key.BACK:
                return
            res = self.nav.handle(key)
            if res.closed:
                closed = True
            else:
                closed = False
                if res.call is not None:
                    self._start(res.call, res.label)
                elif res.changed:
                    self._draw()
        if closed:
            self._closed()

    def feed(self, ev: InputEvent) -> None:
        """A raw button event from :mod:`opendj.device.buttons`."""
        for cmd in self.gestures.feed(ev, self.is_open):
            if cmd == OPEN:
                self.open()
            else:
                self.press(cmd)

    def set_keymap(self, keymap: KeyMap) -> None:
        self.gestures = GestureDetector(keymap)

    def refresh(self) -> None:
        """Rebuild the open menu from current state (values may have changed)."""
        with self._lock:
            if self.nav.is_open and not self._busy:
                self.nav.reload()
                self._draw()

    def restyle(self) -> None:
        """Theme, size or font changed: rebuild the renderer and redraw."""
        with self._lock:
            self._renderer_key = None
            if self.nav.is_open:
                self._draw()

    def view(self) -> Optional[MenuView]:
        with self._lock:
            return self.nav.view(self._current_flash(), self._busy)

    def shutdown(self) -> None:
        self._unsub()
        if self._timer:
            self._timer.cancel()
        with self._lock:
            self.nav.close()
            self.hub.hide("menu")

    @property
    def font_warning(self) -> Optional[str]:
        return self._font_warning

    # -- drawing (call with the lock held) ----------------------------------
    def _renderer_for_prefs(self) -> MenuRenderer:
        p = self._prefs()
        key = (p.font, p.theme, p.accent, p.opacity, p.text_px, p.menu_side, p.menu_width)
        if self._renderer is None or key != self._renderer_key:
            font, warning = self.fonts.resolve(p.font)
            if warning and warning != self._font_warning:
                self.bus.log(warning, level="warning", source="menu")
            self._font_warning = warning
            theme, style = style_from(p)
            self._renderer = MenuRenderer(font, theme, style)
            self._renderer_key = key
        return self._renderer

    def _current_flash(self) -> str:
        if self._flash and time.monotonic() < self._flash_until:
            return self._flash
        self._flash = ""
        return ""

    def _draw(self) -> None:
        view = self.nav.view(self._current_flash(), self._busy)
        if view is None:
            self.hub.hide("menu")
            return
        try:
            layer = self._renderer_for_prefs().render(view, self.hub.viewport())
        except Exception as exc:  # noqa: BLE001 - never let a draw bug take the menu down silently
            self.bus.log(f"menu draw failed: {exc}", level="error", source="menu")
            return
        self.hub.show(layer)

    def _set_flash(self, text: str) -> None:
        self._flash = text
        self._flash_until = time.monotonic() + FLASH_S
        if self._timer:
            self._timer.cancel()
        self._timer = threading.Timer(FLASH_S + 0.05, self._expire_flash)
        self._timer.daemon = True
        self._timer.start()

    def _expire_flash(self) -> None:
        with self._lock:
            if self.nav.is_open and not self._current_flash():
                self._draw()

    # -- running a change ---------------------------------------------------
    def _start(self, call: Call, label: str) -> None:
        self._busy = True
        self._draw()
        if self._run_async:
            threading.Thread(target=self._run, args=(call, label), name="opendj-menu-action",
                             daemon=True).start()
        else:
            self._run(call, label)

    def _run(self, call: Call, label: str) -> None:
        try:
            msg = call()
            if msg == CLOSE:
                with self._lock:
                    self._busy = False
                self.close()
                return
            text = msg if isinstance(msg, str) and msg else f"{CHECK} {label}"
            self.bus.log(f"menu: {label} -> {text}", source="menu")
        except OpendjError as exc:
            text = exc.message
            self.bus.log(f"menu: {label} failed: {exc}", level="warning", source="menu")
        except Exception as exc:  # noqa: BLE001
            text = f"{label} failed: {exc}"
            self.bus.log(f"menu: {text}", level="error", source="menu")
        with self._lock:
            self._busy = False
            self._set_flash(text)
            if self.nav.is_open:
                self.nav.reload()
                self._draw()

    # -- bus ----------------------------------------------------------------
    def _on_event(self, ev) -> None:
        if not isinstance(ev, StatusEvent) or ev.scope == "menu":
            return
        if ev.scope == "osd" and ev.state == "style":
            self.restyle()
        elif ev.scope.startswith(REFRESH_SCOPES):
            self.refresh()
