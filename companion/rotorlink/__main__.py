"""Run ``python -m rotorlink`` identically to ``rotorlink`` / ``opendj``."""
from __future__ import annotations

from opendj.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
