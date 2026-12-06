import unittest

from research.stem.confirmation_score import combine, numeric_gate


def result(tp, fp, fn, cues):
    return {"metrics": {
        "true_positive": tp, "false_positive": fp, "false_negative": fn,
        "cues": cues, "windows": 6, "duration_ms": 1800000,
        "negative_windows": 0, "negative_windows_with_fp": 0,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
    }}


class ConfirmationScoreTests(unittest.TestCase):
    def test_combined_counts_and_thresholds(self):
        scores = [result(22, 0, 2, 276), result(0, 0, 0, 468)]
        self.assertTrue(numeric_gate(scores))
        self.assertEqual(combine(scores)["cues"], 744)
        self.assertEqual(combine(scores)["windows"], 12)
        self.assertEqual(combine(scores)["recall"], 22 / 24)

    def test_rejects_misses_or_false_positives(self):
        self.assertFalse(numeric_gate([result(21, 0, 3, 276), result(0, 0, 0, 468)]))
        self.assertFalse(numeric_gate([result(24, 1, 0, 276), result(0, 0, 0, 468)]))
        self.assertFalse(numeric_gate([result(24, 0, 0, 276), result(0, 1, 0, 468)]))

    def test_no_predictions_is_not_success(self):
        scores = [result(0, 0, 24, 276), result(0, 0, 0, 468)]
        self.assertIsNone(combine(scores)["precision"])
        self.assertFalse(numeric_gate(scores))


if __name__ == "__main__":
    unittest.main()
