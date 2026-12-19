import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests import test_narrator_replay as fixture
from transcriber import narrator_completion as completion, narrator_literary_repair as repair
from transcriber import narrator_mastering_limiter as limiter, narrator_recovery_plan as recovery
from transcriber.narrator_qualification import sha
from transcriber.narrator_synthesis import SynthesisError


class RepairTests(unittest.TestCase):
    def project(self, text, **kwargs):
        segment = {"index": 0, "text": text, "text_sha256": sha(text.encode("utf-8"))}
        return repair.propose(segment, 0, len(text), "spoken-v4", **kwargs)

    def test_words_preserved_in_bracketed_quotation(self):
        result = self.project("[“Wordsworth's Tintern Abbey”]", brackets=True, quotes=True)
        self.assertEqual(result["spoken"], "Wordsworth's Tintern Abbey.")
        self.assertEqual(len(result["repair_edits"]), 4)
        self.assertFalse(result["acceptance_authorized"])

    def test_ambiguous_numeric_symbols_are_not_removed(self):
        result = self.project('See [12] and 5" boards.', brackets=True, quotes=True)
        self.assertEqual(result["original_spoken"], result["spoken"])
        self.assertEqual(result["repair_edits"], [])

    def test_nested_brackets_abstain(self):
        result = self.project("[a [nested] aside]", brackets=True)
        self.assertEqual(result["repair_edits"], [])

    def test_no_general_normalization(self):
        result = self.project("September 2d. Dr. Walton arrived.", brackets=True, quotes=True)
        self.assertEqual(result["original_spoken"], result["spoken"])


class CompletionTests(unittest.TestCase):
    def setUp(self):
        f = fixture.ReplayTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.directory, self.plan = f.run_job([fixture.OH, fixture.LATER])
        self.workspace = f.root / "local-completions"
        self.request = completion.template(self.directory, self.plan)
        self.request["authorization"] = {"operator": "fixture", "statement": "Local trial only",
                                         "allowed_bases": ["owner-assumed"]}
        for row in self.request["reviews"]:
            for piece in row["pieces"]:
                if piece["choice"] is None:
                    piece["choice"] = {"kind": "retained", "record_sha256": piece["attempts"][0]["record_sha256"],
                                       "basis": "owner-assumed", "note": "Fixture assumption"}

    def test_completion_is_separate_resumable_and_honest(self):
        before = recovery.snapshot(self.directory)
        directory, ledger = completion.build(self.directory, self.plan, self.request, self.workspace)
        self.assertEqual(len(ledger["segments"]), self.plan["segment_count"])
        self.assertGreater(ledger["basis_counts"]["owner-assumed"], 0)
        self.assertFalse(ledger["production_acceptance"])
        self.assertEqual((directory, ledger), completion.build(self.directory, self.plan, self.request, self.workspace))
        self.assertEqual(before, recovery.snapshot(self.directory))
        (directory / ledger["segments"][0]["file"]).write_bytes(b"bad")
        with self.assertRaises(SynthesisError):
            completion.build(self.directory, self.plan, self.request, self.workspace)

    def test_rejected_attempt_cannot_be_called_verified(self):
        for row in self.request["reviews"]:
            for piece in row["pieces"]:
                if piece["choice"]["basis"] == "owner-assumed":
                    piece["choice"].update(basis="parent-verifier", note="")
        with self.assertRaises(SynthesisError):
            completion.build(self.directory, self.plan, self.request, self.workspace)

    def test_missing_or_unapproved_decision_holds(self):
        self.request["authorization"]["allowed_bases"] = []
        with self.assertRaises(SynthesisError):
            completion.build(self.directory, self.plan, self.request, self.workspace)

    def test_replacement_can_reuse_retained_audio_without_rendering(self):
        row = self.request["reviews"][0]
        row["replacement"] = [{"retained_piece": p["piece"], "choice": p["choice"]} for p in row["pieces"]]
        for p in row["pieces"]:
            p["choice"] = None
        assets = self.workspace.parent / "assets"
        assets.mkdir()
        _, ledger = completion.build(self.directory, self.plan, self.request, self.workspace, assets=assets)
        self.assertGreater(ledger["basis_counts"]["owner-assumed"], 0)
        self.assertFalse(ledger["production_acceptance"])

    def test_incomplete_or_changed_inventory_holds(self):
        self.request["reviews"].clear()
        with self.assertRaises(SynthesisError):
            completion.build(self.directory, self.plan, self.request, self.workspace)


class LimiterTests(unittest.TestCase):
    def test_filter_has_no_auto_gain_and_compensates_latency(self):
        chain = limiter.filter_chain(4.3, -4)
        self.assertIn("volume=4.30dB", chain)
        self.assertIn("level=0:latency=1", chain)
        self.assertIn("aresample=96000", chain)
        with self.assertRaises(SynthesisError):
            limiter.filter_chain(4.3, 0)

    def test_output_measurement_controls_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "book.m4b"
            output.write_bytes(b"fixture")
            with patch.object(limiter.book, "measure_loudness", side_effect=[(-23.3,-3),(-19,-2.9),(-19.2,-3.1)]), \
                    patch.object(limiter.book, "run_ffmpeg", return_value=type("R", (), {"returncode":0})()) as run:
                result = limiter.master_limited("ffmpeg", output, output, None, "Fixture", "", output)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(result["attempt"], 2)
            self.assertTrue(result["target_met"])
            self.assertFalse(result["qualified"])
