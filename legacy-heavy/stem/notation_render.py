"""Compatibility alias for the canonical notation renderer."""

import sys

from transcriber.stem import notation_render as _implementation

sys.modules[__name__] = _implementation
