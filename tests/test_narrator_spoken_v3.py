import copy
import random
import re
import unittest

from transcriber import narrator_policy as policies, narrator_presentation as presentation
from transcriber.narrator_lab_text import equivalence_words
from transcriber.narrator_synthesis import SynthesisError


def spoken(text, version="spoken-v3", section_start=False):
    return presentation.present(text, version, section_start=section_start)[0]


def marker(text, at, digits=1):
    return {"start": at, "end": at + digits, "text": text[at:at + digits], "target": {"id": "n"}, "semantics": "x"}


def policy(name):
    value = copy.deepcopy(policies.registered("mlx-b8d4-spoken-v2-r2"))
    value.update(name="test-" + name, presentation={"name": name})
    return policies.checked_policy(value)


class LiteraryParenthesisTests(unittest.TestCase):
    def check(self, cases):
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(spoken(source), expected)

    def test_short_lower_case_asides_are_spoken_between_commas(self):
        self.check((("full submission (islam) but had not.", "full submission, islam, but had not."),
                    ("he replied (sighing).", "he replied, sighing."),
                    ("the (ahl al-kitāb) people", "the, ahl al-kitāb, people."),
                    ("Well (laughs), no", "Well, laughs, no."),
                    ("praise (hamd)—then", "praise, hamd—then."),
                    ('"Yes" (coughing) he said', '"Yes", coughing, he said.')))

    def test_an_aside_that_stands_alone_becomes_its_own_sentence(self):
        self.check((("(Laughs) You came back.", "Laughs. You came back."),
                    ("He left. (sighs) But then he came.", "He left. sighs. But then he came."),
                    ('"(laughs) Yes," he said.', '"laughs. Yes," he said.'),
                    ("He said\n(clears throat)\nnothing", "He said. clears throat. nothing."),
                    ("He wept (Laughs.) and went.", "He wept, Laughs, and went.")))

    def test_the_end_of_a_piece_keeps_one_terminal_pause(self):
        self.check((("he said (sighing)", "he said, sighing."), ("the end (wktbh)\n", "the end, wktbh."),
                    ('"Well (sighs)"', '"Well, sighs."'), ("\n (laughs) ", "laughs.")))

    def test_other_brackets_stay_as_spoken_v2_presents_them(self):
        for source in ("See (3:155) and (Success 48:4).", "He (circa 1538 to 1574) ruled.", "He (d. 664) ruled.",
                       "Peace (PBUH) be.", "The Arabs (Quraysh) came.", "One (which no one saw at all) fell.",
                       "The faith (iman, deeds) is.", "Any person(s) may (re)discover it.", "(a) one; (iv) two; (b) three.",
                       "He came [sic] home.", "An open (bracket here", "Empty () here."):
            with self.subTest(source=source):
                self.assertEqual(presentation.present(source, "spoken-v3"), presentation.present(source, "spoken-v2"))

    def test_every_documented_vocal_command_is_removed_in_any_capitalisation(self):
        for event in ("laugh", "Laughs", "LAUGHTER", "cough", "Coughing", "sigh", "Sighed", "clears throat",
                      "Clears his throat", "clearing throat", "sighs."):
            for shape in ("%s", "So %s he went.", "So%sit", "%s\nHe went.", "He went\n%s", '"%s"', "So %s. Then."):
                source = shape % ("(" + event + ")")
                with self.subTest(source=source):
                    text = spoken(source)
                    self.assertIsNone(presentation.VOCAL_COMMAND.search(text))
                    self.assertIn(event.rstrip("."), text)
                    self.assertNotRegex(text, r"[,.]\s*[,.]")

    def test_a_vocal_command_the_rule_cannot_rewrite_is_refused(self):
        with self.assertRaisesRegex(SynthesisError, "vocal command"):
            spoken("He went ((laughs)) home.")
        source = "He went ((laughs)) home.3"
        with self.assertRaisesRegex(SynthesisError, "vocal command"):
            presentation.present(source, "spoken-notes-v3", note_omissions=[marker(source, len(source) - 1)])

    def test_edits_touch_only_brackets_and_spaces_and_rebuild_the_text(self):
        source = "2\n\nPEACE\n\nHe (d. 664) kept (islam) 610–641, and (Laughs) left."
        text, edits = presentation.present(source, "spoken-v3", section_start=True)
        self.assertEqual(text, "Two, PEACE. He (died 664) kept, islam, 610 to 641, and, Laughs, left.")
        self.assertEqual(presentation.apply_spoken_edits(source, edits), text)
        rows = [edit for edit in edits if edit["rule"] == "literary-parenthesis"]
        self.assertEqual(len(rows), 4)
        for edit in rows:
            self.assertEqual(source[edit["source_start"]:edit["source_end"]], edit["source"])
            self.assertRegex(edit["source"], r"^\.?\s*[()]\s*$")
            self.assertRegex(edit["spoken"], r"^[,. ]*$")

    def test_no_word_is_lost_added_or_reordered(self):
        pieces = ("He went", "(islam)", "(Laughs)", "(sighs.)", "home.", "\n", "\"", "—", ",", "(3:155)", "(ahl al-bayt)",
                  "Then", "word(s)", "(a)", "[x]", "(clears throat)", "Mr.", ";", "\n\n")
        choose = random.Random(7)
        for _ in range(400):
            source = " ".join(choose.choice(pieces) for _ in range(choose.randint(2, 9)))
            if not any(c.isalnum() for c in source):
                continue
            with self.subTest(source=source):
                text, edits = presentation.present(source, "spoken-v3")
                self.assertEqual(equivalence_words(text), equivalence_words(presentation.present(source, "spoken-v2")[0]))
                self.assertEqual(re.findall(r"\w+", text), re.findall(r"\w+", source))
                self.assertEqual(presentation.apply_spoken_edits(source, edits), text)

    def test_note_markers_keep_their_own_rule(self):
        for source, expected in (("submission (islam)3 but had not.", "submission, islam, but had not."),
                                 ("submission (islam3) but had not.", "submission, islam, but had not."),
                                 ("He left. (Laughs)3 You came.", "He left. Laughs. You came."),
                                 ("He left. (Laughs.3) You came.", "He left. Laughs. You came."),
                                 ("the faith (islam)3", "the faith, islam."),
                                 ("the faith3 (islam) is", "the faith, islam, is.")):
            with self.subTest(source=source):
                text, edits = presentation.present(source, "spoken-notes-v3",
                                                   note_omissions=[marker(source, source.index("3"))])
                self.assertEqual(text, expected)
                self.assertEqual(sum(edit["rule"] == "selected-note-reference" for edit in edits), 1)


