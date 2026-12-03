from shared_checkout import activate

activate()

import sys
from transcriber.workbench import server as _implementation

if __name__ == "__main__":
    raise SystemExit(_implementation.main())

sys.modules[__name__] = _implementation
