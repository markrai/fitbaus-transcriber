import copy
import unittest

from transcriber import narrator_lab_text, narrator_policy as policies, narrator_presentation as presentation
from transcriber.narrator_jobs import checked_layout
from transcriber.narrator_synthesis import SynthesisError


CATALOGUE = ("Index of songs gathered at the harbour\n\nBallad of the Grey Mare\n\nTobias Venn\n\n14\n\n"
             "Harbour Lights, The\n\nMary Ann\n\n37\n\nKettle on the Hob\n\nTobias Venn\n\n52\n\n"
             "Lament for the Pilot Boat\n\nJosiah Penn\n\n68\n\nMackerel Moon, The\n\nMary Ann\n\n81\n\n"
             "Oars in the Fog\n\nMary Ann\n\n96\n\nWinter Gull, A\n\nTobias Venn\n\n119")
MID_ENTRY = "Peter Dunn\n\n321\n\n" + CATALOGUE.split("\n\n", 1)[1]
INDEX = "\n".join(f"{name}, {page}, {page + 7}–{page + 9}" for name, page in
                  (("Abbey, the", 12), ("Bells", 30), ("Cliffs", 44), ("Dunes", 58), ("Estuary", 71),
                   ("Fog", 90), ("Gulls", 102), ("Harbour", 115)))
CONTENTS = "\n".join(f"Chapter {n}: The {word} . . . {page}" for n, word, page in
                     ((1, "Arrival", 1), (2, "Storm", 19), (3, "Wreck", 40), (4, "Inquest", 63),
                      (5, "Lantern", 88), (6, "Return", 120)))
POEM = ("The tide comes in across the bar\nAnd softly lifts the sleeping boats,\nWhile over all a single star\n"
        "Looks down on nets and painted floats.\nThe keeper climbs his winding stair\nAnd trims the lamp with "
        "patient care.")
PROSE = ("It was the second winter of the war. " * 3 + "The harbour was quiet, and in the year 1874 "
         "nobody spoke of the lighthouse.\n\nShe walked along the quay. " * 2)


def policy():
    return policies.registered("mlx-b8d4-pause-v1-r1")


def segment(text):
    return {"text": text}


class PresentationTests(unittest.TestCase):
    def test_pause_v1_matches_the_qualified_lab_presentation(self):
        for text in (CATALOGUE, MID_ENTRY, INDEX, POEM, PROSE, "  Ends without punctuation  ", "Quoted end.”"):
            with self.subTest(text=text[:20]):
                self.assertEqual(presentation.present(text), narrator_lab_text.present(text, "pause-v1"))

    def test_presentation_never_changes_words(self):
        spoken, edits = presentation.present("Harbour Lights, The\n\nMary Ann\n\n37")
        self.assertEqual(spoken, "Harbour Lights, The. Mary Ann. 37.")
        self.assertEqual([e["spoken"] for e in edits], [". ", ". ", "."])
        with self.assertRaises(SynthesisError):
            presentation.present("   ")


    def test_spoken_policy_expands_only_supported_contexts_with_exact_edits(self):
        source = "  CHAPTER IV\n\nA king (r. 610–641), an author (ca. 450) and a scholar (fl. 512). [12]  "
        spoken, edits = presentation.present(source, presentation.SPOKEN_PRESENTATION)
        self.assertEqual(spoken, "CHAPTER four. A king (reigned 610–641), an author (circa 450) and a scholar (flourished 512). [12].")
        self.assertEqual(presentation.apply_spoken_edits(source, edits), spoken)
        self.assertEqual([e["rule"] for e in edits].count("historical-date"), 3)
        self.assertEqual([e["rule"] for e in edits].count("chapter-number"), 1)
        for edit in edits:
            self.assertEqual(source[edit["source_start"]:edit["source_end"]], edit["source"])
        evidence = presentation.presentation_evidence(source, spoken, edits, presentation.SPOKEN_PRESENTATION)
        self.assertEqual(evidence["spoken_sha256"], presentation.sha(spoken.encode("utf-8")))

    def test_ambiguous_numbers_markers_and_units_are_not_removed(self):
        source = "Mr. R. Smith used ca. 2 litres, paid (r. 1.25), and read [7]."
        spoken, edits = presentation.present(source, presentation.SPOKEN_PRESENTATION)
        self.assertEqual(spoken, source)
        self.assertEqual(edits, [])
        for source, expected in (("Chapter\n\n12", "Chapter twelve."), ("CHAPTER XCIX", "CHAPTER ninety-nine."),
                                 ("Chapter IIX", "Chapter IIX."), ("Chapter 100", "Chapter 100."),
                                 ("[1] This is actual footnote text.", "[1] This is actual footnote text.")):
            self.assertEqual(presentation.present(source, presentation.SPOKEN_PRESENTATION)[0], expected)


