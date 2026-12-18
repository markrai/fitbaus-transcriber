import tempfile
from pathlib import Path
import unittest

from tests import test_narrator_replay as fixture
from tests.test_narrator_n5 import wav
from transcriber import narrator_jobs as jobs, narrator_recovery_plan as recovery
from transcriber import narrator_recovery_trial as trial, narrator_presentation as presentation
from transcriber.narrator_qualification import sha
from transcriber.narrator_synthesis import read_object, SynthesisError


class Probe:
    def __init__(self, name, digest, transcripts):
        self.identity = {"engine": name, "model_sha256": digest * 64, "source_conditioning": False}
        self.transcripts = transcripts
        self.calls = 0

    def transcribe(self, raw):
        self.calls += 1
        return {"transcript": self.transcripts[sha(raw)]}

    def finish(self):
        pass


class RetryRenderer:
    def __init__(self, primary, secondary, *, interrupted=False, good=False):
        self.primary = primary
        self.secondary = secondary
        self.interrupted = interrupted
        self.good = good
        self.calls = []
        self.releases = 0

    def attempt(self, expected, route):
        self.calls.append(route)
        if self.interrupted:
            raise RuntimeError("interrupted render")
        raw = wav(max(0.5, len(expected) / 14), tag=route["seed"] % 7)
        heard = expected if self.good else "unrelated words"
        self.primary.transcripts[sha(raw)] = heard
        self.secondary.transcripts[sha(raw)] = heard
        return raw, {"token_limited": False}

    def release(self):
        self.releases += 1


class TrialTests(unittest.TestCase):
    def setUp(self):
        f = fixture.ReplayTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.directory, self.plan = f.run_job([fixture.OH, fixture.LATER])
        self.workspace = f.root / "recovery-trials"
        self.manifest = recovery.build(self.directory, self.plan, control_count=1)
        job = jobs.sealed_job(read_object(self.directory / "job.json", 16384))
        policy = jobs.read_policy(self.directory, job)
        transcripts = {}
        for segment, row in zip(self.plan["segments"], self.manifest["segments"]):
            for piece, span in enumerate(row["layout"]["pieces"]):
                expected = presentation.present_piece(segment, span, policy["presentation"]["name"])[0]
                for _, raw in jobs.piece_attempts(self.directory, job, segment, row["layout"], piece, jobs.MAX_ATTEMPT_FILES):
                    transcripts[sha(raw)] = expected
        self.primary = Probe("fixture-primary", "a", transcripts)
        self.secondary = Probe("fixture-independent", "b", transcripts)

    def run_trial(self, **kwargs):
        return trial.run(self.directory, self.plan, self.manifest, self.workspace,
                         self.primary, self.secondary, **kwargs)

    def test_resume_and_parent_isolation(self):
        before = recovery.snapshot(self.directory)
        target, report = self.run_trial()
        self.assertTrue(report["complete"])
        self.assertFalse(report["acceptance_authorized"])
        self.assertGreater(self.primary.calls, 0)
        calls = self.primary.calls
        self.assertEqual((target, report), self.run_trial())
        self.assertEqual(self.primary.calls, calls)
        self.assertEqual(before, recovery.snapshot(self.directory))

    def test_candidate_audio_tampering_is_refused(self):
        target, report = self.run_trial()
        path = target / report["segments"][0]["pieces"][0]["selected"]["audio"]
        path.write_bytes(b"bad")
        with self.assertRaises(SynthesisError):
            self.run_trial()

    def test_recognizers_must_be_distinct(self):
        self.secondary.identity = self.primary.identity
        with self.assertRaises(SynthesisError):
            self.run_trial()

    def test_unconfirmed_content_holds_without_retry(self):
        self.secondary.transcripts = {k: "unrelated words" for k in self.secondary.transcripts}
        _, report = self.run_trial()
        self.assertFalse(report["complete"])
        self.assertTrue(all(row["state"] != "candidate-complete" for row in report["segments"]))

    def disputed_fixture(self):
        row = self.manifest["segments"][0]
        self.assertEqual(row["state"], "parent-review")
        self.primary.transcripts = dict(self.primary.transcripts)
        self.secondary.transcripts = dict(self.secondary.transcripts)
        for piece in row["pieces"]:
            for attempt in piece["attempts"]:
                digest = attempt["audio_sha256"]
                self.primary.transcripts[digest] = "unrelated words"
                self.secondary.transcripts[digest] = "unrelated words"

    def test_retry_budget_persists_across_invocations(self):
        self.disputed_fixture()
        renderer = RetryRenderer(self.primary, self.secondary)
        options = {"renderer": renderer, "renderer_identity": {"fixture": True}, "max_new": 1}
        target, _ = self.run_trial(**options)
        self.assertEqual(len(renderer.calls), 1)
        self.run_trial(**options)
        self.assertEqual(len(renderer.calls), 2)
        self.run_trial(**options)
        self.assertEqual(len(renderer.calls), 2)
        self.assertEqual(len(list(target.glob("*.reserved.json"))), 2)
        self.assertEqual(renderer.releases, 2)

    def test_interrupted_reservation_is_not_rendered_again(self):
        self.disputed_fixture()
        renderer = RetryRenderer(self.primary, self.secondary, interrupted=True)
        options = {"renderer": renderer, "renderer_identity": {"fixture": True}, "max_new": 1}
        with self.assertRaisesRegex(RuntimeError, "interrupted render"):
            self.run_trial(**options)
        renderer.interrupted = False
        target, _ = self.run_trial(**options)
        self.assertEqual(len(renderer.calls), 2)
        self.assertNotEqual(renderer.calls[0]["seed"], renderer.calls[1]["seed"])
        self.run_trial(**options)
        self.assertEqual(len(renderer.calls), 2)
        self.assertEqual(len(list(target.glob("*.reserved.json"))), 2)

    def test_physical_cap_takes_precedence_over_shared_defects(self):
        self.assertFalse(trial.retryable({"evaluation": {"shared_defects": [["missing"]],
            "physical_reasons": ["over-cap"]}}))

    def test_preview_uses_mastering_program_without_delivery(self):
        target, report = self.run_trial(preview=True)
        self.assertTrue(report["complete"])
        self.assertTrue((target / "EXPERIMENTAL-program.wav").is_file())
        preview = read_object(target / "EXPERIMENTAL-program.json", 16384)
        self.assertFalse(preview["acceptance_authorized"])
        self.assertEqual(preview["report_sha256"], report["report_sha256"])


if __name__ == "__main__":
    unittest.main()


class VerifierCommandTests(unittest.TestCase):
    def test_virtual_environment_python_symlink_is_not_resolved(self):
        import os
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / "base-python"
            base.write_text("")
            link = Path(temporary) / "venv" / "bin" / "python"
            link.parent.mkdir(parents=True)
            try:
                os.symlink(base, link)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            self.assertEqual(trial.verifier_command(link), str(link))
            self.assertNotEqual(trial.verifier_command(link), str(base.resolve()))
