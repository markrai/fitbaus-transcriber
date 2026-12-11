import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from transcriber import narrator_segmentation as segmentation
from transcriber.narrator_qualification import sha
from transcriber.narrator_synthesis import PLAN_SCHEMA, seal


TEXT = "Finley Peter Dunne\n\n321\n\n" + "\n\n".join(
    f"An interesting tale number {i}\n\nA distinguished author\n\n{100 + i}" for i in range(10))


def wav():
    stream = io.BytesIO()
    with wave.open(stream, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(24000)
        writer.writeframes(b"\x01\x00" * 240)
    return stream.getvalue()


class NarratorSegmentationTests(unittest.TestCase):
    def test_exact_boundaries(self):
        layouts = segmentation.strategies(TEXT)
        self.assertEqual(len(layouts["s0"]), 1)
        self.assertEqual(len(layouts["s3"]), 11)
        for key, rows in layouts.items():
            self.assertEqual("".join(TEXT[r["start"]:r["end"]] for r in rows), TEXT)
            for r in rows:
                self.assertEqual(sha(TEXT[r["start"]:r["end"]].encode()), r["text_sha256"])
                if key in ("s1", "s2"):
                    self.assertLessEqual(r["end"] - r["start"], {"s1": 400, "s2": 200}[key])
        self.assertEqual(TEXT[layouts["s3"][0]["start"]:layouts["s3"][0]["end"]].strip(),
                         "Finley Peter Dunne\n\n321")

    def test_invalid_catalogue(self):
        for text in ("Plain prose.", "Title\n\nAuthor\n\n12\n\nDangling", "Title\n\nAuthor\n\n12\n\n34"):
            with self.assertRaises(ValueError):
                segmentation.strategies(text)

    def test_join_preserves_pcm_and_single_wav(self):
        raw = wav()
        self.assertEqual(segmentation.join_wavs([raw]), (raw, 240))
        joined, frames = segmentation.join_wavs([raw, raw])
        self.assertEqual(frames, 480)
        with wave.open(io.BytesIO(joined), "rb") as reader:
            self.assertEqual(reader.readframes(480), b"\x01\x00" * 480)

    def test_validation_detects_tampered_join(self):
        layouts = segmentation.strategies(TEXT)
        plan = seal({"schema": PLAN_SCHEMA, "segments": [
            {"index": 0, "text": TEXT, "text_sha256": sha(TEXT.encode())}]}, "plan_sha256")
        raw = wav()
        report = {"schema": segmentation.SCHEMA, "status": "listening_review_required",
                  "precision": "bf16", "index": 0, "plan_sha256": plan["plan_sha256"],
                  "source_sha256": sha(TEXT.encode()), "layouts": layouts,
                  "s0_expected_sha256": sha(raw), "results": []}
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            for key, spans in layouts.items():
                pieces = []
                for i in range(len(spans)):
                    (directory / f"{key}-{i:02d}.wav").write_bytes(raw)
                    pieces.append({"piece": i, "audio_sha256": sha(raw), "frames": 240})
                joined, frames = segmentation.join_wavs([raw] * len(spans))
                (directory / f"{key}.wav").write_bytes(joined)
                report["results"].append({"strategy": key, "pieces": pieces,
                                          "audio_sha256": sha(joined), "audio_seconds": frames / 24000})
            self.assertEqual(segmentation.verified_results(plan, report, directory)[0], TEXT)
            (directory / "s3.wav").write_bytes(raw)
            with self.assertRaises(ValueError):
                segmentation.verified_results(plan, report, directory)

    def test_supervisor_roles(self):
        for args, role in ((["render", "--job", "job", "--index", "4", "--precision", "b8d4",
                            "--baseline-experiment", "baseline"], "narrator"),
                           (["score", "--plan", "plan", "--experiment", "experiment"], "heavy")):
            with patch.object(segmentation.gpu_ownership, "supervise", return_value=0) as supervisor:
                self.assertEqual(segmentation.main([*args, "--output", "output"]), 0)
                self.assertEqual(supervisor.call_args.args[0], role)
                self.assertIn("--worker", supervisor.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
