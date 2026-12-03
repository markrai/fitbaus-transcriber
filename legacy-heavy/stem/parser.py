"""Compatibility alias for the canonical recognition implementation."""

import sys

from transcriber.stem import parser as _implementation

sys.modules[__name__] = _implementation
