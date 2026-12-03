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
