"""The on-goggles menu: items, menus, and joystick navigation (pure logic).

A menu is a list of items, built fresh from a function each time it is shown so
values (a plugin's state, the active profile) are always current. The
:class:`Navigator` turns joystick keys into cursor moves and **requests** to
change something; it never runs a change itself. The controller runs each
request on a worker thread (a request can be slow: stopping a stream) and
redraws when it is done. That keeps this module free of threads and I/O, and
fully unit-testable.

Keys follow the goggles' 5D joystick, Betaflight-OSD style:

========  ==========================================================
UP/DOWN   move between items (wraps; disabled items are skipped)
OK/RIGHT  open a submenu, run an action, flip a toggle, next choice, +step
LEFT      previous choice, -step, flip a toggle; on anything else: back
BACK      back one level; at the top: close the menu
========  ==========================================================

An action with ``confirm`` text needs OK twice: the first press shows the text,
any other key cancels.
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple, Union

Call = Callable[[], Optional[str]]          # runs a change; may return a short message

#: An action that returns this closes the menu (e.g. "Close menu").
CLOSE = "\x00close"


class Key(str, enum.Enum):
    UP = "up"
    DOWN = "down"
    LEFT = "left"
    RIGHT = "right"
    OK = "ok"
    BACK = "back"


def _val(v):
    return v() if callable(v) else v


# --------------------------------------------------------------------------- #
# Items
# --------------------------------------------------------------------------- #
@dataclass
class Item:
    label: str
    hint: str = ""
    enabled: Union[bool, Callable[[], bool]] = True

    kind = "item"

    def is_enabled(self) -> bool:
        try:
            return bool(_val(self.enabled))
        except Exception:  # noqa: BLE001 - a broken probe greys the item out
            return False

    def value_text(self) -> str:
        return ""

    def on_key(self, key: Key) -> Optional[Call]:
        """The change this key asks for, or None (the navigator handles the rest)."""
        return None


@dataclass
class Info(Item):
    """A read-only line, e.g. ``Firmware   01.00.1600``."""
    value: Union[str, Callable[[], str]] = ""
    kind = "info"

    def value_text(self) -> str:
        return str(_val(self.value))


@dataclass
class Action(Item):
    run: Optional[Call] = None
    confirm: str = ""            # non-empty: ask "press OK again" first
    value: Union[str, Callable[[], str]] = ""    # optional marker, e.g. "✓" on the active profile
    kind = "action"

    def value_text(self) -> str:
        return str(_val(self.value))

    def on_key(self, key: Key) -> Optional[Call]:
        return self.run if key in (Key.OK, Key.RIGHT) else None


@dataclass
class Toggle(Item):
    get: Callable[[], bool] = lambda: False
    set: Callable[[bool], Optional[str]] = lambda v: None
    on_text: str = "ON"
    off_text: str = "OFF"
    kind = "toggle"

    def value_text(self) -> str:
        return self.on_text if self.get() else self.off_text

    def on_key(self, key: Key) -> Optional[Call]:
        if key in (Key.OK, Key.RIGHT, Key.LEFT):
            return lambda: self.set(not self.get())
        return None


@dataclass
class Choice(Item):
    """Pick one of ``options`` (``[(value, label), ...]``); LEFT/RIGHT cycle."""
    options: Union[Sequence[Tuple[object, str]], Callable[[], Sequence[Tuple[object, str]]]] = ()
    get: Callable[[], object] = lambda: None
    set: Callable[[object], Optional[str]] = lambda v: None
    kind = "choice"

    def _opts(self) -> List[Tuple[object, str]]:
        return list(_val(self.options))

    def _index(self, opts) -> int:
        cur = self.get()
        for i, (v, _) in enumerate(opts):
            if v == cur:
                return i
        return -1

    def value_text(self) -> str:
        opts = self._opts()
        i = self._index(opts)
        return opts[i][1] if i >= 0 else str(self.get())

    def on_key(self, key: Key) -> Optional[Call]:
        opts = self._opts()
        if not opts:
            return None
        step = {Key.OK: 1, Key.RIGHT: 1, Key.LEFT: -1}.get(key)
        if step is None:
            return None
        i = self._index(opts)
        nxt = opts[(i + step) % len(opts)][0] if i >= 0 else opts[0][0]
        return lambda: self.set(nxt)


@dataclass
class Number(Item):
    get: Callable[[], float] = lambda: 0
    set: Callable[[float], Optional[str]] = lambda v: None
    lo: float = 0
    hi: float = 100
    step: float = 1
    fmt: str = "{:g}"
    kind = "number"

    def value_text(self) -> str:
        return self.fmt.format(self.get())

    def on_key(self, key: Key) -> Optional[Call]:
        delta = {Key.OK: self.step, Key.RIGHT: self.step, Key.LEFT: -self.step}.get(key)
        if delta is None:
            return None
        cur = self.get()
        nxt = min(self.hi, max(self.lo, round((cur + delta) / self.step) * self.step))
        if nxt == cur:
            return None
        if isinstance(self.step, int) and isinstance(self.lo, int):
            nxt = int(nxt)
        return lambda: self.set(nxt)


@dataclass
class Submenu(Item):
    build: Optional[Callable[[], "Menu"]] = None
    value: Union[str, Callable[[], str]] = ""    # optional summary shown before the arrow
    kind = "submenu"

    def value_text(self) -> str:
        v = str(_val(self.value))
        return f"{v} ›" if v else "›"


@dataclass
class Menu:
    title: str
    items: List[Item] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# What the renderer draws
# --------------------------------------------------------------------------- #
@dataclass
class Row:
    label: str
    value: str
    kind: str
    enabled: bool
    selected: bool


@dataclass
class MenuView:
    """A snapshot of the open menu: everything the renderer needs, nothing more."""
    path: List[str]
    rows: List[Row]
    cursor: int
    hint: str = ""             # the selected item's hint, or a message / confirm prompt
    message: str = ""
    busy: bool = False

    @property
    def title(self) -> str:
        return " › ".join(self.path)

    def as_dict(self) -> dict:
        return dict(path=self.path, cursor=self.cursor, hint=self.hint, message=self.message,
                    busy=self.busy, rows=[r.__dict__ for r in self.rows])


# --------------------------------------------------------------------------- #
# Navigation
# --------------------------------------------------------------------------- #
@dataclass
class _Frame:
    build: Callable[[], Menu]
    cursor: int = 0
    menu: Optional[Menu] = None


@dataclass
class Result:
    """What a key press did. ``call`` (if any) is the change to run."""
    changed: bool = False
    call: Optional[Call] = None
    label: str = ""
    closed: bool = False


class Navigator:
    def __init__(self, root: Callable[[], Menu]):
        self._root = root
        self._stack: List[_Frame] = []
        self._confirm: Optional[int] = None      # id() of the action awaiting a second OK
        self.message = ""

    # -- open / close -------------------------------------------------------
    @property
    def is_open(self) -> bool:
        return bool(self._stack)

    def open(self) -> None:
        if not self._stack:
            self._stack = [_Frame(self._root)]
            self._confirm = None
            self.message = ""
            self._load(self._stack[-1])
            self._settle(+1)

    def close(self) -> None:
        self._stack = []
        self._confirm = None
        self.message = ""

    def reload(self) -> None:
        """Rebuild the visible menu (its values changed); keep the cursor."""
        if self._stack:
            self._load(self._stack[-1])
            self._settle(+1)

    # -- internals ----------------------------------------------------------
    @staticmethod
    def _load(frame: _Frame) -> None:
        frame.menu = frame.build()

    @property
    def _frame(self) -> _Frame:
        return self._stack[-1]

    def _items(self) -> List[Item]:
        return self._frame.menu.items if self._frame.menu else []

    def _settle(self, direction: int) -> None:
        """Keep the cursor in range and off disabled items when possible."""
        items = self._items()
        f = self._frame
        if not items:
            f.cursor = 0
            return
        f.cursor = max(0, min(f.cursor, len(items) - 1))
        if items[f.cursor].is_enabled():
            return
        for k in range(1, len(items)):
            i = (f.cursor + direction * k) % len(items)
            if items[i].is_enabled():
                f.cursor = i
                return

    def _move(self, direction: int) -> None:
        items = self._items()
        if not items:
            return
        f = self._frame
        for k in range(1, len(items) + 1):
            i = (f.cursor + direction * k) % len(items)
            if items[i].is_enabled():
                f.cursor = i
                return

    def selected(self) -> Optional[Item]:
        items = self._items() if self._stack else []
        return items[self._frame.cursor] if items else None

    # -- keys ---------------------------------------------------------------
    def handle(self, key: Key) -> Result:
        if not self._stack:
            return Result()
        key = Key(key)
        pending, self._confirm = self._confirm, None
        self.message = ""
        if key == Key.UP:
            self._move(-1)
            return Result(changed=True)
        if key == Key.DOWN:
            self._move(+1)
            return Result(changed=True)
        if key == Key.BACK:
            return self._back()

        item = self.selected()
        if item is None or not item.is_enabled():
            return self._back() if key == Key.LEFT else Result(changed=pending is not None)
        if isinstance(item, Submenu) and key in (Key.OK, Key.RIGHT) and item.build:
            self._stack.append(_Frame(item.build))
            self._load(self._frame)
            self._settle(+1)
            return Result(changed=True)
        call = item.on_key(key)
        if call is None:
            if key == Key.LEFT and not isinstance(item, (Toggle, Choice, Number)):
                return self._back()
            return Result(changed=pending is not None)
        if isinstance(item, Action) and item.confirm and pending != id(item):
            self._confirm = id(item)
            self.message = item.confirm
            return Result(changed=True)
        return Result(changed=True, call=call, label=item.label)

    def _back(self) -> Result:
        self._stack.pop()
        if not self._stack:
            self._confirm = None
            return Result(changed=True, closed=True)
        self._load(self._frame)        # the parent's values may have changed
        self._settle(+1)
        return Result(changed=True)

    # -- snapshot -----------------------------------------------------------
    def view(self, message: str = "", busy: bool = False) -> Optional[MenuView]:
        if not self._stack:
            return None
        path = [f.menu.title if f.menu else "?" for f in self._stack]
        rows = []
        cur = self._frame.cursor
        for i, it in enumerate(self._items()):
            try:
                value = it.value_text()
            except Exception:  # noqa: BLE001 - one broken getter must not blank the menu
                value = "?"
            rows.append(Row(it.label, value, it.kind, it.is_enabled(), i == cur))
        sel = self.selected()
        msg = self.message or message
        hint = msg or (sel.hint if sel else "") or (DEFAULT_HINTS.get(sel.kind, "") if sel else "")
        return MenuView(path=path, rows=rows, cursor=cur, hint=hint, message=msg, busy=busy)


#: Footer text when the selected item has no hint of its own.
DEFAULT_HINTS = {
    "submenu": "OK: open   BACK: return",
    "action": "OK: select   BACK: return",
    "toggle": "OK: switch   BACK: return",
    "choice": "◀ ▶: change   BACK: return",
    "number": "◀ ▶: change   BACK: return",
    "info": "BACK: return",
}
