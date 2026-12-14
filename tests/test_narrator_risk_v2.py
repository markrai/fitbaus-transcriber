import copy
import json
from pathlib import Path
import tempfile
import unittest

from tests.test_narrator_n5 import FakeRenderer, FakeVerifier, book, fixture_context, wav
from transcriber import narrator_edges as edges
from transcriber import narrator_jobs as jobs
from transcriber import narrator_n5, narrator_policy as policies, narrator_verifier as verifier
from transcriber.narrator_qualification import sha
from transcriber.narrator_synthesis import SynthesisError


SOURCE = "The keeper climbed the stair and trimmed the lamp before the storm arrived."
LIMITS = {"opening_deletions": 2, "closing_deletions": 2, "inside_opening_edits": 1, "context_s": 6.0, "pad_s": 1.0}


class EdgeMeasureTests(unittest.TestCase):
    def test_deletions_and_substitutions_are_counted_separately_per_edge(self):
        counts = edges.measure(SOURCE, "climbed the stair and trimmed the lamp before the storm")
        self.assertEqual((counts["opening_deletions"], counts["opening_substitutions"]), (2, 0))
        self.assertEqual(counts["closing_deletions"], 1)
        counts = edges.measure(SOURCE, "Tha keepa climbed the stair and trimmed the lamp before the storm arrived")
        self.assertEqual((counts["opening_deletions"], counts["opening_substitutions"]), (0, 2))
        self.assertTrue(edges.measure(SOURCE, SOURCE)["anchored"])
        self.assertFalse(edges.measure(SOURCE, "")["anchored"])

    def test_context_words_are_discarded(self):
        context = "The night had been long and the wind came in from the sea."
        counts = edges.measure(SOURCE, "from the sea. The keeper climbed the stair and trimmed the lamp before "
                                       "the storm arrived.", context)
        self.assertEqual(counts["opening_deletions"] + counts["opening_substitutions"], 0)
        counts = edges.measure(SOURCE, "from the sea. Climbed the stair and trimmed the lamp before the storm "
                                       "arrived.", context)
        self.assertEqual(counts["opening_deletions"], 2)

    def test_inside_sentence_starts_use_recorded_planner_boundaries_or_the_sentence_detector(self):
        inside = edges.opens_inside_sentence
        self.assertTrue(inside(None, "clause"))
        self.assertFalse(inside("anything", "sentence"))
        self.assertTrue(inside("they would have sought a path to the ", None, "master of the house."))
        self.assertFalse(inside("It ended there. ", None, "Morning came."))
        self.assertFalse(inside("A heading\n\n", None, "the body of the chapter"))
        self.assertFalse(inside(None, None, "Morning came."))
        # Abbreviations, dates and initials before the unit do not end a sentence (planner v2 detector).
        self.assertTrue(inside("He died at Rome (d. ", None, "390) after a long illness."))
        self.assertTrue(inside("He was born in Jan. ", None, "Smith's house by the river."))
        self.assertTrue(inside("The letter was signed by J. ", None, "Smith of Bristol."))
        self.assertTrue(inside("It ended there. ", None, "and then it began again."))
        self.assertFalse(inside("It cost 3.5 million in 300 B.C. ", None, "The war ended."))
        self.assertFalse(inside("“Stop!” ", None, "He ran."))
        self.assertFalse(inside("trailing text ", None, ""))

    def test_corroboration_probe_pads_and_prefixes_context(self):
        piece, context = wav(1.0), wav(10.0)
        self.assertEqual(len(edges.frames_of(edges.corroboration_probe(piece))), 2 * 24000 * 3)
        self.assertEqual(len(edges.frames_of(edges.corroboration_probe(piece, context, 6.0, 1.0))),
                         2 * 24000 * 8)


