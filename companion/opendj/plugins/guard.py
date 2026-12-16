"""What a third-party plugin may ask of the goggles.

The Companion's own code reaches the goggles through gated, tested paths (the model
and firmware gates, ``rld`` for the ROTORLINK platform).
A third-party plugin gets the same :class:`~opendj.device.adb.Adb`, wrapped in
:class:`GuardedAdb`, which refuses, before anything is sent:

- anything under ``/system`` and ``/vendor``, and the ROTORLINK platform's own data
  and daemon (``/data/rotorlink``, ``rld``): goggles-side mods are ROTORLINK mods,
  installed with the ROTORLINK app, not around it;
- partitions and kernel memory (``/dev/block``, ``/dev/mem``, ``dd of=``...);
- SELinux, mounts, reboots, flashing, kernel modules, persistent properties;
- stopping or killing DJI's own processes;
- writing files anywhere but the plugin's own scratch folder on the goggles,
  :func:`scratch_dir` (``/data/local/tmp/opendj-plugins/<id>``).

Everything else (``getprop``, reading ``/proc``, ``getevent``, port forwards, a
helper binary in the scratch folder) passes. Of the connection's other methods,
only those in :attr:`GuardedAdb.PASS_THROUGH` are offered: nothing that could
restart adb under OPENDJ's own stream.

This is a guard against **mistakes**, and it states the rules in code. It is
not a sandbox: a Python plugin runs with your rights on the PC and could reach
adb without going through here. That is why OPENDJ runs no third-party code
until you trust it (docs/legacy/PLUGINS.md).
"""
from __future__ import annotations

import posixpath
import re
from typing import Callable, List, Optional, Tuple

from ..core.errors import OpendjError

SCRATCH_ROOT = "/data/local/tmp/opendj-plugins"

_RULES: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"(^|[\s'\"=:])/(system|vendor|odm|product)(/|\b)"), "the system and vendor partitions"),
    (re.compile(r"/dev/(block|mem|kmem|mtd|port)"), "partitions and kernel memory"),
    (re.compile(r"\bof=/"), "raw writes with dd"),
    (re.compile(r"natartos|/data/rotorlink|\brld\b|/sys/fs/selinux|\bselinux|\bsetenforce\b"),
     "SELinux and the ROTORLINK platform"),
    (re.compile(r"(^|[\s;&|(])(u?mount|reboot|fastboot|flash\w*|mkfs\S*|insmod|rmmod|modprobe|"
                r"svc|pm|dd)\b"), "mounts, reboots, flashing, kernel modules and package changes"),
    (re.compile(r"\bsetprop\s+persist\."), "persistent system properties"),
    (re.compile(r"\b(kill|killall|pkill|stop|start)\b[^|;&]*\bdji_"), "DJI's own processes"),
]


class PluginBlocked(OpendjError):
    """A third-party plugin asked for something it may not do. Nothing was sent."""


def scratch_dir(plugin_id: str) -> str:
    return f"{SCRATCH_ROOT}/{plugin_id}"


_WRITE_VERBS = re.compile(r"(^|[\s;&|(])(rm|rmdir|mv|cp|chmod|chown|ln|touch|mkdir|tee|truncate)\b")
_REDIRECT = re.compile(r"\d?>{1,2}\s*([^\s;&|)]+)")
_ABS_PATH = re.compile(r"(?<![\w.-])(/[^\s;&|)'\"]*)")


def _inside(path: str, root: str) -> bool:
    norm = posixpath.normpath(path)
    return norm == root or norm.startswith(root + "/")


def check_command(cmd: str, plugin_id: str = "") -> Optional[str]:
    """Why ``cmd`` is refused, or None if it may run."""
    for rx, what in _RULES:
        if rx.search(cmd):
            return what
    root = scratch_dir(plugin_id) if plugin_id else None
    for target in _REDIRECT.findall(cmd):
        if target.startswith("&") or target == "/dev/null":
            continue
        if root is None or not _inside(target, root):
            return f"files outside {root or 'the plugin scratch folder'}"
    if _WRITE_VERBS.search(cmd):
        for path in _ABS_PATH.findall(cmd):
            if path != "/dev/null" and (root is None or not _inside(path, root)):
                return f"files outside {root or 'the plugin scratch folder'}"
    return None


def check_push(plugin_id: str, remote: str) -> Optional[str]:
    root = scratch_dir(plugin_id)
    norm = posixpath.normpath(remote)
    if norm == root or norm.startswith(root + "/"):
        return None
    return f"files outside {root}"


class GuardedAdb:
    """An :class:`~opendj.device.adb.Adb` for one third-party plugin."""

    def __init__(self, adb, plugin_id: str, log: Callable[[str], None] = lambda _m: None):
        self._adb, self._id, self._log = adb, plugin_id, log

    def _refuse(self, what: str, detail: str):
        self._log(f"blocked: {detail} ({what})")
        raise PluginBlocked(f"Plugin '{self._id}' may not touch {what}.",
                            hint=f"Refused before sending: {detail[:120]}. "
                                 "Third-party plugins follow docs/legacy/PLUGINS.md#what-plugins-may-not-do.")

    def shell(self, cmd: str, *a, **k):
        why = check_command(cmd, self._id)
        if why:
            self._refuse(why, cmd)
        return self._adb.shell(cmd, *a, **k)

    def exec_out(self, cmd: str, *a, **k):
        why = check_command(cmd, self._id)
        if why:
            self._refuse(why, cmd)
        return self._adb.exec_out(cmd, *a, **k)

    def push(self, local, remote: str, *a, **k):
        why = check_push(self._id, remote)
        if why:
            self._refuse(why, f"push to {remote}")
        return self._adb.push(local, remote, *a, **k)

    #: Everything else a plugin may use, unchecked: none of it changes the
    #: goggles or OPENDJ's own connection (no kill_server, no find_goggles).
    PASS_THROUGH = frozenset({"forward", "remove_forward", "devices", "online", "serial",
                              "product_of"})

    def __getattr__(self, name):
        if name in self.PASS_THROUGH:
            return getattr(self._adb, name)
        raise AttributeError(f"third-party plugins cannot use adb '{name}' "
                             "(docs/legacy/PLUGINS.md#what-plugins-may-not-do)")
