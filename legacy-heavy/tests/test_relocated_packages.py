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
        transcriber = (root / "transcriber-panel.html").read_text(encoding="utf-8")
        narrator = (root / "narrator.html").read_text(encoding="utf-8")

        library_start = transcriber.index('<section>\n<div class="section-header"><h2>Audiobook library</h2>')
        actions_start = transcriber.index('<div id="hosted-execution"', library_start)
        library_end = transcriber.rindex("</section>")
        project_start = narrator.index('<section id="library">')
        project_marker = '<div id="library-books"></div>'
        management_start = narrator.index(project_marker, project_start) + len(project_marker)
        project_end = narrator.rindex("</section>")
        fragments = {
            "transcriber_activity": transcriber[:library_start] + transcriber[library_end + len("</section>"):],
            "transcriber_actions": transcriber[actions_start:library_end],
            "narrator_editor": narrator[:project_start] + narrator[project_end + len("</section>"):],
            "narrator_actions": narrator[management_start:project_end] +
                '<button id="library-refresh" class="secondary" hidden>Refresh projects</button>',
        }
        for key, fragment in fragments.items():
            placeholder = "{{" + key + "}}"
            self.assertEqual(template.count(placeholder), 1)
            self.assertTrue(fragment.strip())
            template = template.replace(placeholder, fragment, 1)
        self.assertNotIn("{{", template)
        expected = template.encode("utf-8")
        for route in ("/", "/narrator"):
            with self.subTest(route=route):
                self.assertEqual(assets[route][1], expected)
