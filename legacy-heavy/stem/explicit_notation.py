"""Compatibility alias for the canonical recognition implementation."""

import sys

from transcriber.stem import explicit_notation as _implementation

sys.modules[__name__] = _implementation
