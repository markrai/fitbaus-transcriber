import copy
import unittest

from research.stem.confirmation_labels import materialize
from research.stem.failure_inventory import digest
from research.stem.independent_review import sample
from transcriber.contract import AudioIdentity, Cue, TranscriptWindow


class ConfirmationLabelTests(unittest.TestCase):
    def fixture(self):
        identity = AudioIdentity("test", "unseen", "a" * 64)
        scope = {"source_id": identity.source_id, "item_id": identity.item_id,
                 "revision": identity.audio_revision, "kind": "checkpoint",
                 "profile": "test-profile", "parent_id": None, "duration_ms": None}
        windows = tuple(TranscriptWindow(identity, i * 300000, (i + 1) * 300000,
                                         (Cue(i * 300000, i * 300000 + 1000,
                                              "x squared"),))
                        for i in range(8))
        frozen = sample(scope, windows, genre="stem", count=6, seed=42,
                        development_item="excluded")
        labels = [{"latex": "x^{2}", "spans": [{"cue_index": 0, "start": 0, "end": 9}]}]
        rows = [{"start_ms": c["window"]["coverage"]["start_ms"], "expected": labels}
                for c in frozen["cases"]]
        draft = {**frozen, "cases": [{**c, "expected": labels} for c in frozen["cases"]]}
        spec = {"genre": "stem", "sample_sha256": digest(frozen),
                "draft_sha256": digest(draft), "windows": rows}
        return frozen, spec, scope, windows, draft

    def test_reconstructs_unattested_labels(self):
        frozen, spec, scope, windows, draft = self.fixture()
        actual, preview = materialize(frozen, spec, scope, windows, "excluded")
        self.assertEqual(actual, draft)
        self.assertIsNone(actual["labeling_attestation"])
        self.assertTrue(all(c["expected"] is None for c in frozen["cases"]))
        self.assertEqual(len(preview), 6)

    def test_rejects_changed_sample_or_label_plan(self):
        frozen, spec, scope, windows, _ = self.fixture()
        changed = copy.deepcopy(frozen)
        changed["cases"][0]["window"]["cues"][0]["text"] = "y squared"
        with self.assertRaises(ValueError):
            materialize(changed, spec, scope, windows, "excluded")
        changed = copy.deepcopy(spec)
        changed["windows"][0]["expected"][0]["latex"] = "y^{2}"
        with self.assertRaises(ValueError):
            materialize(frozen, changed, scope, windows, "excluded")
        changed = copy.deepcopy(spec)
        changed["windows"][0]["expected"][0]["spans"][0]["end"] = 10
        with self.assertRaises(ValueError):
            materialize(frozen, changed, scope, windows, "excluded")
        changed = copy.deepcopy(spec)
        changed["windows"].pop()
        with self.assertRaises(ValueError):
            materialize(frozen, changed, scope, windows, "excluded")


if __name__ == "__main__":
    unittest.main()
