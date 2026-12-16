import json
from pathlib import Path
import tempfile
import unittest

from tests.test_narrator_contract import PACKAGE, build
from tests.test_narrator_n5 import FakeRenderer, FakeVerifier, book, fixture_context, wav
from transcriber import narrator_content as content, narrator_contract as contracts, narrator_jobs as jobs
from transcriber import narrator_n5, narrator_policy as policies, narrator_verifier as verifier
from transcriber.narrator_qualification import sha
from transcriber.narrator_synthesis import PLANNER_V2, SynthesisError


KEY = "mlx-b8d4-spoken-v1-r2"
SOURCE = "The keeper climbed the old stair in 1914 and trimmed the lamp before the storm arrived."
NAMED = "Then Khosrow crossed the river with forty men."


def judge(source, first, second=None, content_class="prose", context=""):
    calls = []

    def corroborate():
        calls.append(1)
        return {"transcript": first if second is None else second, "context": "silence"}
    result = verifier.verdict(policies.registered(KEY), content_class, source, first, wav(5.0),
                              {"audio_s": max(1.0, len(source) / 14), "token_limited": False},
                              {"inside": False, "context_text": context, "corroborate": corroborate})
    return result, len(calls)


class ContentVerdictTests(unittest.TestCase):
    def check(self, source, first, second, disposition, reasons, **options):
        result, _ = judge(source, first, second, **options)
        self.assertEqual((result["disposition"], result["reasons"]), (disposition, reasons), (first, second))
        self.assertEqual(result["passed"], disposition == "accept")
        return result

    def test_equivalent_readings_are_accepted_after_both_readings(self):
        result, calls = judge(SOURCE, SOURCE.replace("1914", "nineteen fourteen"))
        self.assertTrue(result["passed"])
        self.assertEqual(calls, 1)
        self.assertEqual(result["checks"]["content"]["normalization"], "spoken-equivalence-v2")

    def test_each_single_missing_word_is_rejected_wherever_it_is(self):
        words = SOURCE.split()
        for index, word in enumerate(words):
            heard = " ".join(words[:index] + words[index + 1:])
            result, _ = judge(SOURCE, heard)
            self.assertEqual((result["disposition"], result["reasons"]), ("reject", ["words-missing"]), word)

    def test_material_differences_reject(self):
        for old, new, reason in (("1914", "1940", "number-wrong"), ("old", "cold", "word-wrong"),
                                 ("trimmed the lamp", "trimmed the lamp the lamp", "words-repeated"),
                                 ("the storm", "the Sotu storm", "words-added")):
            heard = SOURCE.replace(old, new)
            self.check(SOURCE, heard, heard, "reject", [reason])

    def test_a_long_run_rejects_without_a_second_reading(self):
        result, calls = judge(SOURCE, "The keeper climbed the old stair in 1914 before the storm arrived.")
        self.assertEqual((result["disposition"], result["reasons"], calls), ("reject", ["words-missing"], 0))

    def test_an_empty_or_unusable_transcript_rejects(self):
        self.assertEqual(judge(SOURCE, "")[0]["reasons"], ["words-missing"])
        self.assertEqual(judge(SOURCE, "word " * 2100)[0]["reasons"], ["unscorable"])

    def test_the_second_reading_never_clears_the_first(self):
        # Owner listening, Phase 5D clip 6: the extra word was real and the second reading had left it out.
        for old, new in (("in 1914", "in Sotu 1914"), ("old stair", "stair"), ("1914", "1940"), ("old", "cold")):
            self.check(SOURCE, SOURCE.replace(old, new), SOURCE, "review", ["readings-disagree"])

    def test_a_first_or_last_word_missing_only_with_context_rejects(self):
        context = "It had rained since noon."
        self.check(SOURCE, SOURCE, context + " Keeper" + SOURCE[10:], "reject", ["words-missing"], context=context)
        self.check(SOURCE, SOURCE, SOURCE.replace(" arrived.", "."), "reject", ["words-missing"])
        self.check(SOURCE, SOURCE, SOURCE.replace("the lamp", "the lamp the lamp"), "review", ["readings-disagree"])
        result = self.check(SOURCE, SOURCE, SOURCE.replace("old ", ""), "accept", [])
        self.assertEqual(result["checks"]["content"]["second"]["differences"][0]["expected"], "old")

    def test_uncertain_differences_go_to_review(self):
        heard = NAMED.replace("Khosrow", "Benjamin")
        self.check(NAMED, heard, heard, "review", ["name-uncertain"])
        heard = SOURCE.replace("climbed", "climb").replace("arrived", "arrives")
        self.assertEqual(judge(SOURCE, heard)[0]["disposition"], "reject")  # "arrives" is not only an ending less
        heard = SOURCE.replace("climbed", "climb")
        self.check(SOURCE, heard, heard, "review", ["word-ending"])

    def test_an_unspoken_reference_mark_goes_to_review_and_a_real_number_rejects(self):
        self.check("He left the city.12 Then he returned.", "He left the city. Then he returned.", None,
                   "review", ["reference-mark-missing"])
        self.check("He had 12 men. Then he returned.", "He had men. Then he returned.", None,
                   "reject", ["words-missing"])

    def test_harmless_differences_are_recorded_and_accepted(self):
        for source, heard in ((NAMED, NAMED.replace("Khosrow", "Khusro")), (SOURCE, SOURCE + " Thank you."),
                              (SOURCE, SOURCE.replace("storm", "storm,"))):
            result = self.check(source, heard, heard, "accept", [])
        result = self.check(NAMED, NAMED.replace("Khosrow", "Khusro"), None, "accept", [])
        self.assertEqual([row["kind"] for row in result["checks"]["content"]["set_aside"]], ["variant"])
        self.check(SOURCE + " Thank you.", SOURCE, None, "reject", ["words-missing"])

    def test_structured_text_is_checked_by_the_same_rules(self):
        source = "Bells, 30, 37–39\nCliffs, 44, 51–53\nDunes, 4,000"
        heard = "Bells 30 37 to 39 cliffs 44 51 to 53 dunes 4 thousand"
        self.check(source, heard, heard, "accept", [], content_class="structured")
        wrong = heard.replace("44", "45")
        self.check(source, wrong, wrong, "reject", ["number-wrong"], content_class="structured")

    def test_duration_and_silence_still_reject_first(self):
        result = verifier.verdict(policies.registered(KEY), "prose", SOURCE, SOURCE, wav(0.5),
                                  {"audio_s": 0.5, "token_limited": True},
                                  {"inside": False, "context_text": "", "corroborate": self.fail})
        self.assertEqual((result["disposition"], result["reasons"]), ("reject", ["duration-short", "token-limit"]))

    def test_missing_context_or_corroboration_is_an_error_not_a_verdict(self):
        for edges in (None, {"inside": False}, {"inside": False, "context_text": "", "corroborate": lambda: None}):
            with self.assertRaises(SynthesisError):
                content.content_verdict({"max_run_words": 3}, SOURCE, SOURCE, edges)


