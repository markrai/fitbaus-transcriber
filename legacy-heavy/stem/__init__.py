"""STEM research and compatibility imports for the shared recognition engine."""

from pathlib import Path
import sys

_UPSTREAM = str(Path(__file__).resolve().parents[1] / ".upstream")
if _UPSTREAM not in sys.path:
    sys.path.insert(0, _UPSTREAM)
