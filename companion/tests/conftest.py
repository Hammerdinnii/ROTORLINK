"""Make ``opendj`` and the test helpers importable when running pytest."""
import sys
from pathlib import Path

_COMPANION = Path(__file__).resolve().parents[1]
_TESTS = Path(__file__).resolve().parent
for p in (str(_COMPANION), str(_TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)
