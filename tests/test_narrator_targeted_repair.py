import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_narrator_replay as fixtures
from tests.test_narrator_n5 import wav
from transcriber import narrator_targeted_repair as targeted, narrator_literary_repair as repair
from transcriber import narrator_policy as policies, narrator_recovery_plan as recovery
from transcriber.narrator_qualification import sha
from transcriber.narrator_synthesis import SynthesisError, seal


def history(kind, expected, heard="", start=2, count=2):
    edit = {"kind": kind, "expected": expected, "heard": heard, "start": start}
    return [({"outcome": "rejected", "verification": {"checks": {"content": {
        "differences": [edit], "second": {"differences": [edit]}}}}}, b"") for _ in range(count)]


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.policy = policies.registered("mlx-bf16-spoken-v4-r1")

    def task(self, text, readings):
        segment = {"index": 0, "text": text, "text_sha256": sha(text.encode("utf-8"))}
        row = {"layout": {"pieces": [{"start": 0, "end": len(text), "content_class": "prose"}]}}
        return targeted.proposed_task(segment, row, 0, self.policy, readings)

    def test_repeated_bracket_omission_preserves_words(self):
        task = self.task("The sky [the moon] was clear.", history("missing", "the moon"))
        self.assertEqual(task["kind"], "literary-delimiters")
        self.assertEqual(task["projections"][0]["spoken"], "The sky the moon was clear.")

    def test_repeated_quote_read_aloud(self):
        task = self.task('He said "come here" and left.', history("extra", "", "quote"))
        self.assertEqual(task["projections"][0]["spoken"], "He said come here and left.")

    def test_ambiguous_disagreement_and_single_reading_hold(self):
        self.assertIsNone(self.task("The sky [the moon] was clear.", history("missing", "the moon", count=1)))
        self.assertIsNone(self.task("The assistants came.", history("substitution", "assistants", "assistance")))
        readings = history("missing", "the moon")
        readings[0][0]["verification"]["checks"]["content"]["second"]["differences"] = []
        self.assertIsNone(self.task("The sky [the moon] was clear.", readings))

    def test_two_of_three_takes_suffice_when_one_garbles_the_same_spot(self):
        # Frankenstein passage 404: two takes say "quote", the third garbles the same words as "fairy".
        readings = history("extra", "", "quote", count=3)
        other = {"kind": "substitution", "expected": "very", "heard": "fairy", "start": 2}
        readings[1][0]["verification"]["checks"]["content"] = {"differences": [other], "second": {"differences": [other]}}
        task = self.task('He said "come here" and left.', readings)
        self.assertEqual(task["projections"][0]["spoken"], "He said come here and left.")
        readings[2][0]["verification"]["checks"]["content"] = readings[1][0]["verification"]["checks"]["content"]
        self.assertIsNone(self.task('He said "come here" and left.', readings))
        readings = history("extra", "", "quote", count=3)
        readings[2][0]["outcome"] = "passed"
        self.assertIsNone(self.task('He said "come here" and left.', readings))

    def test_no_general_rewrite_or_unbalanced_quote(self):
        self.assertIsNone(self.task("September 2d.", history("substitution", "second", "two")))
        self.assertIsNone(self.task('He said "come here.', history("extra", "", "quote")))


class CandidateRuleTests(unittest.TestCase):
    def test_spelling_variants_and_closing_stock_phrase_are_set_aside_as_in_production(self):
        # Frankenstein repairs 400 and 405: archaic spellings are always transcribed in modern form.
        found, aside = targeted.reportable("We went from Strasburgh to Mainz with Clerval.",
                                           "We went from Strasbourg to Mainz with Clairvill. Thank you.")
        self.assertEqual(found, [])
        self.assertEqual(sorted(e["kind"] for e in aside), ["extra", "variant", "variant"])

    def test_wrong_words_and_garbled_names_still_hold(self):
        self.assertTrue(targeted.reportable("The east wind rose.", "The west wind rose.")[0])
        self.assertTrue(targeted.reportable("Your affectionate brother, R. Walton.",
                                            "Your affectionate brother, Chauf Aham.")[0])
        self.assertTrue(targeted.reportable("Thank you, he said, and left.", "He said, and left.")[0])
        self.assertTrue(targeted.reportable("He came home.", "He came home quote.")[0])


