import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from transcriber import narrator_fidelity as fidelity
from transcriber.narrator_qualification import sha
from transcriber.narrator_synthesis import PLAN_SCHEMA, seal


def sample():
    text = "A clock struck twelve."
    plan = seal({"schema": PLAN_SCHEMA, "segment_count": 1,
                 "segments": [{"index": 0, "text": text, "text_sha256": sha(text.encode())}]}, "plan_sha256")
    baseline = {"index": 0, "mode": "bf16", "audio_sha256": "a" * 64,
                "retained_audio_sha256": "a" * 64, "identical_to_retained": True}
    report = {"schema": "fitbaus.mlx-b8d4-experiment/v1", "plan_sha256": plan["plan_sha256"],
              "job_id": "b" * 64, "status": "listening_review_required", "indices": [0],
              "bf16": [baseline], "b8d4": [dict(baseline, mode="b8d4", audio_sha256="c" * 64)]}
    return plan, report


class NarratorFidelityTests(unittest.TestCase):
    def test_normalization(self):
        self.assertEqual(fidelity.normalized_words("“IT’S 1,250!”"), ["it's", "1250"])

    def test_missing_ending(self):
        row = fidelity.score("A clock struck twelve beneath the red tower.", "A clock struck twelve.")
        self.assertEqual(row["deletion"], 4)
        self.assertFalse(row["ending_exact"])
        self.assertEqual(row["word_error_rate"], 0.5)

    def test_repetition_and_substitution(self):
        row = fidelity.score("One two three four", "one two two three five")
        self.assertEqual(row["insertion"], 1)
        self.assertEqual(row["substitution"], 1)
        self.assertEqual(row["word_error_rate"], 0.5)

    def test_identical_normalized_text(self):
        row = fidelity.score("The clock struck twelve.", "THE CLOCK struck twelve!")
        self.assertEqual(row["character_error_rate"], 0)
        self.assertTrue(row["ending_exact"])
        self.assertEqual(fidelity.aggregate([{"score": row}])["exact_endings"], 1)

    def test_plan_and_report_validation(self):
        plan, report = sample()
        self.assertEqual(fidelity.checked_inputs(plan, report), ("b8d4", [0]))
        report["b8d4"][0]["retained_audio_sha256"] = "d" * 64
        with self.assertRaises(ValueError):
            fidelity.checked_inputs(plan, report)
        plan, report = sample()
        plan["segments"][0]["text"] = "Different text"
        with self.assertRaises(ValueError):
            fidelity.checked_inputs(plan, report)

    def test_reject_partial_report(self):
        plan, report = sample()
        report["status"] = "running"
        with self.assertRaises(ValueError):
            fidelity.checked_inputs(plan, report)

    def test_verified_wav_rejects_modified_audio(self):
        stream = io.BytesIO()
        with wave.open(stream, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(24000)
            wav.writeframes(b"\x01\x00" * 240)
        raw = stream.getvalue()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            (path / "000000-bf16.wav").write_bytes(raw)
            row = {"index": 0, "mode": "bf16", "audio_sha256": sha(raw)}
            self.assertEqual(fidelity.verified_wav(path, row), raw)
            row["audio_sha256"] = "0" * 64
            with self.assertRaises(ValueError):
                fidelity.verified_wav(path, row)

    def test_installed_whisper_can_decode_pcm_wav(self):
        try:
            from faster_whisper.audio import decode_audio
        except ModuleNotFoundError as error:
            if error.name == "faster_whisper":
                self.skipTest("Optional faster-whisper runtime is not installed")
            raise
        stream = io.BytesIO()
        with wave.open(stream, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(24000)
            wav.writeframes(b"\x01\x00" * 24000)
        stream.seek(0)
        samples = decode_audio(stream)
        self.assertEqual(len(samples), 16000)
        self.assertEqual(str(samples.dtype), "float32")

    def test_supervisor(self):
        with patch.object(fidelity.gpu_ownership, "supervise", return_value=0) as supervisor:
            self.assertEqual(fidelity.main(["--plan", "plan.json", "--experiment", "experiment",
                                           "--output", "output"]), 0)
            role, command = supervisor.call_args.args
            self.assertEqual(role, "heavy")
            self.assertIn("--worker", command)
            self.assertIn("large-v3", command)


if __name__ == "__main__":
    unittest.main()
