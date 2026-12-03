from pathlib import Path
import subprocess
import sys
import unittest


class ResearchIsolationTests(unittest.TestCase):
    def test_research_uses_moved_corpus_and_fixtures_without_optional_runtime(self):
        root = Path(__file__).resolve().parents[1]
        script = """
from pathlib import Path
import sys
from research.stem.corpus_model import ROOT
from research.stem.qualify_recognition import FIXTURES
from research.stem.sample_checkpoints import OUTPUT_ROOT
from research.stem import notation_narration
from transcriber.stem import notation_narration as canonical
assert ROOT == Path.cwd() / 'research' / 'stem' / 'corpus'
assert (ROOT / 'sources.json').is_file()
assert FIXTURES == ROOT.parent / 'fixtures'
assert len(list(FIXTURES.glob('stem_recitation_*.json'))) == 16
assert OUTPUT_ROOT == Path.cwd() / 'legacy-heavy' / 'work' / 'stem-qualification'
assert notation_narration is canonical
assert not any(name in sys.modules for name in
               ('numpy', 'ctranslate2', 'faster_whisper', 'huggingface_hub',
                'PIL', 'heavy', 'stem', 'shared_checkout'))
"""
        subprocess.run([sys.executable, "-S", "-c", script], cwd=root,
                       capture_output=True, text=True, check=True, timeout=30)

    def test_legacy_research_import_resolves_moved_source(self):
        root = Path(__file__).resolve().parents[1]
        script = """
from pathlib import Path
from stem import corpus_model
assert Path(corpus_model.__file__).resolve() == Path.cwd().parent / 'research' / 'stem' / 'corpus_model.py'
"""
        subprocess.run([sys.executable, "-S", "-c", script], cwd=root / "legacy-heavy",
                       capture_output=True, text=True, check=True, timeout=20)
