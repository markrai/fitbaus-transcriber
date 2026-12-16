import json
from pathlib import Path
import tempfile
import unittest

from tests import test_narrator_note_policy as notes
from tests.test_narrator_n5 import FakeRenderer, FakeVerifier, book, fixture_context
from transcriber import narrator_jobs as jobs, narrator_n5, narrator_policy as policies
from transcriber import narrator_presentation as presentation
from transcriber.narrator_synthesis import PLANNER_V2, SynthesisError


KEY, NOTES_KEY = "mlx-b8d4-spoken-v2-r1", "mlx-b8d4-spoken-notes-v2-r1"


def spoken(text, section_start=False):
    return presentation.present(text, "spoken-v2", section_start=section_start)[0]


def marker(text, at, digits):
    return {"start": at, "end": at + digits, "text": text[at:at + digits], "target": {"id": "n"}, "semantics": "x"}


class SpokenRulesTests(unittest.TestCase):
    def test_a_bare_number_that_opens_a_section_is_spoken_as_a_word(self):
        for source, expected in (("3\n\nTHE ARRIVAL\n\nHe came home.", "Three, THE ARRIVAL. He came home."),
                                 ("XXI\n\nHe came home.", "Twenty-one, He came home."),
                                 ("7.\n\nHe came home.", "Seven, He came home.")):
            self.assertEqual(spoken(source, True), expected)
            self.assertNotEqual(spoken(source, False), expected)

    def test_a_structural_name_is_spoken_only_where_it_is_printed(self):
        names = ("chapter", "part", "book", "section", "letter", "canto")
        for source in ("3\n\nTHE ARRIVAL\n\nHe came home.", "IV\n\nDear Margaret, the ice holds.", "2.\n\nO wild west wind."):
            self.assertFalse(any(name in spoken(source, True).lower().split() for name in names), source)
        self.assertEqual(spoken("Chapter III\n\nHe came home.", True), "Chapter three. He came home.")
        for source in ("Part III\n\nHe came home.", "Letter 4\n\nHe came home."):
            self.assertEqual(spoken(source, True), source.replace("\n\n", ". "))

    def test_other_openings_are_not_headings(self):
        for source in ("1914 was cold.\n\nHe left.", "3 men came.\n\nThey left.", "IIII\n\nHe left.", "100\n\nHe left.",
                       "3\n\n4\n\nHe left.", "3"):
            self.assertEqual(spoken(source, True), spoken(source, False), source)

    def test_ranges_are_spoken_with_to(self):
        for source, expected in (("in 1564–1578 he", "in 1564 to 1578 he"), ("in 1914–18 he", "in 1914 to 18 he"),
                                 ("in 1899-1902 he", "in 1899 to 1902 he"), ("The Cow 2:62–64 says", "The Cow 2:62 to 64 says"),
                                 ("pages 52 – 54 say", "pages 52 to 54 say"), ("in 390–338 BC he", "in 390 to 338 BC he")):
            self.assertEqual(spoken(source), expected + ".")

    def test_dashes_that_are_not_ranges_stay(self):
        for source in ("won 5–3 there", "won 3-2 there", "call 555-1234 now", "ISBN 978-0-14-044 here", "at −5–3 now",
                       "about 10-15 men", "the 12–13th day", "cost £5–10 then", "in 007–009 here", "a 1.5–2.5 m pole"):
            self.assertEqual(spoken(source), source + ".")

    def test_date_abbreviations_inside_parentheses(self):
        self.assertEqual(spoken("He (d. 664), she (b. 1203, d. 1256) and they (c. 645–715; r. 650) ruled."),
                         "He (died 664), she (born 1203, died 1256) and they (circa 645 to 715; reigned 650) ruled.")
        self.assertEqual(spoken("Trajan (r. 98–117 CE) and he (d. 70 CE) ruled."),
                         "Trajan (reigned 98 to 117 CE) and he (died 70 CE) ruled.")
        for source in ("See (p. 203).", "Not d. 664 here.", "He (c. 12) left.", "Read (vol. c. 1203x)."):
            self.assertEqual(spoken(source), source)

    def test_a_note_marker_beside_a_date_does_not_hide_or_join_the_range(self):
        source = "He ruled 1914–19183 and left."
        text, edits = presentation.present(source, "spoken-notes-v2", note_omissions=[marker(source, 18, 1)])
        self.assertEqual(text, "He ruled 1914 to 1918 and left.")
        self.assertEqual([row["rule"] for row in edits], ["number-range", "selected-note-reference"])

    def test_edits_rebuild_the_spoken_text_and_keep_the_source(self):
        source = " 2\n\nPEACE\n\nHe (d. 664) ruled 610–641 "
        text, edits = presentation.present(source, "spoken-v2", section_start=True)
        self.assertEqual(presentation.apply_spoken_edits(source, edits), text)
        self.assertEqual("".join(source[e["source_start"]:e["source_end"]] for e in edits),
                         "".join(e["source"] for e in edits))

    def test_the_first_versions_are_unchanged(self):
        source = "3\n\nHe (d. 664) ruled 610–641."
        self.assertEqual(presentation.present(source, "spoken-v1", section_start=True)[0], "3. He (d. 664) ruled 610–641.")
        self.assertEqual(presentation.present(source)[0], "3. He (d. 664) ruled 610–641.")


