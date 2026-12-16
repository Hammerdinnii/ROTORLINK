"""Programs shipped inside the packaged app (adb, FFmpeg).

The Windows and macOS builds (``packaging/opendj.spec``) carry their own adb and
FFmpeg under ``tools/<name>/`` next to the app's other files, so nothing has to
be installed separately. When OPENDJ runs from source there is no such folder
and these helpers return None; the usual search (PATH, common spots) applies.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional


def tools_dir() -> Optional[Path]:
    """The packaged app's ``tools`` folder, or None when running from source."""
    if not getattr(sys, "frozen", False):
        return None
    base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    d = base / "tools"
    return d if d.is_dir() else None


def bundled_tool(name: str) -> Optional[str]:
    """Path of a program the packaged app ships (``tools/<name>/<name>[.exe]``), or None."""
    d = tools_dir()
    if d is None:
        return None
    exe = d / name / (name + (".exe" if sys.platform == "win32" else ""))
    return str(exe) if exe.is_file() else None
