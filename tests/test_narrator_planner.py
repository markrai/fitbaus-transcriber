import contextlib
import io
import json
from pathlib import Path
import random
import tempfile
import unittest

from tests.test_narrator_n5 import FakeRenderer, FakeVerifier, fixture_context
from transcriber import narrator_n5, narrator_planner as planner, narrator_policy as policies
from transcriber import narrator_synthesis as synthesis
from transcriber.narrator_source import manifest, section
from transcriber.narrator_synthesis import SynthesisError, create_plan, review_template, verify_plan


CORPUS = Path(__file__).resolve().parent / "fixtures" / "narrator_planner_eval.json"


def source_of(texts):
    return manifest(b"private source", "epub", "Fixture", "Author", [
        section(i, {"spine_index": i, "member": f"{i}.xhtml", "linear": True}, text, {})
        for i, text in enumerate(texts)], extraction={"engine": "fixture"})


def reviewed(source):
    review = review_template(source)
    for item in review["sections"]:
        item.update(decision="include", reason="fixture")
    return review


def plan_of(texts, name=synthesis.POLICY):
    source = source_of(texts)
    review = reviewed(source)
    return source, review, create_plan(source, review, name)


def starts(text):
    return [text[a:a + 12] for a, _, _ in planner.plan_section(text)]


class PlannerV1CompatibilityTests(unittest.TestCase):
    def test_planner_v1_output_is_unchanged(self):
        from tests.test_narrator_n5 import book
        texts = ["The tide rose over the harbour wall. " * 40
                 + "He waited (ca. 250 BCE) for the boats.\n\nShe left. " * 9,
                 "Index\n\nAlpha 12\n\nBeta 14\n\n" + "word " * 400, "A short closing note."]
        plan = book(texts)
        self.assertEqual(plan["plan_sha256"], "89f407939682544ac6531bd7063917ec84e6a6f4bd0af5d9c10452f609c13c7c")
        self.assertEqual((plan["schema"], plan["policy"]), (synthesis.PLAN_SCHEMA, synthesis.POLICY))
        self.assertTrue(all("start_boundary" not in segment for segment in plan["segments"]))

    def test_routes_accept_only_the_planners_they_opt_into(self):
        source, review, v2 = plan_of(["The tide rose. " * 80])
        self.assertEqual((v2["schema"], v2["policy"]), (synthesis.PLAN_SCHEMA, synthesis.POLICY))
        source, review, v2 = plan_of(["The tide rose. " * 80], synthesis.PLANNER_V2)
        self.assertEqual((v2["schema"], v2["policy"]), (synthesis.PLAN_SCHEMA_V2, synthesis.PLANNER_V2))
        with self.assertRaises(SynthesisError):
            verify_plan(source, review, v2)
        self.assertEqual(verify_plan(source, review, v2, synthesis.PLANNERS), v2)
        forged = {**v2, "policy": synthesis.POLICY}
        with self.assertRaises(SynthesisError):
            verify_plan(source, review, forged, synthesis.PLANNERS)
        with self.assertRaises(SynthesisError):
            verify_plan(source, review, {**v2, "policy": "sentence-chunks-v9"}, synthesis.PLANNERS)
        with self.assertRaises(SynthesisError):
            create_plan(source, review, "sentence-chunks-v9")

    def test_cli_selects_the_planner_explicitly(self):
        source, review, _ = plan_of(["The tide rose. " * 80])
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / name for name in ("source.json", "review.json")]
            for path, value in zip(paths, (source, review)):
                path.write_text(json.dumps(value), encoding="utf-8")
            for name in (synthesis.POLICY, synthesis.PLANNER_V2):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(synthesis.main([str(paths[0]), "--review", str(paths[1]),
                                                     "--planner", name]), 0)
                self.assertEqual(json.loads(out.getvalue())["policy"], name)


class SentenceBoundaryTests(unittest.TestCase):
    def assertStarts(self, text, expected):
        found = sorted(planner.sentence_starts(text))
        self.assertEqual([text[p:p + len(word)] for p, word in zip(found, expected)], expected)
        self.assertEqual(len(found), len(expected), [text[p:p + 15] for p in found])

    def test_abbreviation_and_date_pseudo_boundaries_are_not_sentence_ends(self):
        self.assertStarts("Under Hormezd IV (r. 579–590). Tiberios brought him to the city.", ["Tiberios"])
        self.assertStarts("Gregory of Nazianzos (d. 390) had maintained that war was a remedy.", [])
        self.assertStarts("Epiphanios of Salamis (ca. 315–403) wrote at length. Others followed.", ["Others"])
        self.assertStarts("See pp. 12–14 and vol. 3. Then compare fig. 2 with Mr. Hale's notes.", ["Then"])

    def test_initials_decimals_and_dotted_abbreviations(self):
        self.assertStarts("T. S. Eliot read 3.5 pages of the U.S. report, e.g. the appendix. Nobody else did.",
                          ["Nobody"])
        self.assertStarts("It ended in 632 A.D. The news travelled slowly.", ["The news"])
        self.assertStarts("It ended in 632 A.D. and the news travelled slowly.", [])

    def test_quotations_dialogue_and_ellipses(self):
        self.assertStarts("“Where?” she asked. “Home,” he said. ‘Fine.’ Then silence.", ["“Home", "‘Fine", "Then"])
        self.assertStarts("He paused... then went on. Wait… Nothing happened.", ["Wait", "Nothing"])
        self.assertStarts("The ship left. (A map follows.) The port was empty.", ["(A map", "The port"])

    def test_paragraphs_are_always_boundaries(self):
        self.assertStarts("Index\n\nAbbots, 44\n\nBells, 203", ["Abbots", "Bells"])


