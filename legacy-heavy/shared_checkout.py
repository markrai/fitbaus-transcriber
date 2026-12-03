from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent


def canonical_root():
    package = ROOT / "transcriber"
    if not all((package / name).is_file() for name in ("__init__.py", "contract.py", "stem/notation_narration.py")):
        raise ValueError("Canonical transcriber package missing; use the consolidated checkout")
    return ROOT


def activate():
    root = canonical_root()
    loaded = sys.modules.get("transcriber")
    if loaded is not None:
        origin = getattr(loaded, "__file__", None)
        if not origin or Path(origin).resolve() != root / "transcriber" / "__init__.py":
            raise ImportError("A different transcriber package is already loaded")
    sys.path.insert(0, str(root))
    return root