class CompatibilityTests(unittest.TestCase):
    def test_earlier_presentations_keep_every_bracket(self):
        source = "3\n\nHe (d. 664) kept (islam) and (Laughs) left 610–641."
        self.assertEqual(spoken(source, "spoken-v2", True), "Three, He (died 664) kept (islam) and (Laughs) left 610 to 641.")
        self.assertEqual(spoken(source, "spoken-v1", True), "3. He (d. 664) kept (islam) and (Laughs) left 610–641.")
        self.assertEqual(presentation.present(source)[0], "3. He (d. 664) kept (islam) and (Laughs) left 610–641.")

    def test_text_without_such_a_bracket_has_the_spoken_v2_layout(self):
        text = "4\n\nTHE ROAD\n\n" + "She walked (b. 1203, d. 1256) in 1564–1578, and the road went on (3:155); " * 14
        for level in range(presentation.MAX_LEVEL + 1):
            self.assertEqual(presentation.layout(text, policy("spoken-v3"), level, section_start=True),
                             presentation.layout(text, policy("spoken-v2"), level, section_start=True))

    def test_no_piece_boundary_separates_an_aside_from_the_word_before_it(self):
        text = "They gave full submission (islam al din) to the one who asked, and walked on; " * 24
        for level in range(presentation.MAX_LEVEL + 1):
            layout = presentation.layout(text, policy("spoken-v3"), level)
            self.assertGreater(len(layout["pieces"]), level)
            protected = presentation.protected_spans(text, "spoken-v3")
            self.assertEqual(len(protected), 48)
            for piece in layout["pieces"][1:]:
                self.assertFalse(any(a < piece["start"] < b for a, b in protected))


if __name__ == "__main__":
    unittest.main()
