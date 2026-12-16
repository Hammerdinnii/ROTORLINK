"""Defaults shared by every external program OPENDJ runs (adb, ffmpeg).

The Companion is shipped as a windowed app on Windows. A windowed (no-console)
process that starts a console program makes Windows open a console window for
each child, so without this the device poll would flash a window every few
seconds. ``no_window()`` suppresses that; it is a no-op on other platforms.
"""
from __future__ import annotations

import subprocess
import sys

#: How every text-mode child is decoded. adb/ffmpeg output is UTF-8 (or plain
#: ASCII); decoding with the locale codec (cp1252 on Windows) raises on some
#: valid UTF-8 bytes, so decode explicitly and never fail on a stray byte.
TEXT = {"encoding": "utf-8", "errors": "replace"}


def no_window() -> dict:
    """``subprocess`` keyword arguments that keep a child's console hidden on Windows."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}
