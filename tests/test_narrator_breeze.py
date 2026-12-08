import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from types import SimpleNamespace
from unittest.mock import patch

from transcriber.narrator_breeze import (
    CFG_SCALE, MAX_NEW_TOKENS, MAX_SEQ_LEN, SEED, SETTINGS, adapter_identity,
    generation_budget, main, model_identity, verify_checkout,
)
from transcriber.narrator_reference import INFERENCE_REVISION
from transcriber.narrator_synthesis import SynthesisError


class BreezeAdapterTests(unittest.TestCase):
    def make_model(self, root):
        root.mkdir()
        (root / "config.json").write_bytes(b"{}")
        (root / "model.safetensors").write_bytes(b"synthetic model")
        (root / "audio_tokenizer").mkdir()
        (root / "audio_tokenizer" / "config.json").write_bytes(b"{}")
        return root

    def test_model_identity_relocation_and_changed_audio_tokenizer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            a = self.make_model(root / "a")
            b = self.make_model(root / "b")
            self.assertEqual(model_identity(a), model_identity(b))
            (b / "audio_tokenizer" / "config.json").write_bytes(b'{"changed":true}')
            self.assertNotEqual(model_identity(a), model_identity(b))

    def test_model_identity_cli_and_size_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            model = self.make_model(Path(directory) / "model")
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["model-identity", str(model)]), 0)
            value = json.loads(output.getvalue())
            self.assertEqual(value["model_sha256"], model_identity(model))
            self.assertFalse(value["revision_attested"])
            with patch("transcriber.narrator_breeze.MAX_MODEL_BYTES", 1):
                with self.assertRaises(SynthesisError):
                    model_identity(model)
            with patch("transcriber.narrator_breeze.MAX_MODEL_FILES", 1):
                with self.assertRaises(SynthesisError):
                    model_identity(model)

    def test_checkout_revision_and_cleanliness(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "infer.py").touch()
            (root / "breeze_infer").mkdir()
            (root / "breeze_infer" / "runtime.py").touch()
            with patch("transcriber.narrator_breeze.git_output",
                       side_effect=[INFERENCE_REVISION.encode() + b"\n", b""]):
                self.assertEqual(verify_checkout(root), root.resolve())
            for responses in ([b"wrong revision"], [INFERENCE_REVISION.encode(), b" M infer.py"]):
                with patch("transcriber.narrator_breeze.git_output", side_effect=responses):
                    with self.assertRaises(SynthesisError):
                        verify_checkout(root)

    def test_context_budget_uses_longest_prompt(self):
        def tensor(width):
            return SimpleNamespace(shape=(1, width))
        self.assertEqual(generation_budget({"input_ids": tensor(100)}), MAX_NEW_TOKENS)
        self.assertEqual(generation_budget({"input_ids": tensor(100),
                                            "cfg_negative_prompt_ids": tensor(1000)}),
                         MAX_SEQ_LEN - 1001)
        for inputs in ({}, {"input_ids": tensor(MAX_SEQ_LEN)},
                       {"input_ids": tensor(MAX_SEQ_LEN - 2)},
                       {"input_ids": SimpleNamespace(shape=(2, 10))}):
            with self.assertRaises(SynthesisError):
                generation_budget(inputs)

    def test_adapter_identity_binds_runtime_and_model(self):
        first = adapter_identity("a" * 64, {"runtime": "one"})
        self.assertNotEqual(first, adapter_identity("b" * 64, {"runtime": "one"}))
        self.assertNotEqual(first, adapter_identity("a" * 64, {"runtime": "two"}))
        self.assertEqual(first, adapter_identity("a" * 64, {"runtime": "one"}))
        self.assertEqual(SETTINGS["mode"], "voice_clone")
        self.assertEqual(CFG_SCALE, 1.0)
        self.assertEqual(SEED, 7)
        self.assertFalse(SETTINGS["fast_all"])


if __name__ == "__main__":
    unittest.main()
