from shared_checkout import activate

activate()

import sys
from transcriber.workbench import coordinator as _implementation

sys.modules[__name__] = _implementation