class ContentPolicyTests(unittest.TestCase):
    def test_policies_differ_from_their_predecessors_only_in_verification(self):
        for name in ("spoken-v1", "spoken-notes-v1", "spoken-v2", "spoken-notes-v2"):
            old, new = (policies.registered(f"mlx-b8d4-{name}-r{n}") for n in (1, 2))
            self.assertEqual({k: v for k, v in old.items() if k not in ("verification", "revision")},
                             {k: v for k, v in new.items() if k not in ("verification", "revision")})
            self.assertEqual(new["verification"]["name"], "risk-v3")
            self.assertEqual({k: old["verification"][k] for k in policies.VERIFICATION_KEYS},
                             {k: new["verification"][k] for k in policies.VERIFICATION_KEYS})

    def test_invalid_content_rules_are_refused(self):
        for change in (lambda p: p["verification"]["content"].update(pad_s=0),
                       lambda p: p["verification"]["content"].update(extra=1),
                       lambda p: p["verification"].update(edges={}),
                       lambda p: p["presentation"].update(name="pause-v1")):
            policy = policies.registered(KEY)
            change(policy)
            with self.assertRaises(SynthesisError):
                policies.checked_policy(policy)


class ContentContractTests(unittest.TestCase):
    def test_risk_v3_has_its_own_contract_and_refuses_batches(self):
        policy = policies.registered(KEY)
        self.assertEqual(narrator_n5.contract_schema(policy), contracts.CONTENT_SCHEMA)
        self.assertEqual(narrator_n5.contract_schema(policies.registered("mlx-b8d4-spoken-v1-r1")), contracts.SCHEMA)
        with self.assertRaisesRegex(SynthesisError, "serial"):
            narrator_n5.contract_schema(policy, 3)

    def test_the_contract_covers_every_module_that_decides(self):
        value = contracts.checked(build(PACKAGE, schema=contracts.CONTENT_SCHEMA))
        bound = value["verification"]["bindings"]
        for name in ("narrator_content.py", "narrator_equivalence.py", "narrator_lexicon.py"):
            self.assertIn(contracts.WHOLE, bound[name])
            self.assertNotIn(name, build(PACKAGE)["verification"]["bindings"])
        self.assertIn("content_result", bound["narrator_verifier.py"])


class ContentRunTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.policy = policies.registered(KEY)
        self.contract = build(PACKAGE, schema=contracts.CONTENT_SCHEMA)
        self.plan = book([SOURCE], PLANNER_V2)

    def run_job(self, change, contract=None, **options):
        renderer = FakeRenderer()
        original = renderer.attempt

        def attempt(spoken, route):
            raw, render = original(spoken, route)
            renderer.transcripts[sha(raw)] = change(spoken, route["attempt"])
            return raw, render
        renderer.attempt = attempt
        contract = contract or self.contract
        identity = contracts.identity(contract)
        result = narrator_n5.run_policy_job(
            self.root, self.plan, "c" * 64, identity, self.policy, renderer, ProbeVerifier(renderer), max_new=8,
            context=fixture_context(adapter=identity), contract=contract, **options)
        return result, renderer

    def test_a_rejected_piece_is_regenerated_within_the_bound_and_then_reviewed(self):
        result, renderer = self.run_job(lambda text, attempt: text.replace("old ", "") if attempt < 1 else text)
        self.assertEqual((result["state"], len(renderer.calls)), ("research_complete", 2))
        self.assertEqual(result["rejection_reasons"], {"words-missing": 1})

    def test_retries_stay_bounded(self):
        result, renderer = self.run_job(lambda text, attempt: text.replace("old ", ""))
        self.assertEqual(result["state"], "needs_review")
        self.assertEqual(len(renderer.calls), policies.round_size(self.policy, "prose"))

    def test_an_uncertain_piece_goes_to_review_without_regeneration(self):
        result, renderer = self.run_job(lambda text, attempt: text.replace("climbed", "climb"))
        self.assertEqual((result["state"], len(renderer.calls)), ("needs_review", 1))
        self.assertEqual(result["rejection_reasons"], {"word-ending": 1})

    def test_a_contract_that_omits_the_content_checks_is_refused(self):
        with self.assertRaisesRegex(SynthesisError, "does not cover"):
            self.run_job(lambda text, attempt: text, contract=build(PACKAGE))
        self.policy = policies.registered("mlx-b8d4-spoken-v1-r1")
        with self.assertRaisesRegex(SynthesisError, "does not cover"):
            self.run_job(lambda text, attempt: text)

    def test_batches_are_refused_before_rendering(self):
        with self.assertRaises(SynthesisError):
            self.run_job(lambda text, attempt: text, batch_size=3)
        self.assertFalse((self.root / jobs.STORE).exists())

    def test_the_saved_verdict_carries_both_readings(self):
        result, _ = self.run_job(lambda text, attempt: text)
        directory = self.root / jobs.STORE / result["job_id"]
        record = json.loads(next(directory.glob("000000.l*.json")).read_bytes())
        evidence = record["verification"]["checks"]["content"]
        self.assertEqual(evidence["second"]["context"], "silence")
        self.assertTrue(evidence["second"]["transcript"])


class ProbeVerifier(FakeVerifier):
    """Returns the transcript of the piece for the piece itself and for its padded second reading."""
    last = None

    def transcribe(self, path):
        self.count += 1
        self.last = self.renderer.transcripts.get(sha(Path(path).read_bytes()), self.last)
        return self.last


if __name__ == "__main__":
    unittest.main()
