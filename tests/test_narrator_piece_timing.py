import io
import struct
import unittest
import wave

from transcriber.narrator_segmentation import join_wavs
from transcriber.narrator_synthesis import SynthesisError, sha
from transcriber.workbench.narrator_piece_timing import piece_ranges, refinement_summary
from transcriber.workbench.narrator_timing import candidate_windows


def wav(samples):
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setparams((1, 2, 24000, len(samples), "NONE", "not compressed"))
        audio.writeframes(struct.pack("<%dh" % len(samples), *samples))
    return output.getvalue()


class RetainedPieceTimingTests(unittest.TestCase):
    def setUp(self):
        self.segment = {"index": 4, "start_char": 80, "text": "First. Second."}
        self.first = wav([0] * 7200 + [1000, -1000] * 8400)
        self.second = wav([1000, -1000] * 8400 + [0] * 7200)
        self.parts = [(0, 7, self.first), (7, 14, self.second)]
        self.row = {"start_frame": 0, "end_frame": 48000,
                    "checkpoint_audio_sha256": sha(join_wavs([self.first, self.second])[0])}

    def test_exact_piece_edges_with_guard(self):
        ranges = piece_ranges(self.segment, self.row, self.parts)
        self.assertEqual([(r["start_frame"], r["end_frame"]) for r in ranges],
                         [(4800, 24000), (24000, 43200)])
        self.assertEqual("".join(r["source_text"] for r in ranges), self.segment["text"])
        self.assertEqual([(r["source_start_char"], r["source_end_char"]) for r in ranges],
                         [(80, 87), (87, 94)])
        self.assertEqual(refinement_summary(ranges)["trimmed_frames"], 9600)

    def test_short_zero_edges_not_trimmed(self):
        raw = wav([0] * 100 + [900, -900] * 11900 + [0] * 100)
        row = {"start_frame": 0, "end_frame": 24000, "checkpoint_audio_sha256": sha(raw)}
        ranges = piece_ranges(self.segment, row, [(0, 14, raw)])
        self.assertEqual((ranges[0]["start_frame"], ranges[0]["end_frame"]), (0, 24000))

    def test_piece_mismatch_rejected(self):
        with self.assertRaises(SynthesisError):
            piece_ranges(self.segment, self.row, [(0, 7, self.second), (7, 14, self.first)])
        with self.assertRaises(SynthesisError):
            piece_ranges(self.segment, self.row, [(0, 6, self.first), (7, 14, self.second)])
        with self.assertRaises(SynthesisError):
            piece_ranges(self.segment, {**self.row, "end_frame": 48001}, self.parts)

    def test_piece_identity_preserved_across_window_boundary(self):
        offset = 300 * 24000 - 12000
        row = {**self.row, "start_frame": offset, "end_frame": offset + 48000}
        ranges = piece_ranges(self.segment, row, self.parts)
        windows = candidate_windows({"segments": []}, {"duration_frames": row["end_frame"]},
                                    ranges=ranges)
        first, continuation = windows[0]["cues"][0], windows[1]["cues"][0]
        self.assertEqual(first["end_ms"], 300000)
        self.assertEqual(continuation["start_ms"], 300000)
        self.assertEqual(first["piece_index"], continuation["piece_index"])
        self.assertEqual(first["text"], continuation["text"])
        self.assertEqual(windows[1]["cues"][1]["piece_index"], 1)


if __name__ == "__main__":
    unittest.main()
