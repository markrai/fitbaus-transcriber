from shared_checkout import activate

activate()

import sys
from transcriber.enrichment import epub_enrichment as _implementation

sys.modules[__name__] = _implementation
