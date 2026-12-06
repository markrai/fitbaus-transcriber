import json
import unittest

from research.stem.enhanced_benchmark import comparison, resolve, LocalOllama
from transcriber.contract import AudioIdentity, Cue, TranscriptWindow


class EnhancedBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.window = TranscriptWindow(
            AudioIdentity("test", "item", "a" * 64), 0, 300000,
            (Cue(0, 1000, "A fraction: one half."),
             Cue(1000, 2000, "Then one third equals"),
             Cue(2000, 3000, "one over three."),
             Cue(3000, 4000, "Repeat one half and one half.")))

    def proposal(self, latex, *parts):
        return {"latex": latex, "spans": [
            {"cue_index": index, "quote": quote} for index, quote in parts]}

    def run_proposals(self, *rows):
        return resolve(json.dumps({"annotations": rows}), self.window)

    def test_unique_quote_offsets_and_contiguous_cues(self):
        keys, rejected = self.run_proposals(
            self.proposal(r"\frac{1}{2}", (0, "one half")),
            self.proposal(r"\frac{1}{3}=\frac{1}{3}", (1, "one third equals"),
                          (2, "one over three")))
        self.assertEqual(len(keys), 2)
        self.assertEqual(rejected, [])
        self.assertIn((r"\frac{1}{2}", ((0, 12, 20, 0, 1000, "one half"),)), keys)
        self.assertEqual(comparison(keys, keys)["recall"], 1)

    def test_rejects_invalid_and_overlapping_proposals(self):
        good = self.proposal(r"\frac{1}{2}", (0, "one half"))
        keys, rejected = self.run_proposals(
            good, good,
            self.proposal("9", (0, "nine")),
            self.proposal("1", (3, "one half")),
            self.proposal("1", (0, "One half")),
            self.proposal("1", (99, "one half")),
            self.proposal("1", (0, "A fraction"), (2, "one over three")),
            self.proposal(r"\write{bad}", (1, "one third")))
        self.assertEqual(len(keys), 1)
        self.assertEqual(len(rejected), 7)

    def test_case_sensitive_quotes_distinguish_capitalization(self):
        window = TranscriptWindow(
            self.window.identity, 0, 300000,
            (Cue(0, 1000, "One half and one half."),))
        keys, rejected = resolve(json.dumps({"annotations": [
            self.proposal(r"\frac{1}{2}", (0, "one half"))
        ]}), window)
        self.assertEqual(rejected, [])
        self.assertEqual(len(keys), 1)
        self.assertIn((r"\frac{1}{2}", ((0, 13, 21, 0, 1000, "one half"),)), keys)

    def test_abstention_and_bad_envelopes(self):
        keys, rejected = self.run_proposals()
        self.assertFalse(keys)
        self.assertEqual(rejected, [])
        for raw in ('{}', '{"annotations":[],"annotations":[]}', '{"annotations":null}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                resolve(raw, self.window)

    def test_local_only_address(self):
        self.assertEqual(LocalOllama(11434).base, "http://127.0.0.1:11434")
        with self.assertRaises(ValueError):
            LocalOllama(65536)


if __name__ == "__main__":
    unittest.main()
