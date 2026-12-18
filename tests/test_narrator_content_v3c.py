from pathlib import Path
import unittest

from tests.test_narrator_n5 import wav
from tests.test_narrator_risk_v3 import KEY, NAMED, SOURCE
from transcriber import narrator_content as v1, narrator_content_v3c as v3c, narrator_contract as contracts
from transcriber import narrator_policy as policies, narrator_verifier as verifier
from transcriber.narrator_synthesis import SynthesisError


NEW_MODULES = ("narrator_equivalence_v3", "narrator_content_v3c", "narrator_replay")


def judge(module, source, first, second=None, context="", audio_s=None, token_limited=False, raw=None):
    calls = []

    def corroborate():
        calls.append(1)
        return {"transcript": first if second is None else second, "context": "silence"}
    policy = policies.registered(KEY)
    render = {"audio_s": audio_s or max(1.0, len(source) / 14), "token_limited": token_limited}
    edges = {"inside": False, "context_text": context, "corroborate": corroborate}
    if module is v3c:
        result = v3c.verdict(v3c.derived_policy(policy), "prose", source, first, raw or wav(5.0), render, edges)
    else:
        result = verifier.verdict(policy, "prose", source, first, raw or wav(5.0), render, edges)
    return result, len(calls)


class CorroborationTests(unittest.TestCase):
    def check(self, source, first, second, old, new, **options):
        """risk-v3's verdict, then risk-v3c's, as (disposition, reasons)."""
        for module, expected in ((v1, old), (v3c, new)):
            result, _ = judge(module, source, first, second, **options)
            self.assertEqual((result["disposition"], result["reasons"]), expected, (module.__name__, first, second))
            self.assertEqual(result["passed"], expected[0] == "accept")
        return result

    def test_an_adjacent_difference_is_not_the_same_defect(self):
        # risk-v3's near() counts spans that only touch: "cold" for "old" is "confirmed" by a missing "stair".
        self.check(SOURCE, SOURCE.replace("old", "cold"), SOURCE.replace("old stair", "old"),
                   ("reject", ["word-wrong"]), ("review", ["readings-disagree"]))
        # An added word is "confirmed" by the next word heard differently.
        self.check(SOURCE, SOURCE.replace("the storm", "the Sotu storm"), SOURCE.replace("storm", "store"),
                   ("reject", ["words-added"]), ("review", ["readings-disagree"]))

    def test_a_different_finding_at_the_same_words_is_not_the_same_defect(self):
        # Another wrong word, a missing word and a wrong word, and another added word.
        self.check(SOURCE, SOURCE.replace("old", "cold"), SOURCE.replace("old", "bold"),
                   ("reject", ["word-wrong"]), ("review", ["readings-disagree"]))
        self.check(SOURCE, SOURCE.replace("old ", ""), SOURCE.replace("old", "cold"),
                   ("reject", ["words-missing"]), ("review", ["readings-disagree"]))
        self.check(SOURCE, SOURCE.replace("the storm", "the Sotu storm"), SOURCE.replace("the storm", "the Varo storm"),
                   ("reject", ["words-added"]), ("review", ["readings-disagree"]))
        self.check(NAMED, NAMED.replace("Khosrow", "Benjamin"), NAMED.replace("Khosrow", "Gregory"),
                   ("review", ["name-uncertain"]), ("review", ["readings-disagree"]))

    def test_the_same_defect_is_still_confirmed(self):
        for old, new, reason in (("1914", "1940", "number-wrong"), ("old", "cold", "word-wrong"),
                                 ("trimmed the lamp", "trimmed the lamp the lamp", "words-repeated"),
                                 ("the storm", "the Sotu storm", "words-added"), ("old ", "", "words-missing")):
            heard = SOURCE.replace(old, new)
            self.check(SOURCE, heard, heard, ("reject", [reason]), ("reject", [reason]))
        # One missing word confirmed by a longer gap over it, and one wrong word heard in another spelling.
        self.check(SOURCE, SOURCE.replace("old ", ""), SOURCE.replace("the old ", ""),
                   ("reject", ["words-missing"]), ("reject", ["words-missing"]))
        self.check(SOURCE, SOURCE.replace("lamp", "lamb"), SOURCE.replace("lamp", "Lamb"),
                   ("reject", ["word-wrong"]), ("reject", ["word-wrong"]))

    def test_partial_omission_does_not_claim_full_corroboration(self):
        source = "The keeper climbed the old stair before the storm arrived."
        first = source.replace("old stair", "")
        second = source.replace("old ", "")
        result, _ = judge(v3c, source, first, second)
        self.assertEqual(result["disposition"], "reject")
        self.assertEqual(set(result["reasons"]), {"words-missing", "readings-disagree"})
        row = result["checks"]["content"]["differences"][0]
        self.assertIsNone(row["corroborated_by"])
        self.assertEqual(row["corroborated_spans"], [{"reading_index": 0, "start": row["start"], "end": row["start"] + 1}])
        self.assertEqual(row["uncorroborated_spans"], [{"start": row["start"] + 1, "end": row["end"]}])

    def test_second_reading_partial_overlap_preserves_unconfirmed_positions(self):
        first = {"kind": "missing", "start": 4, "end": 6}
        second = {"kind": "missing", "start": 5, "end": 8}
        self.assertFalse(v3c.same_defect(first, second))
        self.assertEqual(v3c.missing_spans(first, [second]),
                         ([{"reading_index": 0, "start": 5, "end": 6}], [{"start": 4, "end": 5}]))
        self.assertEqual(v3c.missing_spans(second, [first]),
                         ([{"reading_index": 0, "start": 5, "end": 6}], [{"start": 6, "end": 8}]))

    def test_one_heard_word_described_two_ways_is_one_defect(self):
        # Passage 496: one reading adds "Fielgen" after "17", the other hears "17" as "Fielgen".
        source = "On the 17 day he left."
        first, second = "On the 17 Fielgen day he left.", "On the Fielgen day he left."
        self.check(source, first, second, ("reject", ["words-added"]), ("reject", ["words-added"]))

    def test_a_second_reading_difference_beside_an_unrelated_one_is_judged(self):
        # risk-v3 skipped every second-reading difference "near" a first-reading one, so a last word missing in the
        # second reading beside a dropped ending decided nothing.
        source = "Then the soldiers crossed slowly."
        self.check(source, source.replace("crossed", "cross"), "Then the soldiers cross.",
                   ("review", ["word-ending"]), ("reject", ["word-ending", "words-missing"]))

    def test_risk_v3_semantics_are_kept(self):
        for old, new in (("in 1914", "in Sotu 1914"), ("old stair", "stair"), ("1914", "1940"), ("old", "cold")):
            self.check(SOURCE, SOURCE.replace(old, new), SOURCE, ("review", ["readings-disagree"]),
                       ("review", ["readings-disagree"]))
        context = "It had rained since noon."
        self.check(SOURCE, SOURCE, context + " Keeper" + SOURCE[10:], ("reject", ["words-missing"]),
                   ("reject", ["words-missing"]), context=context)
        self.check(SOURCE, SOURCE, SOURCE.replace("the lamp", "the lamp the lamp"), ("review", ["readings-disagree"]),
                   ("review", ["readings-disagree"]))
        self.check(SOURCE, SOURCE, SOURCE.replace("old ", ""), ("accept", []), ("accept", []))
        heard = SOURCE.replace("climbed", "climb")
        self.check(SOURCE, heard, heard, ("review", ["word-ending"]), ("review", ["word-ending"]))
        self.check("He left the city.12 Then he returned.", "He left the city. Then he returned.", None,
                   ("review", ["reference-mark-missing"]), ("review", ["reference-mark-missing"]))
        self.check("He had 12 men. Then he returned.", "He had men. Then he returned.", None,
                   ("reject", ["words-missing"]), ("reject", ["words-missing"]))
        for source, heard in ((NAMED, NAMED.replace("Khosrow", "Khusro")), (SOURCE, SOURCE + " Thank you.")):
            self.check(source, heard, heard, ("accept", []), ("accept", []))
        self.check(SOURCE + " Thank you.", SOURCE, None, ("reject", ["words-missing"]), ("reject", ["words-missing"]))
        self.assertEqual(judge(v3c, SOURCE, "")[0]["reasons"], ["words-missing"])
        self.assertEqual(judge(v3c, SOURCE, "word " * 2100)[0]["reasons"], ["unscorable"])

    def test_a_long_run_rejects_without_a_second_reading(self):
        result, calls = judge(v3c, SOURCE, "The keeper climbed the old stair in 1914 before the storm arrived.")
        self.assertEqual((result["disposition"], result["reasons"], calls), ("reject", ["words-missing"], 0))

    def test_spelling_variants_pass_and_negative_controls_do_not(self):
        source = "Oh, the keeper fulfilled his task in tranquillity, for nought."
        heard = "O the keeper fulfilled his task in tranquility, for naught."
        self.check(source, heard, heard, ("reject", ["word-wrong"]), ("accept", []))
        for old, new in (("residence", "residents"), ("fishermen", "fisherman"), ("assistants", "assistance"),
                         ("allusion", "illusion")):
            text = f"He spoke of the {old} at length."
            wrong = text.replace(old, new)
            self.assertEqual(judge(v3c, text, wrong, wrong)[0]["disposition"], "reject", old)
        gibberish = "Ka lo vimba tren oss keeper ulda mantra fesk lorran."
        self.assertEqual(judge(v3c, SOURCE, gibberish, gibberish)[0]["disposition"], "reject")

    def test_identity_and_evidence(self):
        result, _ = judge(v3c, SOURCE, SOURCE)
        evidence = result["checks"]["content"]
        self.assertEqual((result["policy"], evidence["normalization"], evidence["corroboration"], v3c.BASE),
                         ("risk-v3c", "spoken-equivalence-v3", "same-defect-v1", "risk-v3"))
        heard = SOURCE.replace("old", "cold")
        result, _ = judge(v3c, SOURCE, heard, heard)
        self.assertEqual(result["checks"]["content"]["differences"][0]["corroborated_by"], 0)

    def test_checks_before_the_words_match_the_production_verifier(self):
        policy = policies.registered(KEY)
        for audio_s, token_limited, raw in ((0.5, True, wav(0.5)), (60.0, False, wav(5.0)), (500.0, False, wav(5.0)),
                                            (None, False, wav(5.0))):
            old, _ = judge(v1, SOURCE, SOURCE, audio_s=audio_s, token_limited=token_limited, raw=raw)
            new, _ = judge(v3c, SOURCE, SOURCE, audio_s=audio_s, token_limited=token_limited, raw=raw)
            self.assertEqual((old["reasons"], old["disposition"]), (new["reasons"], new["disposition"]))
            for key in ("duration_ratio", "silence"):
                self.assertEqual(old["checks"][key], new["checks"][key])
        with self.assertRaises(SynthesisError):
            v3c.verdict(policy, "prose", SOURCE, SOURCE, wav(5.0), {"audio_s": 5.0}, None)
        with self.assertRaises(SynthesisError):
            v3c.derived_policy(policies.registered("mlx-b8d4-spoken-v1-r1"))
        for edges in (None, {"inside": False}, {"inside": False, "context_text": "", "corroborate": lambda: None}):
            with self.assertRaises(SynthesisError):
                v3c.content_verdict({"max_run_words": 3}, SOURCE, SOURCE, edges)


class ScopeTests(unittest.TestCase):
    def test_no_policy_or_component_names_the_new_verifier(self):
        self.assertNotIn("risk-v3c", policies.COMPONENTS["verification"])
        self.assertNotIn("risk-v3c", policies.IMPLEMENTED["verification"])
        for key in policies.REGISTRY:
            self.assertNotEqual(policies.registered(key)["verification"]["name"], "risk-v3c", key)

    def test_no_bound_module_reads_the_new_modules(self):
        """The new modules change no job's contract: none is bound and no bound module imports one."""
        directory = Path(contracts.__file__).resolve().parent
        for schema in contracts.SCHEMAS:
            for table in contracts.tables(schema):
                for name in table:
                    self.assertNotIn(name[:-3], NEW_MODULES)
                    text = (directory / name).read_text(encoding="utf-8")
                    for module in NEW_MODULES:
                        self.assertNotIn(module, text, name)


if __name__ == "__main__":
    unittest.main()
