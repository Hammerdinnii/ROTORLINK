"""GUI entry point: ``opendj gui`` (and ``opendj`` with no arguments) land here.

Keep this module importable only when PySide6 is present — the CLI wraps the
import in a try/except and falls back to help if the GUI extra isn't installed
(``pip install 'opendj[gui]'``). All the heavy lifting is in
:class:`~opendj.gui.main_window.MainWindow`; here we just wire up the app
context (the same one the CLI builds), apply the theme, and run the event loop.
"""
from __future__ import annotations

import os
import signal
import sys


def _windows_taskbar_identity() -> None:
    """Give the process its own taskbar identity, so Windows shows ROTORLINK's icon
    (not Python's) when it runs from source. Harmless in the packaged app."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ROTORLINK.Companion")
    except Exception:  # noqa: BLE001 - cosmetic only
        pass


def main() -> int:
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication

    from ..core.config import AppContext
    from ..core.events import EventBus
    from ..core.logging_setup import setup_logging
    from ..plugins import build_registry
    from ..plugins.context import PluginContext
    from .icons import app_icon
    from .main_window import MainWindow
    from .theme import QSS

    ctx_app = AppContext.build()
    bus = EventBus()
    # No console mirroring: the log lives in the window (and the rotating file).
    setup_logging(bus, log_dir=ctx_app.paths.logs, console=False, level="info")
    pctx = PluginContext(ctx_app.config, ctx_app.paths, bus)
    registry = build_registry(pctx)

    _windows_taskbar_identity()
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("ROTORLINK")
    app.setApplicationDisplayName("ROTORLINK Companion")
    app.setWindowIcon(app_icon())
    palette = app.palette()
    palette.setColor(QPalette.Link, QColor("#79b4ff"))   # links readable on the dark theme
    app.setPalette(palette)
    app.setStyleSheet(QSS)

    # Let Ctrl+C in a launching terminal kill the GUI cleanly.
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    win = MainWindow(ctx_app, bus, pctx, registry)
    win.resize(1200, 800)
    win.setMinimumSize(940, 620)
    win.show()

    # Packaging check (CI): build the window, run the event loop briefly, quit.
    smoke = os.environ.get("ROTORLINK_SMOKE_TEST") or os.environ.get("OPENDJ_SMOKE_TEST")
    if smoke:
        from PySide6.QtCore import QTimer
        QTimer.singleShot(int(float(smoke) * 1000) if smoke.replace(".", "", 1).isdigit() else 3000,
                          app.quit)
    return int(app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
