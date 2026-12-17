import re
import unittest

from tests.test_narrator_spoken_v3 import marker
from transcriber import narrator_policy as policies, narrator_presentation as presentation
from transcriber.workbench import narrator_routes


V4 = "spoken-v4"
NOTES_V4 = "spoken-notes-v4"


class ReferencePresentationTests(unittest.TestCase):
    def test_references_are_spoken_without_parentheses(self):
        cases = (
            ("They read (3:155) before leaving.", "They read, 3:155, before leaving."),
            ("See (Success 48:4).", "See, Success 48:4."),
            ("See (The Cow 2:62–64).", "See, The Cow 2:62 to 64."),
            ("The text (3:155) (4:5) remains.", "The text, 3:155, 4:5, remains."),
            ("The text (3:155)(4:5) remains.", "The text, 3:155, 4:5, remains."),
            ("They read (3:155)", "They read, 3:155."),
        )
        for source, expected in cases:
            with self.subTest(source=source):
                spoken, edits = presentation.present(source, V4)
                self.assertEqual(spoken, expected)
                self.assertEqual(presentation.apply_spoken_edits(source, edits), spoken)
                self.assertEqual(re.findall(r"\d+", source), re.findall(r"\d+", spoken))
                self.assertEqual(sum(row["rule"] == "parenthesized-reference" for row in edits),
                                 4 if "(4:5)" in source else 2)
                for row in edits:
                    if row["rule"] == "parenthesized-reference":
                        self.assertRegex(row["source"], r"^\s*[()]\s*$")
                        self.assertRegex(row["spoken"], r"^[,. ]*$")

    def test_dates_and_ambiguous_forms_are_unchanged(self):
        for source in ("He (d. 664) lived.", "He (circa 735) left.", "He (r. 98–117 CE) ruled.",
                       "List (a) and (iv).", "Ratio (1:0) and (01:02).",
                       "It was (3:155; 4:5).", "See ((3:155)).", "Code(3:155)here.",
                       "See (3:155:2).", "See (3:155)2 later."):
            with self.subTest(source=source):
                self.assertEqual(presentation.present(source, V4), presentation.present(source, "spoken-v3"))

    def test_historical_reference_rendering_is_not_changed(self):
        source = "They read (3:155) before leaving."
        self.assertEqual(presentation.present(source, "spoken-v3"), (source, []))
        self.assertEqual(presentation.present(source, "spoken-v2"), (source, []))

    def test_note_aware_reference_keeps_authenticated_note_separate(self):
        source = "They read (3:155)2 before leaving."
        spoken, edits = presentation.present(source, NOTES_V4,
                                             note_omissions=[marker(source, source.index(")2") + 1)])
        self.assertEqual(spoken, "They read, 3:155, before leaving.")
        self.assertEqual(presentation.apply_spoken_edits(source, edits), spoken)
        self.assertEqual(sum(row["rule"] == "selected-note-reference" for row in edits), 1)
        self.assertEqual(sum(row["rule"] == "parenthesized-reference" for row in edits), 2)

    def test_reference_is_protected_during_layout(self):
        text = "They read (Success 48:4) before walking to the next town; " * 18
        policy = policies.registered("mlx-bf16-spoken-v4-r1")
        protected = presentation.protected_spans(text, V4)
        self.assertEqual(len(protected), 36)
        for level in range(presentation.MAX_LEVEL + 1):
            layout = presentation.layout(text, policy, level)
            for piece in layout["pieces"][1:]:
                self.assertFalse(any(a < piece["start"] < b for a, b in protected))

    def test_new_profiles_are_identical_except_for_presentation_identity(self):
        for name, old, planner in ((V4, "spoken-v3", "sentence-chunks-v2"),
                                   (NOTES_V4, "spoken-notes-v3", "sentence-notes-v1")):
            key = f"mlx-bf16-{name}-r1"
            new = policies.require_runnable(policies.registered(key))
            previous = policies.registered(f"mlx-bf16-{old}-r1")
            self.assertNotEqual(policies.policy_identity(new), policies.policy_identity(previous))
            self.assertEqual(new, {**previous, "name": f"mlx-bf16-{name}", "presentation": {"name": name}})
            narrator_routes.checked_policy_settings({"policy": key, "planner": planner,
                                                     "verifier_python": "/opt/verify/bin/python"})


if __name__ == "__main__":
    unittest.main()
