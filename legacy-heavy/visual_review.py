from shared_checkout import activate

activate()

import sys
from transcriber.workbench import visual_review as _implementation

sys.modules[__name__] = _implementation
