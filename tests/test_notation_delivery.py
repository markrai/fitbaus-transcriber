import base64
import copy
import hashlib
import json
import unittest
from unittest.mock import patch

from transcriber.contract import AudioIdentity, Cue, TranscriptWindow
from transcriber.audiobookshelf import SourceError
from transcriber.jobs import QueueError
from transcriber.notation_delivery import SCHEMA, import_notation
from transcriber.visual_delivery import DeliveryError, canonical
from test_visual_delivery import png
import test_heavy_import


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class NotationDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_heavy_import.HeavyImportTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        f = self.fixture
        f.bundle["windows"][0] = TranscriptWindow(f.identity, 0, 300000, (
            Cue(0, 1000, "Consider E equals"),
            Cue(1100, 2000, "M C square."),
            Cue(2100, 3000, "Then pi."),
        )).to_json()
        self.job_id = f.publish()["job_id"]
        windows = [{"start_ms": w["coverage"]["start_ms"], "end_ms": w["coverage"]["end_ms"],
                    "sha256": sha(canonical(w)), "cue_count": len(w["cues"])}
                   for w in f.bundle["windows"]]
        payload = png(b"\xf5\xf5\xf5\xff")
        key = sha(payload)
        self.value = {
            "schema": SCHEMA, "edition_verified": False, "render_qualified": False, "playback_qualified": False,
            "identity": {"source_id": "home", "item_id": "book", "audio_revision": "a" * 64,
                         "profile": f.bundle["profile"], "duration_ms": 301000,
                         "transcript_sha256": sha(b"".join(canonical(w) + b"\n" for w in f.bundle["windows"]))},
            "policy": {"recognition": "explicit-notation-v1", "latex": "explicit-ast-latex-v1",
                       "narration": "explicit-narration-v1",
                       "renderer": {"policy": "explicit-notation-transparent-f5f5f5/v1",
                                    "lock_sha256": "b" * 64, "worker_sha256": "c" * 64}},
            "source_windows": windows,
            "annotations": [{"annotation_index": 0, "window_start_ms": 0,
                             "window_sha256": windows[0]["sha256"], "start_ms": 0, "end_ms": 2000,
                             "latex": "E=mc^{2}", "rule": "mass_energy_recitation", "png_sha256": key,
                             "spans": [
                                 {"cue_index": 0, "start": 9, "end": 17, "start_ms": 0, "end_ms": 1000,
                                  "source_text": "E equals"},
                                 {"cue_index": 1, "start": 0, "end": 10, "start_ms": 1100, "end_ms": 2000,
                                  "source_text": "M C square"},
                             ]}],
            "pngs": [{"png_sha256": key, "width": 1, "height": 1, "size": len(payload),
                      "payload_base64": base64.b64encode(payload).decode("ascii")}],
            "summary": {"window_count": 2, "cue_count": 3, "recognized_count": 1,
                        "candidate_count": 1, "unique_png_count": 1, "withheld_count": 0, "withheld_reasons": {}},
        }

    def stage(self):
        f = self.fixture
        raw = canonical(self.value)
        return import_notation(f.store, f.source, f.config, "token", raw, sha(raw))

    def stored(self):
        with self.fixture.store.transaction() as db:
            row = db.execute("SELECT payload FROM notation_candidates WHERE parent_id=?", (self.job_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def test_stage_reuse_and_reimport_invalidation(self):
        self.assertFalse(self.stage()["reused"])
        self.assertEqual(self.stored(), self.value)
        self.assertTrue(self.stage()["reused"])
        self.fixture.publish()
        self.assertIsNone(self.stored())

    def test_reject_stale_revision_and_quota(self):
        with patch("transcriber.notation_delivery.MAX_STORE_BYTES", 1), self.assertRaises(QueueError):
            self.stage()
        self.fixture.manifest.identity = AudioIdentity("home", "book", "d" * 64)
        with self.assertRaises(SourceError):
            self.stage()
        self.assertIsNone(self.stored())

    def test_forged_text_and_timing_cannot_replace_candidate(self):
        self.stage()
        original = copy.deepcopy(self.value)
        for change in ("text", "time", "digest", "partial", "overlap", "policy", "image", "flag"):
            self.value = copy.deepcopy(original)
            annotation = self.value["annotations"][0]
            span = annotation["spans"][0]
            if change == "text":
                span["source_text"] = "X equals"
            elif change == "time":
                span["end_ms"] = 999
            elif change == "digest":
                self.value["identity"]["transcript_sha256"] = "e" * 64
            elif change == "partial":
                span.update(end=16, source_text="E equal")
            elif change == "overlap":
                duplicate = copy.deepcopy(annotation)
                duplicate["annotation_index"] = 1
                self.value["annotations"].append(duplicate)
                self.value["summary"].update(recognized_count=2, candidate_count=2)
            elif change == "policy":
                self.value["policy"]["recognition"] = "unknown"
            elif change == "image":
                self.value["pngs"][0]["width"] = True
            else:
                self.value["playback_qualified"] = True
            with self.subTest(change=change), self.assertRaises(DeliveryError):
                self.stage()
            self.assertEqual(self.stored(), original)

    def test_v2_named_symbol_rule_and_legacy_policy_admission(self):
        self.stage()
        original = copy.deepcopy(self.value)
        row = self.value["annotations"][0]
        row.update(start_ms=2100, end_ms=3000, latex=r"\pi", rule="named_math_symbol",
                   spans=[{"cue_index": 2, "start": 5, "end": 7, "start_ms": 2100,
                           "end_ms": 3000, "source_text": "pi"}])
        with self.assertRaises(DeliveryError):
            self.stage()
        self.assertEqual(self.stored(), original)
        self.value["policy"]["recognition"] = "explicit-notation-v2"
        with self.assertRaises(DeliveryError):
            self.stage()
        self.value["policy"]["narration"] = "explicit-narration-v2"
        self.assertFalse(self.stage()["reused"])
        self.assertEqual(self.stored(), self.value)
        self.assertTrue(self.stage()["reused"])
        self.value["annotations"][0]["rule"] = "unknown"
        with self.assertRaises(DeliveryError):
            self.stage()

    def test_v11_through_v23_named_symbol_admission(self):
        row = self.value["annotations"][0]
        row.update(start_ms=2100, end_ms=3000, latex=r"\pi", rule="named_math_symbol",
                   spans=[{"cue_index": 2, "start": 5, "end": 7, "start_ms": 2100,
                           "end_ms": 3000, "source_text": "pi"}])
        for recognition, latex, narration in (
            ("explicit-notation-v10", "explicit-ast-latex-v8", "explicit-narration-v11"),
            ("explicit-notation-v11", "explicit-ast-latex-v9", "explicit-narration-v12"),
            ("explicit-notation-v12", "explicit-ast-latex-v10", "explicit-narration-v13"),
            ("explicit-notation-v12", "explicit-ast-latex-v10", "explicit-narration-v14"),
            ("explicit-notation-v13", "explicit-ast-latex-v11", "explicit-narration-v15"),
            ("explicit-notation-v14", "explicit-ast-latex-v11", "explicit-narration-v16"),
            ("explicit-notation-v15", "explicit-ast-latex-v12", "explicit-narration-v17"),
            ("explicit-notation-v16", "explicit-ast-latex-v12", "explicit-narration-v18"),
            ("explicit-notation-v16", "explicit-ast-latex-v12", "explicit-narration-v19"),
            ("explicit-notation-v17", "explicit-ast-latex-v12", "explicit-narration-v20"),
            ("explicit-notation-v18", "explicit-ast-latex-v12", "explicit-narration-v21"),
            ("explicit-notation-v19", "explicit-ast-latex-v12", "explicit-narration-v22"),
            ("explicit-notation-v20", "explicit-ast-latex-v12", "explicit-narration-v23"),
            ("explicit-notation-v21", "explicit-ast-latex-v12", "explicit-narration-v24"),
            ("explicit-notation-v22", "explicit-ast-latex-v12", "explicit-narration-v25"),
            ("explicit-notation-v23", "explicit-ast-latex-v12", "explicit-narration-v26"),
            ("explicit-notation-v24", "explicit-ast-latex-v13", "explicit-narration-v27"),
            ("explicit-notation-v24", "explicit-ast-latex-v13", "explicit-narration-v28"),
        ):
            self.value["policy"].update(recognition=recognition, latex=latex, narration=narration)
            self.assertFalse(self.stage()["reused"])
            self.assertTrue(self.stage()["reused"])
        self.value["policy"]["latex"] = "explicit-ast-latex-v8"
        with self.assertRaises(DeliveryError):
            self.stage()

    def test_v3_policy_requires_complete_tuple(self):
        self.stage()
        original = copy.deepcopy(self.value)
        self.value["policy"].update(recognition="explicit-notation-v3", narration="explicit-narration-v3")
        with self.assertRaises(DeliveryError):
            self.stage()
        self.assertEqual(self.stored(), original)
        self.value["policy"]["latex"] = "explicit-ast-latex-v2"
        self.assertFalse(self.stage()["reused"])
        self.assertTrue(self.stage()["reused"])
        self.value["policy"]["narration"] = "explicit-narration-v2"
        with self.assertRaises(DeliveryError):
            self.stage()

    def test_v4_numeric_policy_requires_complete_tuple(self):
        self.stage()
        original = copy.deepcopy(self.value)
        self.value["policy"].update(recognition="explicit-notation-v4", narration="explicit-narration-v4")
        with self.assertRaises(DeliveryError):
            self.stage()
        self.assertEqual(self.stored(), original)
        self.value["policy"]["latex"] = "explicit-ast-latex-v3"
        self.assertFalse(self.stage()["reused"])
        self.assertTrue(self.stage()["reused"])
        self.value["policy"]["narration"] = "explicit-narration-v3"
        with self.assertRaises(DeliveryError):
            self.stage()

    def test_v5_completeness_policy_requires_complete_tuple(self):
        self.stage()
        original = copy.deepcopy(self.value)
        self.value["policy"].update(recognition="explicit-notation-v5", narration="explicit-narration-v5")
        with self.assertRaises(DeliveryError):
            self.stage()
        self.assertEqual(self.stored(), original)
        self.value["policy"]["latex"] = "explicit-ast-latex-v4"
        self.assertFalse(self.stage()["reused"])
        self.assertTrue(self.stage()["reused"])
        self.value["policy"]["narration"] = "explicit-narration-v4"
        with self.assertRaises(DeliveryError):
            self.stage()

    def test_v6_scope_policy_requires_complete_tuple(self):
        self.stage()
        original = copy.deepcopy(self.value)
        self.value["policy"].update(recognition="explicit-notation-v6", narration="explicit-narration-v6")
        with self.assertRaises(DeliveryError):
            self.stage()
        self.assertEqual(self.stored(), original)
        self.value["policy"]["latex"] = "explicit-ast-latex-v5"
        self.assertFalse(self.stage()["reused"])
        self.assertTrue(self.stage()["reused"])
        self.value["policy"]["narration"] = "explicit-narration-v5"
        with self.assertRaises(DeliveryError):
            self.stage()

    def test_v7_function_policy_requires_complete_tuple(self):
        self.stage()
        original = copy.deepcopy(self.value)
        self.value["policy"].update(recognition="explicit-notation-v7", narration="explicit-narration-v7")
        with self.assertRaises(DeliveryError):
            self.stage()
        self.assertEqual(self.stored(), original)
        self.value["policy"]["latex"] = "explicit-ast-latex-v6"
        self.assertFalse(self.stage()["reused"])
        self.assertTrue(self.stage()["reused"])
        self.value["policy"]["narration"] = "explicit-narration-v6"
        with self.assertRaises(DeliveryError):
            self.stage()

    def test_v8_calculus_policy_requires_complete_tuple(self):
        self.stage()
        original = copy.deepcopy(self.value)
        self.value["policy"].update(recognition="explicit-notation-v8", narration="explicit-narration-v8")
        with self.assertRaises(DeliveryError):
            self.stage()
        self.assertEqual(self.stored(), original)
        self.value["policy"]["latex"] = "explicit-ast-latex-v7"
        self.assertFalse(self.stage()["reused"])
        self.assertTrue(self.stage()["reused"])
        self.value["policy"]["narration"] = "explicit-narration-v7"
        with self.assertRaises(DeliveryError):
            self.stage()

    def test_v9_precision_policy_requires_complete_tuple(self):
        self.stage()
        original = copy.deepcopy(self.value)
        self.value["policy"].update(recognition="explicit-notation-v8", narration="explicit-narration-v9")
        with self.assertRaises(DeliveryError):
            self.stage()
        self.assertEqual(self.stored(), original)
        self.value["policy"]["latex"] = "explicit-ast-latex-v7"
        self.assertFalse(self.stage()["reused"])
        self.assertTrue(self.stage()["reused"])
        self.value["policy"]["recognition"] = "explicit-notation-v7"
        with self.assertRaises(DeliveryError):
            self.stage()

    def test_v10_bounded_additions_policy_requires_complete_tuple(self):
        self.stage()
        original = copy.deepcopy(self.value)
        self.value["policy"].update(recognition="explicit-notation-v9", narration="explicit-narration-v10")
        with self.assertRaises(DeliveryError):
            self.stage()
        self.assertEqual(self.stored(), original)
        self.value["policy"]["latex"] = "explicit-ast-latex-v8"
        self.assertFalse(self.stage()["reused"])
        self.assertTrue(self.stage()["reused"])
        self.value["policy"]["recognition"] = "explicit-notation-v8"
        with self.assertRaises(DeliveryError):
            self.stage()

    def test_empty_candidate_and_missing_window(self):
        self.value["annotations"] = []
        self.value["pngs"] = []
        self.value["summary"].update(candidate_count=0, unique_png_count=0, withheld_count=1,
                                     withheld_reasons={"svg_rejected": 1})
        self.assertEqual(self.stage()["candidate_count"], 0)
        with self.fixture.store.transaction() as db:
            db.execute("DELETE FROM windows WHERE parent_id=? AND start_ms=300000", (self.job_id,))
        with self.assertRaises(DeliveryError):
            self.stage()


if __name__ == "__main__":
    unittest.main()
