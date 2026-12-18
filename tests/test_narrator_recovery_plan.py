import json
from pathlib import Path
import tempfile
import unittest

from tests import test_narrator_replay as fixture_replay
from transcriber import narrator_recovery_plan as recovery, narrator_acoustic_evidence as acoustic
from transcriber import narrator_recovery_triage as triage
from transcriber.narrator_qualification import sha, canonical
from transcriber.narrator_synthesis import SynthesisError


class FakeProbe:
    identity = {"engine": "test-distinct-recognizer", "model_sha256": "f" * 64, "source_conditioning": False}

    def transcribe(self, raw):
        return {"transcript": "The keeper climbed the old stair.", "words": []}

    def finish(self):
        pass


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        fixture = fixture_replay.ReplayTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.directory, self.plan = fixture.run_job([fixture_replay.OH, fixture_replay.LATER])

    def test_parent_inventory_is_read_only_and_no_acceptance_is_authorized(self):
        before = recovery.snapshot(self.directory)
        report = recovery.build(self.directory, self.plan, control_count=1)
        self.assertEqual(report["counts"], {"parent-review": 1, "parent-accepted": 2})
        self.assertTrue(report["acoustic_requests"])
        self.assertIn("accepted-control", {r["role"] for r in report["acoustic_requests"]})
        self.assertFalse(report["acceptance_authorized"])
        inherited = [r for r in report["segments"] if r["state"] == "parent-accepted"]
        self.assertTrue(all("presentation_projections" in r for r in inherited))
        self.assertTrue(all(not r["acceptance_authorized"] for r in report["segments"]))
        self.assertEqual(recovery.checked_recovery(report), report)
        self.assertEqual(before, recovery.snapshot(self.directory))
        self.assertEqual(report, recovery.build(self.directory, self.plan, control_count=1))

    def test_changed_plan_and_checkpoint_fail_closed(self):
        self.plan["segments"][0]["text"] += " altered"
        with self.assertRaises(SynthesisError):
            recovery.build(self.directory, self.plan)

    def test_acoustic_evidence_is_bound_to_retained_audio(self):
        report = recovery.build(self.directory, self.plan, control_count=0)
        result = acoustic.run(self.directory, report, FakeProbe(), limit=1)
        self.assertFalse(result["acceptance_authorized"])
        self.assertEqual(result["processed_requests"], 1)
        self.assertEqual(result["rows"][0]["request"], report["acoustic_requests"][0])
        ledger = triage.triage(report, result)
        self.assertFalse(ledger["acceptance_authorized"])
        self.assertEqual(len(ledger["segments"]), len(report["segments"]))
        bad = dict(result, evidence_sha256="0" * 64)
        with self.assertRaises(SynthesisError):
            triage.triage(report, bad)
        self.assertEqual(result["evidence_sha256"], sha(canonical({k: v for k, v in result.items() if k != "evidence_sha256"})))
        path = self.directory / (report["acoustic_requests"][0]["stem"] + ".wav")
        raw = path.read_bytes()
        path.write_bytes(raw[:-2] + b"\x01\x02")
        with self.assertRaises(SynthesisError):
            acoustic.run(self.directory, report, FakeProbe(), limit=1)

    def test_report_cannot_be_written_inside_parent(self):
        with self.assertRaises(SynthesisError):
            recovery.write_new(self.directory / "recovery.json", {}, self.directory)


class ModelDigestTests(unittest.TestCase):
    def test_digest_binds_paths_and_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "model").write_bytes(b"first")
            before = acoustic.model_digest(root)
            (root / "model").write_bytes(b"second")
            self.assertNotEqual(before, acoustic.model_digest(root))


class VoskVersionTests(unittest.TestCase):
    """Vosk 0.3.45 has no macOS build on PyPI; the Apple Silicon recovery trial needs one accepted version there."""

    def test_each_platform_accepts_exactly_one_published_version(self):
        self.assertEqual(acoustic.pinned_vosk_version("Darwin"), "0.3.44")
        self.assertEqual(acoustic.pinned_vosk_version("Linux"), "0.3.45")
        self.assertEqual(acoustic.pinned_vosk_version("Windows"), "0.3.45")

    def test_other_installed_versions_are_refused_before_loading(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "am").mkdir()
            (root / "am" / "final.mdl").write_bytes(b"model")
            digest = acoustic.model_digest(root)
            for system, installed in (("Darwin", "0.3.45"), ("Linux", "0.3.44"), ("Windows", "0.3.43")):
                with mock.patch("platform.system", return_value=system), \
                        mock.patch("importlib.metadata.version", return_value=installed), \
                        self.assertRaisesRegex(SynthesisError, "Unsupported Vosk package version"):
                    acoustic.VoskProbe(root, digest)

    def test_model_digest_order_is_the_same_on_every_platform(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "graph" / "phones").mkdir(parents=True)
            names = ["README", "am.mdl", "graph/Gr.fst", "graph/disambig.int", "graph/phones/word.int", "graph/phones.txt"]
            for name in names:
                (root / name).write_bytes(name.encode())
            # Byte-wise, component by component: what POSIX path sorting has always produced.
            expected = hashlib.sha256()
            for name in ["README", "am.mdl", "graph/Gr.fst", "graph/disambig.int", "graph/phones/word.int",
                         "graph/phones.txt"]:
                expected.update(name.encode() + b"\0")
                expected.update(hashlib.sha256(name.encode()).digest())
            self.assertEqual(acoustic.model_digest(root), expected.hexdigest())
