import copy
import unittest

from transcriber.contract import AudioIdentity, Cue, MAX_WINDOW_MS, TranscriptWindow

from stem.independent_review import sample, score

W = MAX_WINDOW_MS
IDENTITY = AudioIdentity("home", "holdout", "b" * 64)
SCOPE = {"kind": "live", "source_id": "home", "item_id": "holdout", "revision": "b" * 64,
         "profile": "test:auto", "parent_id": None, "duration_ms": None}


def windows():
    return [TranscriptWindow(IDENTITY, i * W, (i + 1) * W,
                             (Cue(i * W + 1000, i * W + 2000, "x squared."),))
            for i in range(5)]


def labeled():
    source = windows()
    pack = sample(SCOPE, source, genre="stem", count=2, seed=42, development_item="development")
    for case in pack["cases"]:
        case["expected"] = [{"latex": "x^{2}", "spans": [{"cue_index": 0, "start": 0, "end": 9}]}]
    pack["labeling_attestation"] = "complete_unseen_predictions"
    return pack, source


class IndependentReviewTests(unittest.TestCase):
    def test_blind_deterministic_sample_and_exact_score(self):
        source = windows()
        kwargs = dict(genre="stem", count=2, seed=42, development_item="development")
        pack = sample(SCOPE, source, **kwargs)
        self.assertEqual(pack, sample(SCOPE, source, **kwargs))
        self.assertTrue(all(row["expected"] is None for row in pack["cases"]))
        self.assertIsNone(pack["labeling_attestation"])
        pack, source = labeled()
        report = score(pack, SCOPE, source, development_item="development")
        self.assertEqual(report["metrics"]["true_positive"], 2)
        self.assertEqual(report["metrics"]["precision"], 1)
        self.assertEqual(report["metrics"]["recall"], 1)
        self.assertFalse(report["semantic_accuracy_qualified"])
        self.assertFalse(report["label_provenance_verified"])

    def test_wrong_span_and_empty_negative_label(self):
        pack, source = labeled()
        pack["cases"][0]["expected"][0]["spans"][0]["end"] = 8
        pack["cases"][1]["expected"] = []
        report = score(pack, SCOPE, source, development_item="development")
        self.assertEqual(report["metrics"]["true_positive"], 0)
        self.assertEqual(report["metrics"]["false_positive"], 2)
        self.assertEqual(report["metrics"]["false_negative"], 1)
        self.assertEqual(report["metrics"]["negative_windows_with_fp"], 1)

    def test_reject_incomplete_tampered_or_overlapping_labels(self):
        pack, source = labeled()
        for mutate in (
            lambda p: p["cases"][0].update(expected=None),
            lambda p: p["cases"][0]["window"]["cues"][0].update(text="Changed."),
            lambda p: p.update(labeling_attestation=None),
            lambda p: p["cases"][0]["expected"].append(copy.deepcopy(p["cases"][0]["expected"][0])),
            lambda p: p["cases"][0]["expected"][0]["spans"][0].update(start=True),
        ):
            altered = copy.deepcopy(pack)
            mutate(altered)
            with self.assertRaises(ValueError):
                score(altered, SCOPE, source, development_item="development")

    def test_excludes_development_and_missing_neighbors(self):
        with self.assertRaises(ValueError):
            sample(SCOPE, windows(), genre="stem", count=1, seed=42, development_item="holdout")
        with self.assertRaises(ValueError):
            sample(SCOPE, windows()[:2], genre="non-stem", count=1, seed=42,
                   development_item="development")
