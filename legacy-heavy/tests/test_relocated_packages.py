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
        assets = app.load_static_assets()
        for route, name in (("/app.js", "app.js"), ("/style.css", "style.css"),
                            ("/review", "review.html"), ("/review.js", "review.js"),
                            ("/narrator.js", "narrator.js"), ("/workbench.js", "workbench.js"),
                            ("/narrator-index.mjs", "narrator-index.mjs")):
            with self.subTest(route=route):
                self.assertEqual(assets[route][1], (root / name).read_bytes())

        template = (root / "workbench.html").read_text(encoding="utf-8")
        template = template.replace("{{transcriber_panel}}",
                                    (root / "transcriber-panel.html").read_text(encoding="utf-8"))
        template = template.replace("{{narrator_panel}}",
                                    (root / "narrator.html").read_text(encoding="utf-8"))
        for route, active, inactive in (("/", "transcriber", "narrator"),
                                        ("/narrator", "narrator", "transcriber")):
            with self.subTest(route=route):
                expected = template.replace("{{" + active + '_current}}', ' aria-current="page"')
                expected = expected.replace("{{" + inactive + "_current}}", "")
                expected = expected.replace("{{" + active + "_hidden}}", "")
                expected = expected.replace("{{" + inactive + "_hidden}}", " hidden")
                self.assertEqual(assets[route][1], expected.encode("utf-8"))
