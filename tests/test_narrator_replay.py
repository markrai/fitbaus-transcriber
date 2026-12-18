import json
from pathlib import Path
import tempfile
import unittest

from tests.test_narrator_contract import PACKAGE, build
from tests.test_narrator_n5 import FakeRenderer, book, fixture_context
from tests.test_narrator_risk_v3 import KEY, ProbeVerifier
from transcriber import narrator_contract as contracts, narrator_jobs as jobs, narrator_n5
from transcriber import narrator_policy as policies, narrator_replay as replay
from transcriber.narrator_qualification import sha
from transcriber.narrator_synthesis import PLANNER_V2, SynthesisError


OH = "Oh, the keeper climbed the old stair in 1914 and trimmed the lamp before the storm."
LATER = " ".join(f"The storm arrived before night number {n}, and the keeper stayed awake until morning."
                 for n in range(12))


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def run_job(self, texts):
        """A risk-v3 job whose recogniser writes the interjection "Oh," as "O" in both readings."""
        plan = book(texts, PLANNER_V2)
        renderer = FakeRenderer()
        original = renderer.attempt

        def attempt(spoken, route):
            raw, render = original(spoken, route)
            renderer.transcripts[sha(raw)] = spoken.replace("Oh,", "O")
            return raw, render
        renderer.attempt = attempt
        contract = build(PACKAGE, schema=contracts.CONTENT_SCHEMA)
        identity = contracts.identity(contract)
        result = narrator_n5.run_policy_job(
            self.root, plan, "c" * 64, identity, policies.registered(KEY), renderer, ProbeVerifier(renderer),
            max_new=40, context=fixture_context(adapter=identity), contract=contract)
        return self.root / jobs.STORE / result["job_id"], plan

    def test_a_complete_replay_recovers_a_spelling_and_keeps_the_real_run(self):
        directory, plan = self.run_job([OH, LATER])
        before = {path.name: path.read_bytes() for path in directory.iterdir() if path.is_file()}
        report = replay.replay(replay.Job(directory, plan))
        self.assertEqual(report["fidelity"], [])
        self.assertEqual((report["accepted"], report["in_review"]), ([1, 2], [0]))
        real = report["verifiers"]["risk-v3"]
        self.assertEqual((real["review_now_accepted"], real["accepted_now_not_accepted"]), ([], []))
        new = report["verifiers"]["risk-v3c"]
        self.assertEqual((new["review_now_accepted"], new["accepted_now_not_accepted"]), ([0], []))
        self.assertEqual(new["passages"][0]["evidence"], "complete")  # first in its section: same silence
        self.assertEqual(new["passages"][0]["accepted_attempts"], ["000000.l0.p00.a00"])
        self.assertEqual({new["passages"][n]["evidence"] for n in (1, 2)}, {"complete"})  # another section
        after = {path.name: path.read_bytes() for path in directory.iterdir() if path.is_file()}
        self.assertEqual(before, after)

    def test_later_readings_after_other_audio_are_only_a_screen(self):
        directory, plan = self.run_job([OH + " " + LATER])
        report = replay.replay(replay.Job(directory, plan))
        self.assertEqual(report["fidelity"], [])
        passages = report["verifiers"]["risk-v3c"]["passages"]
        self.assertEqual(passages[0]["status"], "accept")
        # The first passage's next piece and the next passage were read after silence in the real run.
        self.assertIn("screened", {passage["evidence"] for passage in passages.values()})

    def test_an_unfaithful_replay_withholds_the_counterfactual(self):
        directory, plan = self.run_job([OH, LATER])
        path = directory / "000000.l0.p00.a00.json"
        record = json.loads(path.read_bytes())
        record["verification"]["reasons"] = ["words-added"]
        path.write_text(json.dumps(record), encoding="utf-8")
        report = replay.replay(replay.Job(directory, plan))
        self.assertEqual([row["problem"] for row in report["fidelity"]], ["verdict"])
        self.assertEqual(report["verifiers"], {})

    def test_only_risk_v3_jobs_without_regeneration(self):
        directory, plan = self.run_job([OH, LATER])
        (directory / "000000.review.r0.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(SynthesisError, "regenerated"):
            replay.Job(directory, plan)
        (directory / "000000.review.r0.json").unlink()
        policy = json.loads((directory / "policy.json").read_bytes())
        policy["verification"]["name"] = "risk-v2"
        (directory / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
        with self.assertRaisesRegex(SynthesisError, "risk-v3 job"):
            replay.Job(directory, plan)


if __name__ == "__main__":
    unittest.main()
