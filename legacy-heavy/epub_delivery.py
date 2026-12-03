from pathlib import Path
from shared_checkout import activate

activate()

import sys
from transcriber.enrichment import epub_delivery as _implementation

if __name__ == "__main__":
    raise SystemExit(_implementation.main(default_work_dir=Path(__file__).resolve().parent / "work"))

sys.modules[__name__] = _implementation
