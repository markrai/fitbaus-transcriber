import copy
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from stem.notation_compare import compare, compare_recognition, checked_windows, main, qualify, save_review
from stem.notation_artifact import build_artifact, collect_recognition
from test_notation_artifact import IDENTITY, PROFILE, RENDERER, fixture_png, window


class NotationComparisonTests(unittest.TestCase):
    def setUp(self):
        self.window = window()
        with patch("stem.notation_artifact.renderer_identity", return_value=RENDERER), \
                patch("stem.notation_artifact.render_batch",
                      return_value={"E=mc^{2}": (fixture_png(), None)}):
            self.baseline = build_artifact(IDENTITY, PROFILE, 3000, [self.window])
        self.current = copy.deepcopy(self.baseline)
        self.current["policy"]["recognition"] = "new-policy"

    def test_policy_only_change_preserves_exact_annotation_parity(self):
        report = compare(self.baseline, self.current)
        self.assertEqual(report["verdict"], "EXACT_ANNOTATION_PARITY")
        self.assertEqual(report["unchanged"], 2)
        self.assertNotEqual(report["baseline_id"], report["current_id"])
        self.assertFalse(report["semantic_accuracy_qualified"])
        self.assertFalse(report["published"])

    def test_changed_formula_and_removed_or_added_spans_require_review(self):
        self.current["annotations"][0]["latex"] = "x=1"
        report = compare(self.baseline, self.current)
        self.assertEqual(report["verdict"], "REVIEW_REQUIRED")
        self.assertEqual(len(report["changed"]), 1)
        self.assertEqual(report["unchanged"], 1)
        self.assertNotIn("latex", report["changed"][0])
        self.current["annotations"].pop()
        self.current["summary"]["candidate_count"] -= 1
        self.current["summary"]["recognized_count"] -= 1
        self.assertEqual(len(compare(self.baseline, self.current)["removed"]), 1)
        self.assertEqual(len(compare(self.current, self.baseline)["added"]), 1)

    def test_changed_withholding_requires_review(self):
        self.current["summary"]["recognized_count"] += 1
        self.current["summary"]["withheld_count"] += 1
        self.current["summary"]["withheld_reasons"] = {"render_rejected": 1}
        self.assertEqual(compare(self.baseline, self.current)["verdict"], "REVIEW_REQUIRED")

    def test_identity_or_renderer_change_blocks_comparison(self):
        for section, key in (("identity", "transcript_sha256"), ("policy", "renderer")):
            with self.subTest(section=section):
                current = copy.deepcopy(self.baseline)
                current[section][key] = "different"
                with self.assertRaises(ValueError):
                    compare(self.baseline, current)

    def test_exact_source_span_and_timing_are_checked(self):
        self.assertEqual(list(checked_windows([self.window], self.baseline)), [self.window])
        for field, value in (("source_text", "not source"), ("start_ms", 99), ("cue_index", -1)):
            with self.subTest(field=field):
                baseline = copy.deepcopy(self.baseline)
                baseline["annotations"][0]["spans"][0][field] = value
                with self.assertRaises(ValueError):
                    list(checked_windows([self.window], baseline))

    def test_renderer_mismatch_stops_before_regeneration(self):
        with patch("stem.notation_compare.read_candidate", return_value=(b"", self.baseline)), \
                patch("stem.notation_compare.verify_retained"), \
                patch("stem.notation_compare.renderer_identity", return_value={}), \
                patch("stem.notation_compare.build_artifact") as build:
            with self.assertRaisesRegex(ValueError, "Renderer identity changed"):
                qualify("unused", "unused")
            build.assert_not_called()

    def test_candidate_save_is_explicit_and_never_publishes(self):
        from epub_enrichment import canonical
        import hashlib
        candidate_id = hashlib.sha256(canonical(self.current)).hexdigest()
        with patch("stem.notation_compare.read_candidate", return_value=(b"", self.baseline)), \
                patch("stem.notation_compare.verify_retained"), \
                patch("stem.notation_compare.renderer_identity", return_value=RENDERER), \
                patch("stem.notation_compare.retained_windows", return_value=[self.window]), \
                patch("stem.notation_compare.build_artifact", return_value=self.current), \
                patch("stem.notation_compare.store_artifact",
                      return_value={"artifact_id": candidate_id}) as store:
            self.assertFalse(qualify("unused", "unused")["current_saved"])
            store.assert_not_called()
            report = qualify("unused", "unused", save_current=True)
            self.assertTrue(report["current_saved"])
            self.assertFalse(report["published"])
            store.assert_called_once()

    def test_cli_reports_missing_baseline_and_keeps_stdout_clean(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("stem.notation_compare.read_candidate",
                   side_effect=ValueError("Notation candidate unavailable")), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(main([]), 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("blocked at Read baseline candidate: Notation candidate unavailable",
                      stderr.getvalue())

    def test_cli_reports_exact_renderer_mismatch_fields(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        renderer = dict(RENDERER, lock_sha256="c" * 64)
        with patch("stem.notation_compare.read_candidate", return_value=(b"", self.baseline)), \
                patch("stem.notation_compare.verify_retained"), \
                patch("stem.notation_compare.renderer_identity", return_value=renderer), \
                patch("stem.notation_compare.build_artifact") as build, \
                redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(main([]), 1)
            build.assert_not_called()
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("Renderer mismatch: lock_sha256", stderr.getvalue())
        self.assertNotIn("worker_sha256", stderr.getvalue())

    def test_cli_redacts_unexpected_error_content(self):
        stderr = io.StringIO()
        with patch("stem.notation_compare.read_candidate", return_value=(b"", self.baseline)), \
                patch("stem.notation_compare.verify_retained",
                      side_effect=ValueError("private narration or local file path")), \
                redirect_stderr(stderr):
            self.assertEqual(main([]), 1)
        self.assertIn("blocked at Verify retained checkpoints: Unexpected failure (ValueError)",
                      stderr.getvalue())
        self.assertNotIn("private narration", stderr.getvalue())

    def test_recognition_only_uses_same_pre_render_pass_without_renderer(self):
        with patch("stem.notation_compare.read_candidate", return_value=(b"", self.baseline)), \
                patch("stem.notation_compare.verify_retained"), \
                patch("stem.notation_compare.retained_windows", return_value=[self.window]), \
                patch("stem.notation_compare.renderer_identity") as renderer, \
                patch("stem.notation_artifact.renderer_identity") as artifact_renderer, \
                patch("stem.notation_artifact.render_batch") as render, \
                patch("stem.notation_compare.store_artifact") as store:
            report = qualify("unused", "unused", recognition_only=True)
            self.assertEqual(report["verdict"], "EXACT_RECOGNITION_PARITY")
            self.assertEqual(report["unchanged"], 2)
            self.assertFalse(report["renderer_exercised"])
            self.assertFalse(report["current_saved"])
            for mock in (renderer, artifact_renderer, render, store):
                mock.assert_not_called()

    def test_recognition_only_requires_complete_baseline(self):
        evidence = collect_recognition(IDENTITY, PROFILE, 3000, [self.window])
        self.baseline["summary"]["withheld_count"] = 1
        self.baseline["summary"]["recognized_count"] += 1
        self.baseline["summary"]["withheld_reasons"] = {"render_rejected": 1}
        with self.assertRaisesRegex(ValueError, "no withheld annotations"):
            compare_recognition(self.baseline, evidence)

    def test_recognition_only_detects_changes_and_checks_transcript(self):
        evidence = collect_recognition(IDENTITY, PROFILE, 3000, [self.window])
        evidence["recognized"][0]["latex"] = "x=1"
        self.assertEqual(len(compare_recognition(self.baseline, evidence)["changed"]), 1)
        evidence["identity"]["transcript_sha256"] = "different"
        with self.assertRaisesRegex(ValueError, "Transcript identity"):
            compare_recognition(self.baseline, evidence)

    def test_private_review_contains_only_delta_and_preserves_redacted_summary(self):
        evidence = collect_recognition(IDENTITY, PROFILE, 3000, [self.window])
        evidence["recognized"][0]["latex"] = "x=1"
        evidence["recognized"].pop()
        review = {}
        report = compare_recognition(self.baseline, evidence, review=review)
        self.assertEqual(report, compare_recognition(self.baseline, evidence))
        self.assertEqual(review["comparison"], report)
        self.assertEqual(len(review["changed"]), 1)
        self.assertEqual(len(review["removed"]), 1)
        self.assertEqual(review["added"], [])
        self.assertEqual(review["changed"][0]["current"]["latex"], "x=1")
        self.assertIn("source_text", review["removed"][0]["baseline"]["spans"][0])
        self.assertNotIn("latex", report["changed"][0])
        self.assertNotIn("pngs", review)

    def test_review_export_is_exclusive_and_requires_recognition_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            payload = {"schema": "test"}
            save_review(root, "review", payload)
            path = root / "stem-qualification" / "review.json"
            self.assertEqual(json.loads(path.read_bytes()), payload)
            with self.assertRaisesRegex(ValueError, "already exists"):
                save_review(root, "review", {"schema": "replacement"})
            self.assertEqual(json.loads(path.read_bytes()), payload)
            with self.assertRaisesRegex(ValueError, "Invalid review report name"):
                save_review(root, "../unsafe", payload)
        with patch("stem.notation_compare.read_candidate") as read:
            with self.assertRaisesRegex(ValueError, "requires recognition-only"):
                qualify("unused", "unused", review_name="review")
            read.assert_not_called()

    def test_recognition_only_cannot_save_candidate(self):
        with patch("stem.notation_compare.read_candidate") as read:
            with self.assertRaisesRegex(ValueError, "cannot save"):
                qualify("unused", "unused", recognition_only=True, save_current=True)
            read.assert_not_called()
