import unittest

from tests import test_narrator_fidelity_regressions as regressions, test_narrator_risk_v3 as v3
from tests.test_narrator_contract import PACKAGE, build
from transcriber import narrator_content_v4 as content, narrator_contract as contracts, narrator_n5
from transcriber import narrator_policy as policies
from transcriber.narrator_equivalence_v3 import compare
from transcriber.narrator_homophones import ARTICLE_JOINS, PAIRS
from transcriber.narrator_synthesis import SynthesisError


KEY = "mlx-b8d4-spoken-v1-r3"
RULES = policies.registered(KEY)["verification"]


def judge(expected, first, second=None, context="", inside=False):
    return content.content_verdict(RULES, expected, first, {
        "inside": inside, "context_text": context,
        "corroborate": lambda: {"transcript": first if second is None else second, "context": "silence"}})


def kinds(expected, heard):
    return [row["kind"] for row in compare(expected, heard)["edits"]]


class HomophoneTests(unittest.TestCase):
    def test_exact_homophones_are_recorded_and_accepted(self):
        for expected, heard in (("The profits of the mine were small.", "The prophets of the mine were small."),
                                ("Ink, recipes for old paper.", "Inc, recipes for old paper."),
                                ("Wagons, hire of, in spring.", "Wagons, higher of, in spring."),
                                ("The roads were closed.", "The Rhodes were closed."),
                                ("He is alone supposed to pay.", "He is a loan supposed to pay."),
                                ("She heard the cock's crow.", "She heard the cox crow.")):
            with self.subTest(expected=expected):
                self.assertEqual(kinds(expected, heard), ["homophone"])
                disposition, _, evidence = judge(expected, heard)
                self.assertEqual((disposition, evidence["set_aside"][0]["kind"]), ("accept", "homophone"))

    def test_similar_words_are_not_homophones(self):
        for expected, heard in (("The men were there.", "The man were there."), ("They were late.", "They where late."),
                                ("It was more then.", "It was more than."), ("They accept the gift.", "They except the gift."),
                                ("It will affect us.", "It will effect us."), ("On either side.", "On ether side."),
                                ("He put it in the box.", "He put it on the box.")):
            with self.subTest(expected=expected):
                self.assertNotEqual(judge(expected, heard)[0], "accept")

    def test_numbers_negations_and_words_with_two_pronunciations_are_never_excused(self):
        for expected, heard in (("He waited for men.", "He waited four men."), ("They won the day.", "They one the day."),
                                ("He went to bed.", "He went two bed."), ("They know better men.", "They no better men."),
                                ("He did not go home.", "He did knot go home."), ("He read it aloud.", "He red it aloud."),
                                ("They led the way.", "They lead the way.")):
            with self.subTest(expected=expected):
                self.assertNotEqual(judge(expected, heard)[0], "accept")
        words = {word for pair in PAIRS | ARTICLE_JOINS for word in pair.split("/")}
        self.assertFalse(words & {"for", "four", "to", "two", "too", "one", "won", "eight", "ate", "no", "know", "not", "knot",
                                  "nor", "none", "nun", "read", "red", "lead", "led", "bow", "tear"})

    def test_a_homophone_beside_another_difference_is_not_excused(self):
        # Two neighbouring changes are a garbled place, not a spelling choice.
        self.assertNotEqual(judge("The profits fell that year.", "The prophets bell that year.")[0], "accept")


class JoinedNumberTests(unittest.TestCase):
    def test_a_token_that_can_only_be_the_printed_numbers_is_set_aside(self):
        for expected, heard in (("Verses, 2, 14. Nails.", "Verses, 2:14. Nails."),
                                ("Salt, 1261, 1266. Nails.", "Salt, 1261,1266. Nails.")):
            with self.subTest(expected=expected):
                self.assertEqual(judge(expected, heard)[0], "accept")

    def test_a_token_that_could_be_one_number_needs_the_other_reading(self):
        for expected, heard in (("Glassworks, 328, 336. Salt.", "Glassworks, 328,336. Salt."),
                                ("Mortar, 13, 135, 140. Joinery.", "Mortar, 13.135.140. Joinery."),
                                ("Wagons, hire of, 62, 68. Nails.", "Wagons, hire of, 62.68. Nails.")):
            with self.subTest(expected=expected):
                self.assertEqual(judge(expected, heard, expected)[0], "accept")
                disposition, reasons, evidence = judge(expected, heard)
                self.assertEqual((disposition, reasons), ("review", ["number-format-uncertain"]))
                self.assertFalse(evidence["number_formats"][0]["certain"])

    def test_different_quantities_stay_wrong(self):
        for expected, heard in (("Glassworks, 328, 336. Salt.", "Glassworks, 328,363. Salt."),
                                ("Glassworks, 328, 336. Salt.", "Glassworks, 336,328. Salt."),
                                ("Glassworks, 328, 336. Salt.", "Glassworks, 328336. Salt."),
                                ("It cost 328,336 pounds.", "It cost 328, 336 pounds."),
                                ("It cost 1,500 pounds.", "It cost 1.500 pounds."), ("A 62.68 share.", "A 62, 68 share."),
                                ("Salt, 100, 50. Nails.", "Salt, 100,050. Nails.")):
            with self.subTest(expected=expected, heard=heard):
                self.assertNotEqual(judge(expected, heard)[0], "accept")

    def test_numbers_with_words_between_them_are_not_joined(self):
        self.assertNotEqual(judge("He sold 12 and 14 more.", "He sold 12.14 more.")[0], "accept")


