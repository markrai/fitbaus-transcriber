import importlib
import unittest


class RelocatedPackageTests(unittest.TestCase):
    def test_enrichment_compatibility_imports_preserve_module_identity(self):
        for name in ("companions", "epub_inventory", "epub_alignment", "epub_assets",
                     "epub_timing", "epub_enrichment", "epub_delivery", "epub_vector"):
            with self.subTest(name=name):
                legacy = importlib.import_module(name)
                canonical = importlib.import_module("transcriber.enrichment." + name)
                self.assertIs(legacy, canonical)

    def test_heavy_gpu_class_and_profile_are_canonical(self):
        import heavy
        from transcriber.backends import cuda
        self.assertIs(heavy.GpuEngine, cuda.GpuEngine)
        self.assertEqual(heavy.REVISION, cuda.REVISION)
        self.assertEqual(heavy.PROFILE_PREFIX, cuda.PROFILE_PREFIX)

    def test_workbench_compatibility_imports_preserve_module_identity(self):
        for legacy, canonical in (("heavy", "coordinator"), ("app", "server"),
                                  ("abs_auth", "abs_auth"), ("visual_review", "visual_review")):
            with self.subTest(legacy=legacy):
                self.assertIs(importlib.import_module(legacy),
                              importlib.import_module("transcriber.workbench." + canonical))

    def test_workbench_static_assets_are_canonical(self):
        from pathlib import Path
        import app
        root = Path(__file__).resolve().parents[2] / "transcriber" / "workbench" / "web"
        for route, name in (("/", "index.html"), ("/app.js", "app.js"),
                            ("/style.css", "style.css"), ("/review", "review.html"),
                            ("/review.js", "review.js")):
            self.assertEqual(app.load_static_assets()[route][1], (root / name).read_bytes())
