import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import wave
from contextlib import redirect_stdout, redirect_stderr

from transcriber.narrator_reference import (
    NarratorError, NARRATOR_ID, MODEL_REVISION, INFERENCE_REVISION,
    main, reference_profile, verify_reference,
)


def wav_bytes(rate=24000, channels=1, width=2, frames=24000):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(width)
        output.setframerate(rate)
        output.writeframes(b"\x01" * frames * channels * width)
    return stream.getvalue()


class NarratorReferenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.audio = self.root / "private.wav"
        self.text = self.root / "private.txt"
        self.profile = self.root / "profile.json"
        self.audio.write_bytes(wav_bytes())
        self.text.write_text("An original synthetic narrator sample.", encoding="utf-8")

    def test_binding_is_content_addressed_and_never_claims_qualification(self):
        result = reference_profile(self.audio, self.text)
        self.assertEqual(result["narrator_id"], NARRATOR_ID)
        self.assertEqual(result["model_revision"], MODEL_REVISION)
        self.assertEqual(result["inference_revision"], INFERENCE_REVISION)
        self.assertEqual(result["reference_audio_sha256"], hashlib.sha256(self.audio.read_bytes()).hexdigest())
        self.assertEqual(result["reference_text_sha256"], hashlib.sha256(self.text.read_bytes()).hexdigest())
        self.assertFalse(result["continuity_qualified"])
        serialized = json.dumps(result)
        self.assertNotIn(str(self.root), serialized)
        self.assertNotIn("An original", serialized)

    def test_relocation_preserves_identity_and_mutation_rejects(self):
        result = reference_profile(self.audio, self.text)
        self.profile.write_text(json.dumps(result), encoding="utf-8")
        renamed = self.root / "other.wav"
        self.audio.rename(renamed)
        self.assertEqual(verify_reference(self.profile, renamed, self.text), result)
        self.text.write_text("Different transcript.", encoding="utf-8")
        with self.assertRaises(NarratorError):
            verify_reference(self.profile, renamed, self.text)
        self.text.write_text("An original synthetic narrator sample.", encoding="utf-8")
        renamed.write_bytes(wav_bytes(frames=25000))
        with self.assertRaises(NarratorError):
            verify_reference(self.profile, renamed, self.text)

    def test_profile_cannot_assert_continuity_or_change_model(self):
        result = reference_profile(self.audio, self.text)
        for key, value in (("continuity_qualified", True), ("model_revision", "other"),
                           ("narrator_id", "other")):
            self.profile.write_text(json.dumps({**result, key: value}), encoding="utf-8")
            with self.assertRaises(NarratorError):
                verify_reference(self.profile, self.audio, self.text)

    def test_reject_invalid_audio_and_text(self):
        for raw in (b"not WAV", wav_bytes(rate=16000), wav_bytes(channels=2),
                    wav_bytes(width=1), wav_bytes(frames=100), wav_bytes()[:-2]):
            with self.subTest(raw_length=len(raw)):
                self.audio.write_bytes(raw)
                with self.assertRaises(NarratorError):
                    reference_profile(self.audio, self.text)
        self.audio.write_bytes(wav_bytes())
        for text in (b"", b"   ", b"\xff", b"text\x00", b"a" * 32769):
            self.text.write_bytes(text)
            with self.assertRaises(NarratorError):
                reference_profile(self.audio, self.text)

    def test_cli_binding_is_read_only_and_verifiable(self):
        output = io.StringIO()
        args = ["--audio", str(self.audio), "--text", str(self.text)]
        with redirect_stdout(output):
            self.assertEqual(main(["bind-reference", *args]), 0)
        self.profile.write_text(output.getvalue(), encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["verify-reference", *args, "--profile", str(self.profile)]), 0)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(["verify-reference", *args, "--profile", str(self.root / "missing")]), 1)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["private.txt", "private.wav", "profile.json"])


if __name__ == "__main__":
    unittest.main()