class Renderer:
    def __init__(self, interrupt=False):
        self.interrupt = interrupt
        self.calls = 0
        self.releases = 0

    def attempt(self, text, route):
        self.calls += 1
        if self.interrupt:
            raise RuntimeError("interrupted")
        return wav(max(.5, len(text)/14), tag=self.calls), {"token_limited": False}

    def release(self):
        self.releases += 1


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        f = fixtures.ReplayTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.directory, self.plan = f.run_job([fixtures.OH, fixtures.LATER])
        self.workspace = f.root.parent / (f.root.name + "-repair")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.workspace, ignore_errors=True))
        self.policy = policies.registered("mlx-bf16-spoken-v4-r1")
        segment = self.plan["segments"][0]
        projection = repair.propose(segment, 0, len(segment["text"]), self.policy["presentation"]["name"])
        self.expected = projection["spoken"]
        task = seal({"segment_index":0, "pieces":[0], "projections":[projection],
                     "routes":[policies.route(self.policy,"prose",i,3) for i in (3,4)]}, "task_sha256")
        self.repair_plan = seal({"tasks":[task]}, "repair_plan_sha256")
        self.probes = 0

    def probe(self, raw):
        self.probes += 1
        return self.expected

    def run_trial(self, renderer, **kwargs):
        with patch.object(targeted,"make_plan",return_value=self.repair_plan):
            return targeted.run(self.directory,self.plan,self.repair_plan,self.workspace,
                                renderer,self.probe,{"fixture":True},**kwargs)

    def test_candidate_resume_and_parent_integrity(self):
        before = recovery.snapshot(self.directory)
        renderer = Renderer()
        target, report = self.run_trial(renderer)
        self.assertEqual(report["counts"], {"candidate":1})
        self.assertFalse(report["acceptance_authorized"])
        self.assertEqual(self.run_trial(renderer), (target, report))
        self.assertEqual((renderer.calls,self.probes),(1,2))
        self.assertEqual(before,recovery.snapshot(self.directory))

    def test_interruption_consumes_slot(self):
        renderer = Renderer(interrupt=True)
        with self.assertRaisesRegex(RuntimeError,"interrupted"):
            self.run_trial(renderer)
        renderer.interrupt = False
        target, report = self.run_trial(renderer)
        self.assertEqual(report["counts"], {"candidate":1})
        self.assertEqual(renderer.calls,2)
        self.assertEqual(len(list(target.glob("*.reserved.json"))),2)

    def test_verification_interruption_reuses_committed_render(self):
        renderer = Renderer()
        def interrupted(raw):
            raise RuntimeError("verifier interrupted")
        original = self.probe
        self.probe = interrupted
        with self.assertRaisesRegex(RuntimeError, "verifier interrupted"):
            self.run_trial(renderer)
        self.probe = original
        _, report = self.run_trial(renderer, max_new=0)
        self.assertEqual(report["counts"], {"candidate":1})
        self.assertEqual(renderer.calls, 1)

    def test_real_parent_ambiguous_spelling_is_not_a_repair(self):
        before = recovery.snapshot(self.directory)
        plan = targeted.make_plan(self.directory, self.plan)
        self.assertEqual(plan["tasks"], [])
        self.assertTrue(plan["held"])
        self.assertEqual(plan, targeted.make_plan(self.directory, self.plan))
        self.assertEqual(before, recovery.snapshot(self.directory))

    def test_dirty_audio_is_not_candidate_and_retry_bound_survives(self):
        renderer = Renderer()
        self.probe = lambda raw: "wrong words"
        _, report = self.run_trial(renderer,max_new=1)
        self.assertEqual(report["counts"],{"hold":1})
        self.run_trial(renderer,max_new=1)
        self.run_trial(renderer,max_new=1)
        self.assertEqual(renderer.calls,2)
