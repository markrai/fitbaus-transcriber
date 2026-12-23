import io
import struct
import unittest
import wave

from transcriber.narrator_synthesis import SAMPLE_RATE, SynthesisError, sha
from transcriber.workbench.narrator_screen_chunks import (
    boundaries, cuts_for, estimates, measure, ranges_for, WINDOW_FRAMES, LEGACY_POLICY, PUNCTUATION_POLICY, POLICY,
)


def fixture(text="The sun rose. The sun rose.", pauses=((91, 109),)):
    pcm = bytearray()
    for block in range(400):
        quiet = any(a <= block < b for a, b in pauses)
        pcm.extend(struct.pack("<h", 0 if quiet else 1000) * WINDOW_FRAMES)
    stream = io.BytesIO()
    with wave.open(stream, "wb") as output:
        output.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        output.writeframes(pcm)
    raw = stream.getvalue()
    row = {"segment_index": 0, "piece_index": 0, "source_text": text,
           "source_text_sha256": sha(text.encode()), "audio_sha256": sha(raw),
           "untrimmed_start_frame": 0, "untrimmed_end_frame": 8 * SAMPLE_RATE,
           "start_frame": 0, "end_frame": 8 * SAMPLE_RATE}
    return row, raw


class ScreenChunkTests(unittest.TestCase):
    def test_measured_pause_preserves_text_and_piece_bounds(self):
        row, raw = fixture(pauses=((191, 209),))
        evidence = measure(row, raw)
        self.assertEqual(len(evidence["cuts"]), 1)
        result = ranges_for(row, evidence)
        self.assertEqual(len(result), 2)
        self.assertEqual("".join(r["source_text"] for r in result), row["source_text"])
        self.assertEqual(result[0]["start_frame"], 0)
        self.assertEqual(result[-1]["end_frame"], row["end_frame"])
        self.assertEqual(result[0]["end_frame"], 4 * SAMPLE_RATE)
        self.assertEqual(result[0]["end_frame"], result[1]["start_frame"])
        self.assertEqual(measure(row, raw), evidence)

    def test_missing_pause_keeps_original_piece(self):
        row, raw = fixture(pauses=())
        evidence = measure(row, raw)
        self.assertEqual(evidence["cuts"], [])
        self.assertEqual(len(ranges_for(row, evidence)), 1)

    def test_ambiguous_pauses_do_not_invent_timing(self):
        row, _ = fixture()
        point = estimates(row, boundaries(row["source_text"]))[0]
        center = point // WINDOW_FRAMES
        pauses = [[(center - 15) * WINDOW_FRAMES, (center - 9) * WINDOW_FRAMES],
                  [(center + 9) * WINDOW_FRAMES, (center + 15) * WINDOW_FRAMES]]
        self.assertEqual(cuts_for(row, pauses), [])

    def test_long_unpunctuated_sentence_stays_intact_even_with_nearby_pause(self):
        text = "The " + "quiet forest " * 14 + "waited."
        self.assertEqual(boundaries(text), [])
        offsets = boundaries(text, policy=LEGACY_POLICY)
        self.assertEqual(len(offsets), 1)
        row, _ = fixture(text)
        center = estimates(row, offsets)[0] // WINDOW_FRAMES
        row, raw = fixture(text, pauses=((center - 5, center + 5),))
        old = measure(row, raw, policy=LEGACY_POLICY)
        self.assertEqual(len(old["cuts"]), 1)
        self.assertEqual(len(ranges_for(row, old, policy=LEGACY_POLICY)), 2)
        with self.assertRaises(SynthesisError):
            ranges_for(row, old)
        current = measure(row, raw)
        self.assertEqual(current["cuts"], [])
        ranges = ranges_for(row, current)
        self.assertEqual(len(ranges), 1)
        self.assertEqual(ranges[0]["source_text"], text)
        self.assertEqual(ranges[0]["end_frame"], row["end_frame"])

    def test_long_sentence_uses_punctuation_when_available(self):
        left = "The " + "quiet forest " * 8 + ", "
        text = left + "the trail " * 10 + "ended."
        offsets = boundaries(text)
        self.assertEqual(offsets, [len(left)])
        row, _ = fixture(text)
        center = estimates(row, offsets)[0] // WINDOW_FRAMES
        row, raw = fixture(text, pauses=((center - 5, center + 5),))
        current = measure(row, raw)
        self.assertEqual(current, measure(row, raw, policy=LEGACY_POLICY))
        ranges = ranges_for(row, current)
        self.assertEqual(len(ranges), 2)
        self.assertEqual("".join(r["source_text"] for r in ranges), text)

    def test_late_clause_is_used_only_by_new_policy(self):
        left = "The " + "quiet forest " * 12 + ", "
        text = left + "the trail continued for many miles."
        self.assertEqual(boundaries(text, policy=PUNCTUATION_POLICY), [])
        self.assertEqual(boundaries(text), [len(left)])
        row, _ = fixture(text)
        center = estimates(row, [len(left)])[0] // WINDOW_FRAMES
        row, raw = fixture(text, pauses=((center - 5, center + 5),))
        current = measure(row, raw)
        self.assertEqual(len(current["cuts"]), 1)
        self.assertEqual(measure(row, raw, policy=PUNCTUATION_POLICY)["cuts"], [])
        ranges = ranges_for(row, current)
        self.assertEqual(len(ranges), 2)
        self.assertEqual("".join(r["source_text"] for r in ranges), text)
        self.assertEqual(ranges[0]["end_frame"], ranges[1]["start_frame"])
        self.assertEqual(ranges[-1]["end_frame"], row["end_frame"])

    def test_late_clause_preserves_minimum_fragment_and_continues(self):
        first = "The " + "quiet forest " * 12 + "; "
        second = "the trail " * 16 + ", "
        tail = "the hikers followed the narrow path home."
        text = first + second + tail
        self.assertEqual(boundaries(text), [len(first), len(first + second)])
        self.assertEqual(boundaries(first + "we left."), [])

    def test_late_clause_without_matching_pause_stays_intact(self):
        text = "The " + "quiet forest " * 12 + ", " + "the trail continued for many miles."
        row, raw = fixture(text, pauses=())
        evidence = measure(row, raw)
        self.assertEqual(evidence["cuts"], [])
        self.assertEqual(ranges_for(row, evidence)[0]["source_text"], text)

    def test_unknown_policy_is_rejected(self):
        self.assertNotEqual(POLICY, LEGACY_POLICY)
        with self.assertRaises(SynthesisError):
            boundaries("Read this.", policy="unknown")

    def test_audio_and_resealed_cut_tampering_refused(self):
        row, raw = fixture(pauses=((191, 209),))
        evidence = measure(row, raw)
        with self.assertRaises(SynthesisError):
            measure({**row, "audio_sha256": "0" * 64}, raw)
        evidence["cuts"][0]["cut_frame"] += 1
        with self.assertRaises(SynthesisError):
            ranges_for(row, evidence)


if __name__ == "__main__":
    unittest.main()