class ConfirmationTests(unittest.TestCase):
    def test_a_neighbouring_difference_confirms_nothing(self):
        # Development case: "these" for "this" in one reading confirmed "men" for "man" in the other under risk-v3.
        expected = "It was told to this man at noon."
        first, second = "It was told to this men at noon.", "It was told to these man at noon."
        self.assertEqual(judge(expected, first, second)[:2], ("review", ["readings-disagree"]))
        self.assertEqual(v3.content.content_verdict(
            policies.registered("mlx-b8d4-spoken-v1-r2")["verification"], expected, first,
            {"inside": False, "context_text": "", "corroborate": lambda: {"transcript": second}})[0], "reject")

    def test_unrelated_extra_words_do_not_confirm_a_missing_one(self):
        expected = "She closed the heavy door at night."
        self.assertEqual(judge(expected, "She closed the door at night.", "She closed the heavy old door at night.")[:2],
                         ("review", ["readings-disagree"]))

    def test_the_same_defect_is_confirmed_however_it_is_written(self):
        expected = "The keeper climbed the old stair at dawn."
        for first, second in (("The keeper climbed the stair at dawn.", "The keeper climbed the stair at dawn."),
                              ("The keeper climbed the cold stair at dawn.", "The keeper climbed the stair at dawn."),
                              ("The keeper climbed the old old stair at dawn.", "The keeper climbed the old old stair at dawn."),
                              ("The keeper climbed the old dusty stair at dawn.", "The keeper climbed the old dusty stair at dawn.")):
            with self.subTest(first=first):
                self.assertEqual(judge(expected, first, second)[0], "reject")

    def test_an_unconfirmed_difference_is_reviewed_never_accepted(self):
        expected = "The keeper climbed the old stair at dawn."
        for first in ("The keeper climbed the stair at dawn.", "The keeper climbed the old old stair at dawn.",
                      "The keeper climbed the old chair at dawn."):
            self.assertEqual(judge(expected, first, expected)[:2], ("review", ["readings-disagree"]))


class RegressionTests(unittest.TestCase):
    def test_the_seven_original_examples_and_the_confirmed_faults_stay_flagged(self):
        for segment, context, expected, first, second, _, fault in regressions.ORIGINAL_SEVEN:
            with self.subTest(segment=segment):
                disposition, reasons, evidence = judge(expected, first, second, context, inside=True)
                self.assertNotEqual(disposition, "accept", reasons)
                self.assertTrue(any(fault in row["expected"] for row in evidence["differences"]))
        for clip, expected, first, second, _ in regressions.CONFIRMED_BY_EAR:
            for reading in (second,) if second is not None else (first, expected):
                with self.subTest(clip=clip):
                    self.assertNotEqual(judge(expected, first, reading)[0], "accept")


class PolicyTests(unittest.TestCase):
    def test_policies_differ_from_risk_v3_only_in_the_named_verification(self):
        for name in ("spoken-v1", "spoken-notes-v1", "spoken-v2", "spoken-notes-v2"):
            old, new = (policies.registered(f"mlx-b8d4-{name}-r{n}") for n in (2, 3))
            self.assertEqual((old["verification"].pop("name"), new["verification"].pop("name")), ("risk-v3", "risk-v4"))
            self.assertEqual((old.pop("revision"), new.pop("revision")), (2, 3))
            self.assertEqual(old, new)

    def test_each_word_by_word_policy_has_its_own_contract(self):
        self.assertEqual(narrator_n5.contract_schema(policies.registered(KEY)), contracts.CONTENT_SCHEMA_V5)
        with self.assertRaisesRegex(SynthesisError, "serial"):
            narrator_n5.contract_schema(policies.registered(KEY), 3)
        new, old = (contracts.checked(build(PACKAGE, schema=s))["verification"]["bindings"]
                    for s in (contracts.CONTENT_SCHEMA_V5, contracts.CONTENT_SCHEMA))
        self.assertEqual(set(new) - set(old), {"narrator_content_v4.py", "narrator_equivalence_v3.py", "narrator_homophones.py"})
        self.assertEqual({name: new[name] for name in old}, old)


class RunTests(v3.ContentRunTests):
    """The risk-v3 job tests (bounded retries, review without regeneration, contract and batch refusals) for risk-v4."""

    def setUp(self):
        super().setUp()
        self.policy = policies.registered(KEY)
        self.contract = build(PACKAGE, schema=contracts.CONTENT_SCHEMA_V5)

    def test_a_risk_v3_contract_is_refused(self):
        with self.assertRaisesRegex(SynthesisError, "does not cover"):
            self.run_job(lambda text, attempt: text, contract=build(PACKAGE, schema=contracts.CONTENT_SCHEMA))





if __name__ == "__main__":
    unittest.main()
