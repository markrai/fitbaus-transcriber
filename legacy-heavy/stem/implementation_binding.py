import hashlib
from pathlib import Path

from transcriber import stem as shared_stem

SHARED_FILES = ("tokenizer.py", "spoken_numbers.py", "expression.py", "parser.py", "explicit_notation.py", "notation_latex.py", "notation_narration.py", "latex_validation.py")


def source_hashes(names):
    root = Path(__file__).resolve().parent
    shared = Path(shared_stem.__file__).resolve().parent
    hashes = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in names}
    hashes.update({"transcriber/stem/" + name: hashlib.sha256((shared / name).read_bytes()).hexdigest()
                   for name in SHARED_FILES})
    return hashes
