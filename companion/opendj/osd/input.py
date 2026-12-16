"""Goggles buttons -> menu keys: ``getevent`` parsing, the key map, gestures.

The goggles' buttons are Linux input devices. While OPENDJ's hooks are loaded,
``hook_overlay.so`` turns the UI's ``EVIOCGRAB`` into a no-op (RE.md §8), so the
buttons are not held exclusively and a read-only ``getevent`` over adb sees
every press (:mod:`opendj.device.buttons`). This module is the pure part:
parse those lines, map key codes to menu keys, and spot the open gesture.

**What is verified and what is not** (the RE.md convention):

- ``KEY_BACK`` (158) on ``/dev/input/event0`` is the goggles' Back button:
  **derived** from ``hook_overlay.so``, which watches exactly that code there
  (and treats a press of 1.5 s or more as "exit the app").
- The 5D joystick's codes are **assumed** to be the standard Linux ones (arrows,
  Enter/OK/Select). They are not confirmed on Goggles 3. ``opendj buttons
  --learn`` records the real codes in ``buttons.json``; the map from that file
  always wins.

The default **open gesture is a double press of Back** (two presses within
0.45 s), because Back's code is known. Each press is short, so it can never be
taken for the hook's 1.5 s long-press exit.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Union

from ..core.config import write_json_atomic
from .menu import Key

EV_KEY = 1
KEY_BACK = 158
BACK_DEVICE = "/dev/input/event0"
OVERLAY_LONG_BACK_S = 1.5          # hook_overlay.so: Back held this long exits the app

#: code -> key. BACK is derived from hook_overlay.so; the rest are assumptions.
DEFAULT_CODES: Dict[int, Key] = {
    KEY_BACK: Key.BACK,
    103: Key.UP, 108: Key.DOWN, 105: Key.LEFT, 106: Key.RIGHT,    # KEY_UP/DOWN/LEFT/RIGHT
    28: Key.OK, 352: Key.OK, 353: Key.OK,                           # KEY_ENTER / KEY_OK / KEY_SELECT
}
VERIFIED_CODES = {KEY_BACK}

OPEN = "open"                       # the gesture result that opens the menu
DOUBLE_PRESS_S = 0.45
SHORT_PRESS_S = 0.8                 # a press longer than this is not part of a double press
REPEAT_KEYS = {Key.UP, Key.DOWN, Key.LEFT, Key.RIGHT}


@dataclass(frozen=True)
class InputEvent:
    device: str
    type: int
    code: int
    value: int                      # 1 = down, 0 = up, 2 = auto-repeat
    t: float = 0.0                  # seconds (monotonic, on the PC)


# --------------------------------------------------------------------------- #
# getevent parsing
# --------------------------------------------------------------------------- #
# "/dev/input/event0: 0001 009e 00000001"  (optionally "[   12.345678] " in front).
# getevent leaves the device name out when only one input device exists.
_RAW = re.compile(r"^(?:\[\s*[\d.]+\]\s*)?(?:(/dev/input/\S+):\s+)?([0-9a-fA-F]{4})\s+([0-9a-fA-F]{4})"
                  r"\s+([0-9a-fA-F]{8})\s*$")
# "/dev/input/event0: EV_KEY       KEY_BACK             DOWN"   (getevent -l)
_LABELLED = re.compile(r"^(?:\[\s*[\d.]+\]\s*)?(/dev/input/\S+):\s+EV_KEY\s+(\S+)\s+(DOWN|UP|REPEAT)\s*$")
_LABEL_CODES = {"KEY_BACK": 158, "KEY_UP": 103, "KEY_DOWN": 108, "KEY_LEFT": 105, "KEY_RIGHT": 106,
                "KEY_ENTER": 28, "KEY_OK": 352, "KEY_SELECT": 353}


def parse_getevent_line(line: str, t: Optional[float] = None) -> Optional[InputEvent]:
    """One ``getevent`` output line -> an :class:`InputEvent` for key events, else None."""
    t = time.monotonic() if t is None else t
    line = line.strip()
    m = _RAW.match(line)
    if m:
        etype, code, value = int(m.group(2), 16), int(m.group(3), 16), int(m.group(4), 16)
        if etype != EV_KEY:
            return None
        if value > 0x7FFFFFFF:
            value -= 1 << 32
        return InputEvent(m.group(1) or "", etype, code, value, t)
    m = _LABELLED.match(line)
    if m:
        label = m.group(2)
        if label in _LABEL_CODES:
            code = _LABEL_CODES[label]
        elif re.fullmatch(r"[0-9a-fA-F]{4}", label):
            code = int(label, 16)
        else:
            return None
        return InputEvent(m.group(1), EV_KEY, code, {"DOWN": 1, "UP": 0, "REPEAT": 2}[m.group(3)], t)
    return None


# --------------------------------------------------------------------------- #
# Key map
# --------------------------------------------------------------------------- #
class KeyMap:
    """Key code -> menu key. Learned codes (``buttons.json``) override the defaults."""

    def __init__(self, codes: Optional[Dict[int, Key]] = None, learned: bool = False):
        self.codes: Dict[int, Key] = dict(DEFAULT_CODES if codes is None else codes)
        self.learned = learned

    def key_for(self, code: int) -> Optional[Key]:
        return self.codes.get(code)

    def learn(self, key: Key, code: int) -> None:
        for c in [c for c, k in self.codes.items() if k == key and c != KEY_BACK]:
            del self.codes[c]                 # one code per learned direction
        self.codes[code] = Key(key)
        self.learned = True

    def describe(self) -> Dict[str, List[int]]:
        out: Dict[str, List[int]] = {k.value: [] for k in Key}
        for code, key in sorted(self.codes.items()):
            out[key.value].append(code)
        return out

    def as_json(self) -> dict:
        return {"codes": {str(c): k.value for c, k in sorted(self.codes.items())}, "learned": self.learned}

    @classmethod
    def from_json(cls, raw) -> "KeyMap":
        codes: Dict[int, Key] = {}
        if isinstance(raw, dict) and isinstance(raw.get("codes"), dict):
            for c, k in raw["codes"].items():
                try:
                    code = int(c)
                    if 0 < code < 0x300:
                        codes[code] = Key(k)
                except (ValueError, TypeError):
                    continue
        if not codes:
            return cls()
        codes.setdefault(KEY_BACK, Key.BACK)  # Back always works
        return cls(codes, learned=bool(raw.get("learned")))


class KeyMapStore:
    """``<data>/buttons.json``: the codes learned on this pilot's goggles."""

    def __init__(self, path: Union[str, Path]):
        self.path = Path(path)

    def load(self) -> KeyMap:
        try:
            return KeyMap.from_json(json.loads(self.path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return KeyMap()

    def save(self, keymap: KeyMap) -> None:
        write_json_atomic(self.path, keymap.as_json())

    def reset(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


# --------------------------------------------------------------------------- #
# Gestures
# --------------------------------------------------------------------------- #
class GestureDetector:
    """Raw key events -> menu commands.

    Menu closed: only the open gesture counts (a double press of Back); every
    other press is left alone. Menu open: each key-down is a key; joystick
    directions also act on auto-repeat, so holding DOWN scrolls."""

    def __init__(self, keymap: KeyMap, double_s: float = DOUBLE_PRESS_S):
        self.keymap = keymap
        self.double_s = double_s
        self._back_down: Optional[float] = None
        self._last_short_back: Optional[float] = None
        self._second = False                # this press follows a short one closely

    def feed(self, ev: InputEvent, menu_open: bool) -> List[Union[Key, str]]:
        if ev.type != EV_KEY:
            return []
        key = self.keymap.key_for(ev.code)
        if key is None:
            return []
        if key == Key.BACK:
            return self._back(ev, menu_open)
        if not menu_open:
            return []
        if ev.value == 1 or (ev.value == 2 and key in REPEAT_KEYS):
            return [key]
        return []

    def _back(self, ev: InputEvent, menu_open: bool) -> List[Union[Key, str]]:
        """Open = press, release, press again within ``double_s`` of that release,
        release; each press shorter than SHORT_PRESS_S."""
        if ev.value == 1:
            last = self._last_short_back
            self._second = last is not None and ev.t - last <= self.double_s
            self._back_down = ev.t
            return [Key.BACK] if menu_open else []
        if ev.value != 0 or self._back_down is None:
            return []
        held = ev.t - self._back_down
        self._back_down = None
        if menu_open or held > SHORT_PRESS_S:
            self._last_short_back = None
            return []
        if self._second:
            self._last_short_back = None
            self._second = False
            return [OPEN]
        self._last_short_back = ev.t
        return []
