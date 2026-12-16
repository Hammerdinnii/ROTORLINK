"""Entry point of the packaged app (PyInstaller): the same CLI as ``python -m opendj``.

With no arguments it opens the Companion window; with arguments it runs that
command (``doctor``, ``check``, ``install sim_display``, ...).
"""
import sys

from opendj.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