class SpokenLayoutTests(unittest.TestCase):
    def test_no_piece_boundary_falls_inside_a_heading_range_or_date(self):
        policy = policies.registered(KEY)
        text = "4\n\nTHE LONG ROAD\n\n" + "She walked (b. 1203, d. 1256) in 1564–1578, and the road went on; " * 14
        for level in range(presentation.MAX_LEVEL + 1):
            layout = presentation.layout(text, policy, level, section_start=True)
            self.assertGreater(len(layout["pieces"]), level)
            protected = presentation.protected_spans(text, "spoken-v2", section_start=True)
            for piece in layout["pieces"][1:]:
                self.assertFalse(any(a < piece["start"] < b for a, b in protected))
            first = layout["pieces"][0]
            self.assertIn("THE LONG ROAD", text[first["start"]:first["end"]])


class SpokenPolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.policy = policies.registered(KEY)

    def run_job(self, plan, renderer):
        return narrator_n5.run_policy_job(self.root, plan, "c" * 64, "d" * 64, self.policy, renderer,
                                          FakeVerifier(renderer), max_new=64, context=fixture_context())

    def test_headings_are_spoken_only_at_section_starts_and_evidence_is_checked(self):
        source = "4\n\nCITY OF THE PROPHET\n\nHe ruled from 610–641 in peace."
        plan = book([source], PLANNER_V2)
        renderer = FakeRenderer()
        result = self.run_job(plan, renderer)
        self.assertEqual(result["state"], "research_complete")
        self.assertEqual(renderer.calls[0][0], "Four, CITY OF THE PROPHET. He ruled from 610 to 641 in peace.")
        directory = self.root / jobs.STORE / result["job_id"]
        job = jobs.sealed_job(json.loads((directory / "job.json").read_bytes()))
        path = next(directory.glob("000000.l*.json"))
        record = json.loads(path.read_bytes())
        self.assertEqual([e["rule"] for e in record["verification"]["presentation"]["edits"]],
                         ["section-number", "paragraph-pause", "number-range"])
        self.assertEqual(plan["segments"][0]["text"], source)
        jobs.verified_segment(directory, job, plan["segments"][0])
        record["verification"]["presentation"]["edits"][0]["spoken"] = "Five, "
        path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(SynthesisError, "spoken-text evidence"):
            jobs.verified_segment(directory, job, plan["segments"][0])

    def test_the_sentence_aware_planner_is_required(self):
        renderer = FakeRenderer()
        with self.assertRaisesRegex(SynthesisError, "sentence-chunks-v2"):
            self.run_job(book(["4\n\nThe king returned."]), renderer)
        self.assertEqual(renderer.calls, [])


class NoteAwareV2Tests(notes.NoteSynthesisTests):
    """Every note-aware synthesis rule also holds for the second note-aware presentation."""
    def setUp(self):
        super().setUp()
        self.policy = policies.registered(NOTES_KEY)


if __name__ == "__main__":
    unittest.main()
