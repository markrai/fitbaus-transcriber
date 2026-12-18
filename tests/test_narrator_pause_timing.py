import io
import struct
import unittest
import wave

try:
    import numpy as np
except ImportError:
    np = None

from transcriber.narrator_synthesis import SynthesisError, seal, sha
from transcriber.workbench.narrator_pause_timing import measure_boundaries
from transcriber.workbench.narrator_sentence_timing import SCHEMA, BOUNDARY_SCHEMA, development_exclusions, exclusion_history, select_pieces


RATE = 24000


def audio(pauses=()):
    samples = [1000] * (RATE * 6)
    for a, b in pauses:
        samples[a:b] = [0] * (b - a)
    out = io.BytesIO()
    with wave.open(out, "wb") as stream:
        stream.setparams((1, 2, RATE, len(samples), "NONE", "not compressed"))
        stream.writeframes(struct.pack("<%dh" % len(samples), *samples))
    return out.getvalue()


def word(text, start, end, probability=.95):
    return {"text": text, "start_s": start, "end_s": end, "probability": probability}


class PauseTimingTests(unittest.TestCase):
    def setUp(self):
        self.text = "Some people walked home. Then they made dinner."
        self.row = {"source_text": self.text, "source_start_char": 20,
                    "start_frame": RATE, "end_frame": RATE * 7,
                    "untrimmed_start_frame": RATE, "untrimmed_end_frame": RATE * 7}
        self.words = [
            word("Some", .2, .4, .25), word("people", .4, .8),
            word("walked", .8, 1.2), word("home.", 1.2, 1.7),
            word("Then", 2.3, 2.7), word("they", 2.7, 3.1),
            word("made", 3.1, 3.5), word("dinner.", 3.5, 4.2),
        ]

    def test_independent_boundary_ignores_doubtful_distant_word(self):
        cues, reason, evidence = measure_boundaries(self.row, self.words,
                                                   audio([(48000, 55200)]))
        self.assertIsNone(reason)
        self.assertEqual(len(cues), 2)
        self.assertEqual("".join(row["text"] for row in cues), self.text)
        self.assertEqual(cues[0]["end_frame"], RATE + 51600)
        self.assertEqual(cues[1]["start_frame"], cues[0]["end_frame"])
        self.assertEqual(evidence[0]["state"], "accepted")

    @unittest.skipIf(np is None, "NumPy is not installed in this test environment")
    def test_numpy_scalars_preserve_pause_policy_result(self):
        words = [{**row, **{key: np.float64(row[key]) for key in
                            ("start_s", "end_s", "probability")}} for row in self.words]
        raw = audio([(48000, 55200)])
        self.assertEqual(measure_boundaries(self.row, words, raw),
                         measure_boundaries(self.row, self.words, raw))
        for invalid in (np.float64(float("nan")), np.float64(float("inf")),
                        np.bool_(True), True, "0.95"):
            words[3]["probability"] = invalid
            cues, _, evidence = measure_boundaries(self.row, words, raw)
            self.assertIsNone(cues)
            self.assertEqual(evidence[0]["reason"], "uncertain_anchor_timing")

    def test_word_mismatch_outside_anchor_does_not_discard_cut(self):
        words = [word("Many", .2, .4), *self.words[1:]]
        cues, _, _ = measure_boundaries(self.row, words, audio([(48000, 55200)]))
        self.assertEqual(len(cues), 2)

    def test_uncertain_anchor_refuses_only_boundary(self):
        words = [*self.words[:3], word("home.", 1.2, 1.7, .59), *self.words[4:]]
        cues, _, evidence = measure_boundaries(self.row, words, audio([(48000, 55200)]))
        self.assertIsNone(cues)
        self.assertEqual(evidence[0]["reason"], "uncertain_anchor_timing")

    def test_no_pause_or_multiple_pauses_retains_piece(self):
        for pauses in ([], [(40800, 44640), (48000, 52800)]):
            with self.subTest(pauses=pauses):
                cues, _, evidence = measure_boundaries(self.row, self.words, audio(pauses))
                self.assertIsNone(cues)
                self.assertEqual(evidence[0]["reason"], "missing_or_ambiguous_pause")

    def test_repeated_anchor_is_ambiguous(self):
        row = {**self.row, "source_text": self.text + " " + self.text}
        cues, _, evidence = measure_boundaries(row, self.words, audio([(48000, 55200)]))
        self.assertIsNone(cues)
        self.assertTrue(any(b["reason"] == "nonunique_or_missing_anchor" for b in evidence))

    def test_one_good_boundary_survives_unmatched_later_boundary(self):
        row = {**self.row, "source_text": self.text + " Nobody spoke again."}
        cues, _, evidence = measure_boundaries(row, self.words, audio([(48000, 55200)]))
        self.assertEqual(len(cues), 2)
        self.assertEqual("".join(c["text"] for c in cues), row["source_text"])
        self.assertEqual([b["state"] for b in evidence], ["accepted", "withheld"])

    def test_development_exclusions_require_exact_sealed_identity(self):
        keys = {"job_id": "a" * 64, "book_id": "b" * 64,
                "m4b_sha256": "c" * 64, "timeline_sha256": "d" * 64}
        ranges = [{**self.row, "segment_index": i, "piece_index": 0,
                   "source_text_sha256": sha(self.text.encode()), "end_frame": RATE * 21}
                  for i in range(20)]
        result = {k: ranges[2][k] for k in ("segment_index", "piece_index", "source_text_sha256")}
        result.update(piece_start_frame=RATE, piece_end_frame=RATE * 7)
        report = seal({"schema": SCHEMA, **keys, "sampled_pieces": 1, "results": [result]},
                      "pilot_sha256")
        excluded = development_exclusions(report, keys, ranges)
        self.assertEqual(excluded, {(2, 0)})
        selected, eligible = select_pieces(ranges, 4, excluded=excluded)
        self.assertEqual(eligible, 19)
        self.assertNotIn(2, [row["segment_index"] for row in selected])
        with self.assertRaises(SynthesisError):
            development_exclusions({**report, "book_id": "e" * 64}, keys, ranges)

    def test_exclusion_history_covers_both_examined_samples(self):
        identity = {"job_id": "a" * 64, "book_id": "b" * 64,
                    "m4b_sha256": "c" * 64, "timeline_sha256": "d" * 64}
        ranges = [{**self.row, "segment_index": i, "piece_index": 0,
                   "source_text_sha256": sha(self.text.encode()), "end_frame": RATE * 21}
                  for i in range(24)]

        def report(schema, indices, **extra):
            rows = [{**{k: ranges[i][k] for k in
                        ("segment_index", "piece_index", "source_text_sha256")},
                     "piece_start_frame": RATE, "piece_end_frame": RATE * 7} for i in indices]
            return seal({"schema": schema, **identity, "model_sha256": "e" * 64,
                         "versions": {"faster-whisper": "1.2.1"}, "sampled_pieces": len(rows),
                         "results": rows, **extra}, "pilot_sha256")

        first = report(SCHEMA, [2, 4])
        second = report(BOUNDARY_SCHEMA, [6, 8], development_pilot_sha256=first["pilot_sha256"],
                        excluded_pieces=[[2, 0], [4, 0]])
        excluded, digests = exclusion_history([first, second], identity, ranges)
        self.assertEqual(excluded, {(2, 0), (4, 0), (6, 0), (8, 0)})
        self.assertEqual(digests, [first["pilot_sha256"], second["pilot_sha256"]])
        selected, eligible = select_pieces(ranges, 8, excluded=excluded)
        self.assertEqual(eligible, 20)
        self.assertFalse({(row["segment_index"], row["piece_index"]) for row in selected} & excluded)
        for invalid in ([second], [first, first], [first, second, second],
                        [first, report(BOUNDARY_SCHEMA, [2, 6],
                                       development_pilot_sha256=first["pilot_sha256"],
                                       excluded_pieces=[[2, 0], [4, 0]])],
                        [first, report(BOUNDARY_SCHEMA, [6],
                                       development_pilot_sha256=first["pilot_sha256"],
                                       excluded_pieces=[[2, 0]])]):
            with self.subTest(invalid=invalid):
                with self.assertRaises(SynthesisError):
                    exclusion_history(invalid, identity, ranges)


if __name__ == "__main__":
    unittest.main()
