import importlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

from stem import dictionary
from stem.implementation_binding import SHARED_FILES, source_hashes
from transcriber.stem import latex_validation


class SharedStemEngineTests(unittest.TestCase):
    def test_orthographic_alias_notation_policy(self):
        from stem.explicit_notation import NOTATION_VERSION
        from stem.notation_latex import LATEX_VERSION
        from stem.notation_narration import NARRATION_NOTATION_VERSION

        self.assertEqual((NOTATION_VERSION, LATEX_VERSION, NARRATION_NOTATION_VERSION),
                         ("explicit-notation-v16", "explicit-ast-latex-v12", "explicit-narration-v18"))

    def test_compatibility_modules_are_canonical_modules(self):
        for name in ("tokenizer", "spoken_numbers", "expression", "parser", "explicit_notation", "notation_latex", "notation_narration", "notation_render"):
            with self.subTest(name=name):
                legacy = importlib.import_module("stem." + name)
                canonical = importlib.import_module("transcriber.stem." + name)
                self.assertIs(legacy, canonical)
                self.assertEqual(Path(canonical.__file__).resolve().parent,
                                 Path(__file__).resolve().parents[2] / "transcriber" / "stem")
        self.assertIs(dictionary.validate_latex, latex_validation.validate_latex)
        self.assertIs(dictionary.COMMANDS, latex_validation.COMMANDS)

    def test_epub_and_notation_share_validation_and_normalization(self):
        import epub_delivery
        import epub_vector
        from transcriber import png
        from transcriber.stem import notation_render, raster, svg_validation

        self.assertIs(epub_delivery.png_dimensions, png.png_dimensions)
        self.assertIs(epub_delivery.DeliveryError, png.DeliveryError)
        self.assertIs(epub_delivery.normalize_raster, raster.normalize_raster)
        self.assertIs(notation_render.normalize_raster, raster.normalize_raster)
        self.assertIs(epub_vector.svg, svg_validation.svg)
        self.assertIs(epub_vector.VectorRejected, svg_validation.VectorRejected)
        self.assertIs(notation_render.svg, svg_validation.svg)
        self.assertEqual(epub_vector.RENDERER, Path(__file__).resolve().parents[2] /
                         "transcriber" / "enrichment" / "delivery_renderer")
        self.assertTrue((epub_vector.RENDERER / "worker.mjs").is_file())
        self.assertFalse((epub_vector.RENDERER / "notation-worker.mjs").exists())
        self.assertTrue((notation_render.RENDERER / "notation-worker.mjs").is_file())

    def test_research_binding_includes_actual_shared_sources(self):
        import hashlib
        hashes = source_hashes(("dictionary.py", "parser.py"))
        root = Path(latex_validation.__file__).parent
        for name in SHARED_FILES:
            self.assertEqual(hashes["transcriber/stem/" + name],
                             hashlib.sha256((root / name).read_bytes()).hexdigest())
        self.assertIn("parser.py", hashes)

    def test_standalone_recognition_needs_no_manual_path_setup(self):
        code = "from stem.notation_narration import recognize_narration; import json; print(json.dumps([m.latex for m in recognize_narration('square root of 5')]))"
        result = subprocess.run([sys.executable, "-S", "-c", code],
                                cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, check=True, timeout=20)
        self.assertEqual(json.loads(result.stdout), [r"\sqrt{5}"])
