import copy
from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.test_narrator_contract import PACKAGE, VERIFIER, build
from tests.test_narrator_n5 import CATALOGUE, FakeRenderer, FakeVerifier, book, fixture_context
from transcriber import narrator_batch, narrator_contract, narrator_jobs as jobs, narrator_n5
from transcriber import narrator_policy as policies, narrator_staging, narrator_verifier
from transcriber.narrator_synthesis import SynthesisError, audio_info


class Renderer(FakeRenderer):
    def __init__(self, script=None, events=None):
        super().__init__(script)
        self.active = False
        self.events = [] if events is None else events

    def attempt(self, text, route):
        if self.active:
            raise AssertionError("Render during verification")
        self.events.append(("render", text, route["attempt"]))
        raw, render = super().attempt(text, route)
        render["audio_s"] = audio_info(raw)["frames"] / 24000
        return raw, render

    def begin_verification(self):
        if self.active:
            raise AssertionError("Nested verification")
        self.active = True
        self.events.append(("release",))

    def end_verification(self):
        self.active = False
        self.events.append(("unblock",))


class Verifier(FakeVerifier):
    def __init__(self, renderer, fail_after=None):
        super().__init__(renderer, fail_after)
        self.remaining = None
        self.windows = 0

    @contextmanager
    def exclusive_batch(self, renderer, max_requests):
        renderer.begin_verification()
        self.remaining = max_requests
        self.windows += 1
        renderer.events.append(("start",))
        try:
            yield self
        finally:
            self.remaining = None
            renderer.events.append(("stop",))
            renderer.end_verification()

    def transcribe(self, path):
        if not self.renderer.active or not self.remaining:
            raise AssertionError("Verification outside its bounded window")
        self.remaining -= 1
        text = super().transcribe(path)
        self.renderer.events.append(("verify", text))
        return text


class BatchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.plan = book(["The keeper watched the waves crash against the harbour wall.",
                          "She walked along the quay before the storm arrived.",
                          "The bell rang twice from the tower above the village.",
                          "The pilot steered the boat across the dark water."])
        self.policy = policies.registered("mlx-b8d4-pause-v1-r1")
        self.contract = build(PACKAGE, schema=narrator_contract.BATCH_SCHEMA)
        self.adapter = narrator_contract.identity(self.contract)
        self.context = fixture_context(adapter=self.adapter, model=self.contract["synthesis"]["model_sha256"])
        self.context["verifier"] = copy.deepcopy(VERIFIER)

    def run_job(self, renderer, verifier=None, **kwargs):
        options = {"max_new": 64, "batch_size": 3, "context": self.context, "contract": self.contract}
        options.update(kwargs)
        return narrator_n5.run_policy_job(self.root, self.plan, "c" * 64, self.adapter, self.policy,
                                          renderer, verifier or Verifier(renderer), **options)

    def directory(self):
        return next((self.root / jobs.STORE).iterdir())

    def stages(self):
        return sorted(self.directory().glob(".unverified-*.stage"))

    def test_batches_verify_in_source_order_and_report_only_terminal_segments(self):
        renderer = Renderer()
        events = []
        result = self.run_job(renderer, progress=events.append)
        self.assertEqual(result["state"], "research_complete")
        self.assertEqual(result["batch"]["verification_windows"], 2)
        self.assertEqual(result["batch"]["rendered_attempts"], 4)
        self.assertEqual(result["batch"]["peak_staged_attempts"], 3)
        self.assertEqual([e["completed_segments"] for e in events], [0, 1, 2, 3, 4])
        self.assertEqual([e[0] for e in renderer.events[:4]], ["render", "render", "render", "release"])
        self.assertEqual([e[1].split()[0:2] for e in renderer.events if e[0] == "verify"],
                         [s["text"].split()[0:2] for s in self.plan["segments"]])
        self.assertEqual(self.stages(), [])
        self.assertFalse(renderer.active)

    def test_retry_blocks_later_verification_without_rerendering_later_audio(self):
        renderer = Renderer(lambda text, route: ("omit" if "keeper" in text and route["attempt"] < 4 else "pass", None))
        result = self.run_job(renderer)
        self.assertEqual(result["state"], "research_complete")
        first = [call for call in renderer.calls if "keeper" in call[0]]
        self.assertEqual([call[3] for call in first], [7, 1007, 2007, 7, 1007])
        self.assertEqual([call[2] for call in first], ["b8d4"] * 3 + ["q8"] * 2)
        self.assertEqual(len(renderer.calls), 8)
        verification = [e for e in renderer.events if e[0] == "verify"]
        self.assertTrue(all("keeper" in e[1] for e in verification[:5]))
        self.assertIn("She walked", verification[5][1])
        self.assertEqual(self.stages(), [])

    def test_verifier_outage_resume_uses_retained_wav_with_smaller_budget(self):
        renderer = Renderer()
        with self.assertRaises(narrator_verifier.VerificationUnavailable):
            self.run_job(renderer, Verifier(renderer, fail_after=1))
        retained = self.stages()
        self.assertEqual(len(retained), 2)
        self.assertEqual(len(renderer.calls), 3)
        self.assertFalse(renderer.active)
        original = retained[-1].read_bytes()
        result = self.run_job(renderer, batch_size=1, max_new=1)
        self.assertEqual(result["state"], "paused")
        self.assertEqual(result["completed_segments"], 2)
        self.assertEqual(result["batch"]["rendered_attempts"], 0)
        self.assertEqual(result["batch"]["remaining_staged_attempts"], 1)
        self.assertEqual(retained[-1].read_bytes(), original)
        self.assertEqual(len(renderer.calls), 3)
        result = self.run_job(renderer)
        self.assertEqual(result["state"], "research_complete")
        self.assertEqual(len(renderer.calls), 4)
        self.assertEqual(self.stages(), [])

    def test_stop_after_render_preserves_stage_without_starting_verifier(self):
        stop = self.root / "stop"
        def script(text, route):
            stop.touch()
            return "pass", None
        renderer = Renderer(script)
        result = self.run_job(renderer, stop=stop)
        self.assertEqual((result["generated_segments"], result["state"]), (0, "paused"))
        self.assertEqual(result["batch"]["verification_windows"], 0)
        self.assertEqual(len(self.stages()), 1)
        stop.unlink()
        renderer.script = lambda text, route: ("pass", None)
        result = self.run_job(renderer)
        self.assertEqual(result["state"], "research_complete")
        self.assertEqual(len(renderer.calls), 4)

    def test_interruption_after_verification_commit_reconciles_without_repeating_attempt(self):
        renderer = Renderer()
        with patch.object(narrator_staging.StagedAttempts, "retire_committed", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.run_job(renderer)
        self.assertEqual(len(self.stages()), 3)
        self.assertTrue((self.directory() / "000000.l0.p00.a00.json").is_file())
        result = self.run_job(renderer)
        self.assertEqual(result["state"], "research_complete")
        self.assertEqual(result["batch"]["reconciled_attempts"], 1)
        self.assertEqual(len(renderer.calls), 4)
        self.assertEqual(len([e for e in renderer.events if e[0] == "verify"]), 4)
        self.assertEqual(self.stages(), [])

    def test_overcap_relayout_and_review_match_serial_rules(self):
        self.plan = book(["The keeper wrote every evening in the log. " * 12, CATALOGUE,
                          "The lighthouse stood above the cove."])
        renderer = Renderer(lambda text, route: ("omit" if "Venn" in text else "pass",
                                                  62.0 if len(text) > 300 else None))
        result = self.run_job(renderer)
        self.assertEqual(result["state"], "needs_review")
        self.assertEqual(result["needs_review_segments"], [1])
        marker = json.loads((self.directory() / "000000.json").read_bytes())
        self.assertEqual(marker["layout"]["level"], 1)
        self.assertGreater(len(marker["pieces"]), 1)
        self.assertEqual(self.stages(), [])

    def relayout_fixture(self):
        self.plan = book(["The keeper wrote every evening in the log. " * 12, "The lighthouse stood above the cove."])

    def serial_result(self, renderer):
        from tests.test_narrator_n5 import FakeVerifier as SerialVerifier
        contract = build(PACKAGE)
        adapter = narrator_contract.identity(contract)
        context = fixture_context(adapter=adapter, model=contract["synthesis"]["model_sha256"])
        context["verifier"] = copy.deepcopy(VERIFIER)
        with tempfile.TemporaryDirectory() as root:
            return narrator_n5.run_policy_job(root, self.plan, "c" * 64, adapter, self.policy, renderer,
                                              SerialVerifier(renderer), max_new=64, context=context, contract=contract)

    def test_relayouts_are_counted_once_per_event_as_in_serial_mode(self):
        self.relayout_fixture()
        scripts = {1: lambda text, route: ("pass", 62.0 if len(text) > 300 else None),
                   2: lambda text, route: ("pass", 62.0 if len(text) > 200 else None),
                   3: lambda text, route: ("pass" if "cove" in text else "omit", None if "cove" in text else 62.0)}
        root = self.root
        for expected, script in scripts.items():
            self.assertEqual(self.serial_result(FakeRenderer(script))["relayouts"], expected)
            for size in (1, 3, 7):
                with self.subTest(expected=expected, size=size):
                    self.root = root / f"{expected}-{size}"
                    self.root.mkdir()
                    result = self.run_job(Renderer(script), batch_size=size)
                    self.assertEqual(result["relayouts"], expected)
                    self.assertGreaterEqual(result["rejection_reasons"]["over-cap"], expected)

    def test_resumed_runs_do_not_count_an_earlier_relayout_again(self):
        self.relayout_fixture()
        stop = self.root / "stop"
        script = lambda text, route: ("pass", 62.0 if len(text) > 300 else None)  # noqa: E731

        class Stopping(Verifier):
            def transcribe(self, path):
                stop.touch()
                return super().transcribe(path)
        renderer = Renderer(script)
        first = self.run_job(renderer, Stopping(renderer), stop=stop)
        self.assertEqual((first["state"], first["attempts"], first["relayouts"]), ("paused", 1, 1))
        self.assertFalse(list(self.directory().glob("000000.l1.*")))
        idle = self.run_job(renderer, stop=stop)
        self.assertEqual((idle["attempts"], idle["relayouts"]), (0, 0))
        stop.unlink()
        result = self.run_job(renderer)
        self.assertEqual((result["state"], result["relayouts"]), ("research_complete", 0))

    def test_interrupted_retirement_of_an_over_cap_attempt_is_not_counted_on_resume(self):
        self.relayout_fixture()
        renderer = Renderer(lambda text, route: ("pass", 62.0 if len(text) > 300 else None))
        with patch.object(narrator_staging.StagedAttempts, "retire_committed", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.run_job(renderer)
        result = self.run_job(renderer)
        self.assertEqual(result["batch"]["reconciled_attempts"], 1)
        self.assertEqual((result["state"], result["relayouts"]), ("research_complete", 0))
        self.assertNotIn("over-cap", result["rejection_reasons"])

    def test_contextual_verification_has_committed_preceding_audio(self):
        from transcriber.narrator_synthesis import PLANNER_V2
        self.policy = policies.registered("mlx-b8d4-pause-v1-r4")
        text = "The keeper watched the storm and wrote in the log before the ship returned. " * 25
        self.plan = book([text], PLANNER_V2)
        self.assertGreater(self.plan["segment_count"], 1)
        observed = []
        original = narrator_n5.PolicyRun.preceding

        def preceding(run, directory, job, segment, layout, piece, chosen):
            result = original(run, directory, job, segment, layout, piece, chosen)
            if segment["index"] and piece == 0:
                previous = self.plan["segments"][segment["index"] - 1]
                self.assertIsNotNone(jobs.verified_segment(directory, job, previous))
                self.assertIsNotNone(result[2])
                observed.append(segment["index"])
            return result

        with patch.object(narrator_n5.PolicyRun, "preceding", preceding):
            result = self.run_job(Renderer())
        self.assertEqual(result["state"], "research_complete")
        self.assertEqual(observed, list(range(1, self.plan["segment_count"])))

    def test_batch_contract_is_explicit_and_cannot_use_serial_mode(self):
        renderer = Renderer()
        for size in (0, 8, True, None):
            with self.assertRaises(SynthesisError):
                self.run_job(renderer, batch_size=size)
        with self.assertRaisesRegex(SynthesisError, "own runtime contract"):
            self.run_job(renderer, contract=build(PACKAGE))
        self.assertEqual(renderer.calls, [])
        self.assertFalse((self.root / jobs.STORE).exists())


if __name__ == "__main__":
    unittest.main()
