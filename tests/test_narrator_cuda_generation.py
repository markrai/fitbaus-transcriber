import unittest
from unittest.mock import patch
from types import SimpleNamespace

from transcriber import narrator_policy
from transcriber.narrator_breeze import SETTINGS, generation_budget
from transcriber.narrator_cuda_generation import (
    CODEC, TARGET, TokenBudget, adapter_identity, attempt_settings, runtime_settings,
    sampling_settings,
)
from transcriber.narrator_synthesis import SynthesisError


class CudaGenerationTests(unittest.TestCase):
    def test_target_settings_and_legacy_remain_unchanged(self):
        before = narrator_policy.registered(TARGET)
        legacy = dict(SETTINGS)
        for kind in narrator_policy.CONTENT_CLASSES:
            for attempt in range(12):
                settings = attempt_settings(kind, attempt, 3)
                self.assertEqual(settings["seed"], 7 + attempt * 1000)
                self.assertEqual(settings["target_policy_sha256"], narrator_policy.policy_identity(before))
                self.assertEqual(settings["generation"], before["generation"][kind])
                self.assertEqual(settings["codec"], CODEC)
                self.assertEqual(runtime_settings(settings), {
                    "max_new_tokens": 1500, "max_seq_len": 2048, "fast_all": False,
                    "temperature": 0.9, "top_k": 50, "top_p": 1.0,
                    "do_sample": True, "repetition_penalty": 1.1,
                })
                self.assertEqual(sampling_settings(settings), {
                    "temperature": 0.9, "top_k": 50, "top_p": 1.0, "do_sample": True,
                    "depth_decoder_temperature": 0.9, "depth_decoder_top_k": 50,
                    "depth_decoder_top_p": 1.0, "depth_decoder_do_sample": True,
                    "max_new_tokens": 1500,
                })
        self.assertEqual(narrator_policy.registered(TARGET), before)
        self.assertEqual(SETTINGS, legacy)

    def test_invalid_attempts_and_classes(self):
        for kind, attempt, rounds in (("prose", -1, 0), ("prose", 3, 0),
                                      ("prose", 12, 3), ("prose", 0, 4),
                                      ("prose", True, 0), ("unknown", 0, 0)):
            with self.subTest(kind=kind, attempt=attempt, rounds=rounds):
                with self.assertRaises(SynthesisError):
                    attempt_settings(kind, attempt, rounds)

    def test_identity_is_separate_and_bound(self):
        settings = attempt_settings("prose", 0)
        original = adapter_identity("a" * 64, "b" * 64, {"device": "one"}, settings)
        self.assertEqual(original, adapter_identity("a" * 64, "b" * 64, {"device": "one"}, settings))
        for model, ref, runtime, attempt in (
            ("c" * 64, "b" * 64, {"device": "one"}, 0),
            ("a" * 64, "c" * 64, {"device": "one"}, 0),
            ("a" * 64, "b" * 64, {"device": "two"}, 0),
            ("a" * 64, "b" * 64, {"device": "one"}, 1),
        ):
            self.assertNotEqual(original, adapter_identity(model, ref, runtime, attempt_settings("prose", attempt)))
        with self.assertRaises(SynthesisError):
            adapter_identity("invalid", "b" * 64, {}, settings)

    def test_observer_rejects_limit_even_without_audio_chunks(self):
        inputs = {"input_ids": SimpleNamespace(shape=(1, 2044))}
        budget = TokenBudget(generation_budget(inputs))
        with self.assertRaises(SynthesisError):
            budget.finish()
        budget.observe(None)
        budget.observe(None)
        budget.finish()
        with self.assertRaises(SynthesisError):
            budget.observe(None)
        with self.assertRaises(SynthesisError):
            budget.finish()

    def test_probe_cli_uses_supervisor_before_model_access(self):
        from transcriber import narrator_cuda_generation as module
        args = []
        for name in ("breeze-checkout", "model", "profile", "reference-audio", "reference-text",
                     "spoken-text", "output"):
            args.extend(["--" + name, "not-accessed"])
        args.extend(["--model-sha256", "a" * 64, "--reference-profile-sha256", "b" * 64,
                     "--content-class", "prose", "--accept-research-license"])
        with patch.dict(module.os.environ, {}, clear=True), patch.object(module.sys, "platform", "linux"), \
                patch.object(module, "supervise", return_value=19) as supervisor, \
                patch.object(module, "probe") as probe:
            self.assertEqual(module.main(args), 19)
            supervisor.assert_called_once()
            self.assertEqual(supervisor.call_args.args[0], "narrator")
            probe.assert_not_called()


if __name__ == "__main__":
    unittest.main()
