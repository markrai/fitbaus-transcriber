import unittest

from transcriber import narrator_mlx_profile as profile


class FakeModel:
    def _encode_reference(self, value):
        return value

    def _prompt_embeddings(self, value):
        return self._encode_reference(value)

    def _decode_codes(self, value):
        return value


class FakeRenderer:
    def __init__(self):
        self.model = FakeModel()
        self.generation_s = 0.0

    def __call__(self, text, index):
        import time
        started = time.perf_counter()
        self.model._prompt_embeddings(text)
        self.model._decode_codes(text)
        self.generation_s += time.perf_counter() - started
        return b"test"


class MlxStageProfileTests(unittest.TestCase):
    def test_selects_length_stratified_measured_samples(self):
        plan = {"segments": [{"text": "x" * n} for n in (1, 100, 20, 30, 40, 50)]}
        self.assertEqual(profile.sample_indices(plan, {2, 3, 4, 5}), [3, 4, 5])
        self.assertEqual(profile.sample_indices(plan, {0}), [0])
        with self.assertRaises(ValueError):
            profile.sample_indices(plan, set())

    def test_nested_timing_and_hook_restoration(self):
        renderer = FakeRenderer()
        original = FakeModel._encode_reference
        evaluated = []
        raw, report = profile.profile_renderer(renderer, "test", 0, evaluated.append)
        self.assertEqual(raw, b"test")
        self.assertEqual(report["hook_calls"], {"_encode_reference": 1, "_prompt_embeddings": 1, "_decode_codes": 1})
        self.assertEqual(len(evaluated), 3)
        self.assertIs(FakeModel._encode_reference, original)
        self.assertGreaterEqual(report["reference_encode_s"], 0)
        self.assertGreaterEqual(report["prompt_other_s"], 0)


if __name__ == "__main__":
    unittest.main()
