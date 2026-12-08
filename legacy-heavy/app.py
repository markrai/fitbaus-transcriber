from shared_checkout import activate

activate()

import sys
from transcriber.workbench import server as _implementation

if __name__ == "__main__":
    raise SystemExit(_implementation.launch_cli(default_work_dir=_implementation.ROOT / "work"))

sys.modules[__name__] = _implementation