class SectionPlanTests(unittest.TestCase):
    def check(self, text):
        spans = planner.plan_section(text)
        self.assertEqual("".join(text[a:b] for a, b, _ in spans), text)
        self.assertTrue(all(0 < b - a <= synthesis.MAX_SEGMENT_CHARS and text[a:b].strip() for a, b, _ in spans))
        self.assertEqual(spans[0][2], "section")
        self.assertTrue(all(kind in planner.START_KINDS for _, _, kind in spans))
        self.assertEqual(spans, planner.plan_section(text))
        return spans

    def test_v2_never_starts_a_segment_inside_a_sentence_that_fits(self):
        text = ("A" + "b" * 340 + ". " + "The ship would have sought a path to the master of the throne, " * 9
                + "and sailed. It is probably right.")
        v1 = [(a, b) for a, b, _ in synthesis.chunks(text)]
        self.assertTrue(any(not text[a - 2:a].startswith(".") for a, _ in v1[1:]))
        spans = self.check(text)
        self.assertTrue(all(kind == "sentence" for _, _, kind in spans[1:]))

    def test_long_sentences_split_at_clauses_then_words_with_balanced_fragments(self):
        clause = "the commission met again in the hall by the harbour, "
        text = "Then " + clause * 20 + "and it adjourned. Next."
        spans = self.check(text)
        self.assertEqual([kind for _, _, kind in spans[1:-1]], ["clause"] * (len(spans) - 2))
        self.assertTrue(all(min(a - 0, len(text) - a) >= planner.MIN_FRAGMENT for a, _, k in spans if k == "clause"))
        words = "Then " + "word " * 300 + "end. Next."
        spans = self.check(words)
        self.assertIn("word", [kind for _, _, kind in spans])

    def test_minimum_fragment_is_a_preference_not_a_constraint(self):
        text = "x" * 790 + " " + "y" * 60 + " end. Next sentence follows here."
        spans = self.check(text)
        self.assertEqual(spans[1][2], "word")

    def test_overlong_tokens_are_refused(self):
        with self.assertRaises(SynthesisError):
            planner.plan_section("x" * 900)
        with self.assertRaises(SynthesisError):
            planner.plan_section("   ")

    def test_random_texts_are_covered_exactly(self):
        rng = random.Random(20261214)
        pieces = ["word", "Word", "Mr.", "ca.", "3.5", "A.D.", "“Go!”", "he said.", "Then.", "\n", "\n\n", "—",
                  ",", ";", "(see p. 4)", "...", "…", "x" * 40, "J.", "1999.", "?", "e.g.", "’"]
        for _ in range(300):
            text = "".join(rng.choice(pieces) + rng.choice([" ", " ", "", "  "]) for _ in range(rng.randint(1, 600)))
            if text.strip():
                self.check(text)


class HeldOutCorpusTests(unittest.TestCase):
    def test_held_out_corpus_plans_are_lossless_and_bounded(self):
        for case in json.loads(CORPUS.read_text(encoding="utf-8"))["cases"]:
            text = case["text"].replace("⟦", "")
            spans = planner.plan_section(text)
            self.assertEqual("".join(text[a:b] for a, b, _ in spans), text, case["id"])
            self.assertTrue(all(b - a <= synthesis.MAX_SEGMENT_CHARS for a, b, _ in spans), case["id"])


class PolicyRouteTests(unittest.TestCase):
    def test_policy_worker_narrates_a_v2_plan(self):
        _, _, plan = plan_of(["Under Hormezd IV (r. 579–590). Tiberios brought him in. " * 20,
                              "She walked along the quay at dusk."], synthesis.PLANNER_V2)
        self.assertIn("start_boundary", plan["segments"][1])
        with tempfile.TemporaryDirectory() as root:
            renderer = FakeRenderer()
            result = narrator_n5.run_policy_job(root, plan, "c" * 64, "d" * 64,
                                                policies.registered("mlx-b8d4-pause-v1-r1"), renderer,
                                                FakeVerifier(renderer), max_new=64, context=fixture_context())
            self.assertEqual(result["state"], "research_complete")
            record = json.loads(next((Path(root) / "narrator-research" / result["job_id"]).glob("*.a00.json"))
                                .read_bytes())
            self.assertEqual(record["provenance"]["plan"]["planner"], synthesis.PLANNER_V2)


if __name__ == "__main__":
    unittest.main()
