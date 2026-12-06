import unittest

from research.stem.retained_v28 import delta, removal_signature


class RetainedV28Tests(unittest.TestCase):
    def row(self, latex, start=0, rule="literal_expression"):
        return {"window_start_ms": 300000, "latex": latex, "rule": rule,
                "spans": [{"cue_index": 2, "start": start, "end": start + 3,
                           "start_ms": 301000, "end_ms": 302000,
                           "source_text": latex}]}

    def test_delta_retains_multiplicity_and_exact_provenance(self):
        first = self.row("4-3")
        second = self.row("4-3", 10)
        result = delta([first, second, first], [second, first])
        self.assertEqual(result["unchanged"], 2)
        self.assertEqual(result["removed"], [first])
        self.assertEqual(result["added"], [])
        self.assertEqual(removal_signature(first), (300000, "4-3", 2, 0, 3))

    def test_different_spans_and_rules_are_not_parity(self):
        first = self.row("4-3")
        for changed in (self.row("4-3", 10), self.row("4-3", rule="different"),
                        self.row("4+3")):
            with self.subTest(changed=changed):
                result = delta([first], [changed])
                self.assertEqual(result["unchanged"], 0)
                self.assertEqual(result["added"], [changed])
                self.assertEqual(result["removed"], [first])


if __name__ == "__main__":
    unittest.main()