class ClassificationTests(unittest.TestCase):
    def test_structured_blocks_are_detected_without_fixture_rules(self):
        for label, text in (("catalogue with heading", CATALOGUE), ("starts mid-entry", MID_ENTRY),
                            ("index", INDEX), ("contents", CONTENTS)):
            with self.subTest(label):
                self.assertEqual([kind for _, _, kind in presentation.regions(text)], ["structured"])

    def test_prose_and_verse_stay_prose(self):
        for text in (POEM, PROSE, "CHAPTER\n\n1\n\n" + PROSE):
            with self.subTest(text=text[:20]):
                self.assertEqual({kind for _, _, kind in presentation.regions(text)}, {"prose"})

    def test_mixed_segment_splits_into_prose_and_structured_regions(self):
        text = PROSE + "\n\n" + CATALOGUE
        kinds = [kind for _, _, kind in presentation.regions(text)]
        self.assertEqual(kinds, ["prose", "structured"])


class LayoutTests(unittest.TestCase):
    def check(self, text, rules=None, level=0):
        value = presentation.layout(text, rules or policy(), level)
        checked_layout(segment(text), value)
        pieces = value["pieces"]
        self.assertEqual(value["level"], level)
        self.assertEqual("".join(text[p["start"]:p["end"]] for p in pieces), text)
        return pieces

    def test_structured_entries_are_grouped_in_threes(self):
        pieces = self.check(CATALOGUE)
        self.assertEqual({p["content_class"] for p in pieces}, {"structured"})
        self.assertEqual(len(pieces), 3)
        self.assertTrue(CATALOGUE[pieces[0]["start"]:pieces[0]["end"]].startswith("Index of songs"))
        self.assertTrue(CATALOGUE[pieces[0]["start"]:pieces[0]["end"]].rstrip().endswith("52"))
        self.assertEqual(len(self.check(INDEX)), 3)

    def test_prose_is_whole_until_the_generation_cap(self):
        pieces = self.check(PROSE)
        self.assertEqual(len(pieces), 1)
        long = ("The keeper wrote every evening in the log. " * 18).strip()
        rules = policy()
        pieces = self.check(long, rules)
        self.assertGreater(len(pieces), 1)
        rate = rules["segmentation"]["letters_per_s"]
        for piece in pieces:
            piece_text = long[piece["start"]:piece["end"]]
            self.assertLessEqual(presentation.estimated_seconds(piece_text, rate), 60)
            self.assertTrue(piece_text.rstrip().endswith("."))
        sizes = [presentation.estimated_seconds(long[p["start"]:p["end"]], rate) for p in pieces]
        self.assertLess(max(sizes) - min(sizes), 10)

    def test_cap_falls_back_to_clauses_then_words_losslessly(self):
        clauses = ", ".join(["the long grey line of the breakwater"] * 30)
        pieces = self.check(clauses)
        self.assertGreater(len(pieces), 1)
        words = " ".join(["breakwater"] * 100)
        self.assertGreater(len(self.check(words)), 1)
        rules = copy.deepcopy(policy())
        rules["segmentation"]["max_audio_s"] = 10
        with self.assertRaises(SynthesisError):
            presentation.layout("x" * 200, rules)

    def test_relayout_levels_tighten_the_estimate(self):
        text = ("The keeper wrote every evening in the log. " * 16).strip()
        self.assertEqual([len(self.check(text, level=level)) for level in range(4)], [1, 2, 3, 4])
        one_sentence = ", ".join(["the long grey line of the breakwater"] * 6)
        self.assertEqual(len(self.check(one_sentence, level=1)), 2)
        self.assertEqual(len(self.check(CATALOGUE, level=2)), 7)
        with self.assertRaises(SynthesisError):
            presentation.layout(text, policy(), 4)

    def test_spoken_identity_is_bound_to_presentation(self):
        pieces = self.check(MID_ENTRY)
        first = MID_ENTRY[pieces[0]["start"]:pieces[0]["end"]]
        self.assertEqual(pieces[0]["spoken_sha256"],
                         presentation.sha(presentation.present(first)[0].encode("utf-8")))

    def test_spoken_layout_bounds_expanded_text_and_preserves_source(self):
        rules = policies.registered("mlx-b8d4-spoken-v1-r1")
        text = "A king (r. 610–641) ruled for many years. " * 18
        pieces = self.check(text, rules)
        self.assertGreater(len(pieces), 1)
        for piece in pieces:
            span = text[piece["start"]:piece["end"]]
            spoken, _ = presentation.present(span, presentation.SPOKEN_PRESENTATION)
            self.assertLessEqual(len(spoken), 800)
            self.assertLessEqual(presentation.estimated_seconds(spoken, rules["segmentation"]["letters_per_s"]), 60)
            self.assertEqual(piece["spoken_sha256"], presentation.sha(spoken.encode("utf-8")))
        self.assertEqual(sum(presentation.present(text[p["start"]:p["end"]], presentation.SPOKEN_PRESENTATION)[0]
                             .count("reigned") for p in pieces), 18)

    def test_unknown_components_are_refused(self):
        rules = copy.deepcopy(policy())
        rules["presentation"]["name"] = "raw"
        with self.assertRaises(SynthesisError):
            presentation.layout(PROSE, rules)

    def test_sentence_cap_v2_never_cuts_after_abbreviations_initials_or_dates(self):
        text = (" ".join(f"Herakleios (r. 610–641) wrote to Adam H. Becker and to Dr. Morgan in Jan. {year}, and "
                         f"the reply reached St. Catherine's by the {n}th." for n, year in
                         enumerate(range(1840, 1852), 4)) + " The archive closed at 5 p.m. That was all.")
        v1 = presentation.sentence_cuts(text, 0, len(text), presentation.SEGMENTATION)
        v2 = presentation.sentence_cuts(text, 0, len(text), presentation.SEGMENTATION_V2)
        self.assertTrue(any(text[:cut].endswith(("(r. ", "H. ", "Dr. ", "Jan. ", "St. ")) for cut in v1))
        self.assertFalse(any(text[:cut].endswith(("(r. ", "H. ", "Dr. ", "Jan. ", "St. ")) for cut in v2))
        self.assertTrue(all(text[cut - 2:cut] in (". ",) for cut in v2))
        rules = policies.registered("mlx-b8d4-pause-v1-r3")
        for level in range(4):
            pieces = self.check(text, rules, level)
            self.assertGreater(len(pieces), level)
            for piece in pieces[1:]:
                self.assertIn(piece["start"], v2)

    def test_sentence_cap_v2_keeps_v1_cuts_where_sentences_are_unambiguous(self):
        text = ("The keeper wrote every evening in the log. " * 18).strip()
        v1 = presentation.layout(text, policy())
        v3 = presentation.layout(text, policies.registered("mlx-b8d4-pause-v1-r3"))
        self.assertEqual(v1, v3)
        clauses = ", ".join(["the long grey line of the breakwater"] * 30)
        self.assertEqual(presentation.layout(clauses, policy()),
                         presentation.layout(clauses, policies.registered("mlx-b8d4-pause-v1-r3")))

    def test_components_are_registered_as_implemented(self):
        missing = policies.missing_components(policy())
        for name in ("presentation:pause-v1", "segmentation:sentence-cap-v1",
                     "classification:structured-blocks-v1"):
            self.assertNotIn(name, missing)


if __name__ == "__main__":
    unittest.main()