class EdgeVerdictTests(unittest.TestCase):
    def setUp(self):
        self.policy = policies.registered("mlx-b8d4-pause-v1-r2")
        self.calls = 0

    def judge(self, transcript, corroboration=None, inside=False):
        def corroborate():
            self.calls += 1
            return {"transcript": corroboration, "context": "silence"}
        return verifier.verdict(self.policy, "prose", SOURCE, transcript, wav(5.0),
                                {"audio_s": 5.0, "token_limited": False},
                                {"inside": inside, "context_text": "", "corroborate": corroborate})

    def test_clean_edges_accept_without_corroboration(self):
        result = self.judge(SOURCE)
        self.assertEqual((result["disposition"], result["passed"], self.calls), ("accept", True, 0))

    def test_asr_edge_artefact_is_cleared_by_corroboration(self):
        result = self.judge("climbed the stair and trimmed the lamp before the storm arrived", SOURCE)
        self.assertEqual((result["disposition"], result["passed"], self.calls), ("accept", True, 1))
        self.assertEqual(result["checks"]["edges"]["flags"], ["opening"])

    def test_confirmed_missing_words_reject(self):
        dropped = "climbed the stair and trimmed the lamp before the storm arrived"
        result = self.judge(dropped, dropped)
        self.assertEqual((result["disposition"], result["reasons"]), ("reject", ["edge-omission"]))
        tail = "The keeper climbed the stair and trimmed the lamp before the"
        self.assertEqual(self.judge(tail, tail)["reasons"], ["edge-omission"])

    def test_spelling_disagreements_do_not_reject_and_are_not_accepted_inside_sentences(self):
        garbled = "Tha keepa climbed the stair and trimmed the lamp before the storm arrived"
        self.assertEqual(self.judge(garbled)["disposition"], "accept")
        inside = self.judge(garbled, garbled, inside=True)
        self.assertEqual((inside["disposition"], inside["reasons"], inside["passed"]),
                         ("review", ["edge-uncertain"], False))

    def test_disagreeing_readings_go_to_review(self):
        result = self.judge("The keeper climbed the stair and trimmed the lamp before the",
                            "climbed the stair and trimmed the lamp before the storm arrived")
        self.assertEqual((result["disposition"], result["reasons"]), ("review", ["edge-uncertain"]))

    def test_existing_checks_still_reject_first(self):
        result = self.judge("The keeper climbed the storm arrived")
        self.assertEqual((result["disposition"], result["reasons"], self.calls), ("reject", ["omission"], 0))

    def test_risk_v1_verdicts_are_unchanged(self):
        result = verifier.verdict(policies.registered("mlx-b8d4-pause-v1-r1"), "prose", SOURCE,
                                  "climbed the stair and trimmed the lamp before the storm arrived", wav(5.0),
                                  {"audio_s": 5.0, "token_limited": False})
        self.assertTrue(result["passed"])
        self.assertNotIn("disposition", result)
        self.assertNotIn("edges", result["checks"])

    def test_risk_v2_requires_edge_context(self):
        with self.assertRaises(SynthesisError):
            verifier.verdict(self.policy, "prose", SOURCE, SOURCE, wav(5.0), {"audio_s": 5.0})


class WordReviewTests(EdgeVerdictTests):
    """Policy r4: a word missing in both readings below the rejection floor goes to review, not to
    acceptance or regeneration; everything else keeps its r2/r3 disposition."""

    def setUp(self):
        super().setUp()
        self.policy = policies.registered("mlx-b8d4-pause-v1-r4")

    def test_single_missing_words_are_reviewed_not_accepted_or_regenerated(self):
        for heard in ("keeper climbed the stair and trimmed the lamp before the storm arrived",
                      "The keeper climbed the stair and trimmed the lamp before the storm"):
            self.calls = 0
            result = self.judge(heard, heard)
            self.assertEqual((result["disposition"], result["reasons"], result["passed"], self.calls),
                             ("review", ["edge-word-missing"], False, 1))

    def test_single_words_the_second_reading_hears_are_accepted(self):
        result = self.judge("keeper climbed the stair and trimmed the lamp before the storm arrived", SOURCE)
        self.assertEqual((result["disposition"], self.calls), ("accept", 1))

    def test_single_words_missing_inside_sentences_are_reviewed_instead_of_regenerated(self):
        heard = "keeper climbed the stair and trimmed the lamp before the storm arrived"
        result = self.judge(heard, heard, inside=True)
        self.assertEqual((result["disposition"], result["reasons"]), ("review", ["edge-word-missing"]))
        dropped = "climbed the stair and trimmed the lamp before the storm arrived"
        self.assertEqual(self.judge(dropped, dropped, inside=True)["reasons"], ["edge-omission"])

    def test_misrecognised_edges_stay_uncertain_not_missing(self):
        garbled = "Tha keepa climbed the stair and trimmed the lamp before the storm arrived"
        self.assertEqual(self.judge(garbled)["disposition"], "accept")
        self.assertEqual(self.judge(garbled, garbled, inside=True)["reasons"], ["edge-uncertain"])

    def test_policy_rejects_a_review_floor_that_could_reject(self):
        policy = copy.deepcopy(self.policy)
        policy["verification"]["edges"]["word_review_deletions"] = 2
        with self.assertRaises(SynthesisError):
            policies.checked_policy(policy)
        self.assertNotIn("word_review_deletions",
                         policies.registered("mlx-b8d4-pause-v1-r3")["verification"]["edges"])


