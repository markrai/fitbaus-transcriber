from shared_checkout import activate

activate()

import sys
from transcriber.enrichment import epub_assets as _implementation

sys.modules[__name__] = _implementation
