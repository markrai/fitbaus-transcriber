import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import wave

from transcriber import narrator_cuda_verifier as cv, narrator_policy, narrator_verifier
from transcriber.narrator_cuda_generation import RECEIPT_SCHEMA, attempt_settings
from transcriber.narrator_qualification import sha
from transcriber.narrator_synthesis import SynthesisError, audio_info


def example():
    spoken = "The quick brown fox jumps over the lazy dog."
    buf = io.BytesIO()
    with wave.open(buf, "wb") as stream:
        stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        stream.writeframes(b"\x00\x10" * (24000 * 4))
    raw = buf.getvalue()
    receipt = {"schema": RECEIPT_SCHEMA, "research_only": True, "synthesis_qualified": False,
               "adapter_sha256": "a" * 64, "model_sha256": "b" * 64,
               "reference_profile_sha256": "c" * 64,
               "spoken_text_sha256": sha(spoken.encode("utf-8")),
               "settings": attempt_settings("prose", 0), "generated_tokens": 100,
               **audio_info(raw)}
    return receipt, raw, spoken


class CudaVerifierTests(unittest.TestCase):
    def test_input_must_match_receipt(self):
        receipt, raw, spoken = example()
        cv.checked_input(receipt, raw, spoken)
        for value, audio, text in (
            (receipt, raw, spoken + " Changed."),
            ({**receipt, "audio_sha256": "d" * 64}, raw, spoken),
            ({**receipt, "generated_tokens": 1500}, raw, spoken),
            ({**receipt, "synthesis_qualified": True}, raw, spoken),
            ({**receipt, "settings": {**receipt["settings"], "seed": 8}}, raw, spoken),
        ):
            with self.assertRaises(SynthesisError):
                cv.checked_input(value, audio, text)

    def test_shared_verdict_and_context(self):
        receipt, raw, spoken = example()
        verifier = Mock(identity={"engine": "test"})
        verifier.transcribe.side_effect = [spoken, spoken]
        with tempfile.TemporaryDirectory() as scratch:
            with patch.object(narrator_verifier, "verdict", wraps=narrator_verifier.verdict) as shared:
                result = cv.evaluate(receipt, raw, spoken, verifier, scratch)
            shared.assert_called_once()
            self.assertEqual(shared.call_args.args[0], narrator_policy.registered(cv.TARGET))
            self.assertEqual(result["verdict"]["disposition"], "accept")
            self.assertEqual(verifier.transcribe.call_count, 2)
            self.assertGreater((Path(scratch) / "corroborate.wav").stat().st_size, len(raw))
            self.assertFalse(result["synthesis_qualified"])
            self.assertEqual(result["context"], "isolated-passage-silence")

    def test_empty_transcript_rejected(self):
        receipt, raw, spoken = example()
        verifier = Mock(identity={"engine": "test"})
        verifier.transcribe.return_value = ""
        with tempfile.TemporaryDirectory() as scratch:
            result = cv.evaluate(receipt, raw, spoken, verifier, scratch)
        self.assertEqual(result["verdict"]["disposition"], "reject")
        self.assertIn("words-missing", result["verdict"]["reasons"])
        verifier.transcribe.assert_called_once()

    def test_cli_supervises_before_verifier_loading(self):
        args = ["--generation", "not-accessed", "--spoken-text", "not-accessed",
                "--verifier-model", "not-accessed", "--output", "not-accessed",
                "--verifier-sha256", "a" * 64, "--confirm-turbo-checkpoint"]
        with patch.dict(cv.os.environ, {}, clear=True), patch.object(cv.sys, "platform", "linux"), \
                patch.object(cv, "supervise", return_value=19) as supervisor, \
                patch.object(cv, "probe") as probe:
            self.assertEqual(cv.main(args), 19)
            self.assertEqual(supervisor.call_args.args[0], "narrator")
            probe.assert_not_called()


if __name__ == "__main__":
    unittest.main()