class EdgeRenderer(FakeRenderer):
    def __init__(self, script=None):
        super().__init__(script)
        self.spoken = {}

    def attempt(self, spoken, route):
        outcome, _ = self.script(spoken, route)
        if outcome in ("pass", "omit", "loop"):
            raw, render = super().attempt(spoken, route)
        else:
            raw, render = self.edge_attempt(spoken, route, outcome, spoken.replace(".", " ").split())
        self.spoken[sha(raw)] = spoken
        return raw, render

    def edge_attempt(self, spoken, route, outcome, words):
        self.calls.append((spoken, route["route"], route["precision"]["name"], route["seed"],
                           route["generation"]["temperature"]))
        seconds = max(0.5, len(spoken) / 14)
        raw = wav(seconds, tag=len(self.calls))
        self.transcripts[sha(raw)] = " ".join(words[2:] if outcome == "dropfirst" else ["Xyzzy"] + words[1:])
        return raw, {"render_s": 1, "tokens": 10, "token_limited": False, "audio_s": seconds, "peak_mlx_bytes": 1,
                     "active_mlx_bytes": 1, "cache_mlx_bytes": 1, "swapout_delta_bytes": 0}


class EdgeVerifier(FakeVerifier):
    def __init__(self, renderer, corroboration):
        super().__init__(renderer)
        self.corroboration = corroboration
        self.last = None
        self.probes = 0

    def transcribe(self, path):
        digest = sha(Path(path).read_bytes())
        if digest in self.renderer.transcripts:
            self.last = self.renderer.spoken[digest]
            return self.renderer.transcripts[digest]
        self.probes += 1
        return self.corroboration(self.last)


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.policy = policies.registered("mlx-b8d4-pause-v1-r2")
        self.plan = book(["The tide rose over the harbour wall and the boats lifted on the swell.",
                          "She walked along the quay at dusk and counted the lanterns one by one."])

    def run_job(self, renderer, fake):
        return narrator_n5.run_policy_job(self.root, self.plan, "c" * 64, "d" * 64, self.policy, renderer, fake,
                                          max_new=64, context=fixture_context())

    def attempts(self, result):
        directory = self.root / jobs.STORE / result["job_id"]
        return [json.loads(p.read_bytes()) for p in sorted(directory.glob("*.l*.p*.a*.json"))]

    def test_asr_artefacts_are_accepted_after_corroboration_without_regeneration(self):
        renderer = EdgeRenderer(lambda text, route: ("dropfirst" if "quay" in text else "pass", None))
        fake = EdgeVerifier(renderer, lambda spoken: spoken)
        result = self.run_job(renderer, fake)
        self.assertEqual(result["state"], "research_complete")
        self.assertEqual((result["attempts"], fake.probes), (2, 1))
        evidence = self.attempts(result)[1]["verification"]["checks"]["edges"]
        self.assertEqual(evidence["corroboration"]["context"], "silence")

    def test_confirmed_omissions_regenerate_then_fail_closed(self):
        renderer = EdgeRenderer(lambda text, route: ("dropfirst" if "quay" in text else "pass", None))
        fake = EdgeVerifier(renderer, lambda spoken: " ".join(spoken.replace(".", " ").split()[2:]))
        result = self.run_job(renderer, fake)
        self.assertEqual(result["needs_review_segments"], [1])
        rows = [row for row in self.attempts(result) if row["segment_index"] == 1]
        self.assertEqual(len(rows), policies.round_size(self.policy, "prose"))
        self.assertTrue(all(row["verification"]["reasons"] == ["edge-omission"] for row in rows))
        review = json.loads((self.root / jobs.STORE / result["job_id"] / "000001.review.json").read_bytes())
        self.assertEqual(review["reasons"], ["edge-omission"])

    def test_uncertain_edges_go_to_review_without_spending_retries(self):
        opening = "They would have sought a path"
        while len(opening) < 798 - len(" to the ") - 8:
            opening += " quiet"
        opening += " " + "x" * (798 - len(" to the ") - len(opening) - 1) + " to the "
        plan = book([opening + "master of the throne and the hall. It is probably right."])
        self.assertEqual(plan["segments"][1]["text"][:6], "master")
        self.plan = plan
        renderer = EdgeRenderer(lambda text, route: ("garblefirst" if text.startswith("master") else "pass", None))
        fake = EdgeVerifier(renderer, lambda spoken: "Xyzzy " + " ".join(spoken.replace(".", " ").split()[1:]))
        result = self.run_job(renderer, fake)
        rows = [row for row in self.attempts(result) if row["segment_index"] == 1]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["verification"]["disposition"], rows[0]["verification"]["reasons"]),
                         ("review", ["edge-uncertain"]))
        self.assertTrue(rows[0]["verification"]["checks"]["edges"]["inside"])
        self.assertEqual(rows[0]["verification"]["checks"]["edges"]["corroboration"]["context"], "previous-segment")
        self.assertEqual(result["needs_review_segments"], [1])
        again = self.run_job(renderer, fake)
        self.assertEqual(again["attempts"], 0)
        directory = self.root / jobs.STORE / result["job_id"]
        job = json.loads((directory / "job.json").read_bytes())
        jobs.grant_regeneration(directory, job, plan["segments"][1])
        renderer.script = lambda text, route: ("pass", None)
        resumed = self.run_job(renderer, fake)
        self.assertEqual((resumed["attempts"], resumed["state"]), (1, "research_complete"))


if __name__ == "__main__":
    unittest.main()
