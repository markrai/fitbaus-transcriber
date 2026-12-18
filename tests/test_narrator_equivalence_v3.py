import unittest

from tests.test_narrator_equivalence import DIFFERENT, SAME
from transcriber import narrator_equivalence as v2
from transcriber import narrator_equivalence_v3 as v3


def found(module, expected, heard, context=""):
    return [(row["kind"], row["expected"], row["heard"]) for row in module.compare(expected, heard, context)["edits"]
            if row["kind"] != "variant"]


# Phase FR.3A: spellings a recogniser wrote for words that were said correctly in the first full BF16 book. Each
# pair is a difference under spoken-equivalence-v2 (reproduced here) and none under v3.
RECOVERED = (
    ("Oh, surely the spirit", "O surely the spirit"),  # interjection O
    ("Soon, oh, very soon", "Soon, O very soon"),
    ("Oh! no", "o no"),
    ("Hush! for nought", "Hush! for naught"),  # archaic spelling, one pronunciation
    ("the tranquillity of", "the tranquility of"),  # British doubled l before -ity
    ("to fulfil it", "to fulfill it"),  # British verbs without a final l
    ("cheerful airs", "cheerful heirs"),  # inflected homophones
    ("Ay, ay, continued he", "Aye, aye, continued he"),  # assent
    ("He said ay.", "He said aye."),
    ("My beloved Sister, September 2d. I write", "My beloved sister, September 2nd. I write"),  # archaic ordinal
    ("on September 23d he", "on September 23rd he"),
    ("the 22d of May", "the 22nd of May"),
)

# Spellings that v2 already passed, as a set-aside variant of an uncommon word or by its own rules, and that v3
# must keep passing.
ALSO_SAME = (
    ("from the gaol", "from the jail"),
    ("he did shew them", "he did show them"),
    ("they instil fear", "they instill fear"),
    ("the brakes held", "the breaks held"),
    ("he fulfilled it", "he fulfiled it"),
)

# Differences that stay differences: sounds that differ, words that are not the same word, and the contexts in
# which the v3 rules do not apply.
KEPT = (
    ("Ay, stare if you please", "I stare if you please", "substitution"),  # "I" is another word
    ("Ay me", "Aye me", "substitution"),  # not followed by punctuation
    ("names and residence of", "names and residents of", "substitution"),
    ("the fishermen", "the fisherman", "substitution"),
    ("his assistants", "his assistance", "substitution"),
    ("my allusion", "my illusion", "substitution"),
    ("the destruction pause", "the destruction pours", "substitution"),
    ("the altars", "the alters", "substitution"),  # no inflected form for a group without English -s forms
    ("too late", "two late", "number"),
    ("he paid 2d for it", "he paid 2nd for it", "number"),  # twopence, not an ordinal
    ("on the 12d", "on the 12th", "number"),
    ("I seemed", "I seem", "substitution"),
    ("in 1793", "in 1794", "number"),
    ("He stood", "He", "missing"),
    ("the cat sat", "the cat the cat sat", "extra"),
    ("the old stair", "the hold the smerk stair", "extra"),
)


class EquivalenceV3Tests(unittest.TestCase):
    def test_documented_failures_reproduce_in_v2_and_are_resolved_in_v3(self):
        for expected, heard in RECOVERED:
            self.assertTrue(found(v2, expected, heard), (expected, heard))
            self.assertEqual(found(v3, expected, heard), [], (expected, heard))
        for expected, heard in ALSO_SAME:
            self.assertEqual(found(v3, expected, heard), [], (expected, heard))

    def test_differences_that_must_stay_differences(self):
        for expected, heard, kind in KEPT:
            self.assertIn(kind, [row[0] for row in found(v3, expected, heard)], (expected, heard))

    def test_v3_agrees_with_v2_on_its_whole_corpus(self):
        for expected, heard in SAME:
            self.assertEqual(found(v3, expected, heard), [], (expected, heard))
        for expected, heard, kind in DIFFERENT:
            kinds = {row[0] for row in found(v3, expected, heard)}
            self.assertTrue(kinds, (expected, heard))
            if kind is not None:
                self.assertIn(kind, kinds, (expected, heard))

    def test_a_missing_word_is_found_wherever_it_is(self):
        text = "O hear me, I have nought but the tranquillity of the airs."
        words = text.split()
        for index in range(len(words)):
            heard = " ".join(words[:index] + words[index + 1:])
            self.assertIn("missing", [row[0] for row in found(v3, text, heard)], words[index])

    def test_the_ordinal_is_one_number_and_its_value_still_counts(self):
        self.assertEqual(found(v3, "September 2d", "September second"), [])
        self.assertEqual([row[0] for row in found(v3, "September 2d", "September 3rd")], ["number"])
        self.assertEqual([row[0] for row in found(v3, "September 2d", "September")], ["missing"])

    def test_ambiguous_historical_currency_is_not_an_ordinal(self):
        for source, wrong in (("the 2d stamp", "the second stamp"),
                              ("the 3d postage charge", "the third postage charge"),
                              ("the 2d chapter", "the second chapter"),
                              ("he paid 2d in May", "he paid second in May"),
                              ("September. 2d stamp", "September. second stamp"),
                              ("September 32d", "September 32nd")):
            self.assertTrue(found(v3, source, wrong), (source, wrong))
        self.assertEqual(found(v3, "the 22d of May", "the twenty-second of May"), [])

    def test_explicit_archaic_date_has_only_ordinal_spoken_forms(self):
        unit = next(u for u in v3.tokens("September 2d") if u.text == "2d")
        self.assertEqual(unit.forms, {"second"})
        self.assertTrue(found(v3, "September 2d", "September two"))
        self.assertEqual(found(v3, "September 2d", "September 2nd"), [])

    def test_context_is_ignored_as_in_v2(self):
        self.assertEqual(found(v3, "Oh, it was there.", "and so it ended. O it was there.", "And so it ended."), [])
        rows = v3.compare("Oh, it was there.", "and so it ended. it was there.", "And so it ended.")["edits"]
        self.assertEqual([(row["kind"], row["start"]) for row in rows], [("missing", 0)])

    def test_identity_and_v2_unchanged(self):
        self.assertEqual(v3.NAME, "spoken-equivalence-v3")
        self.assertEqual(v3.BASE, "spoken-equivalence-v2")
        self.assertEqual(v2.compare("Oh no", "O no")["normalization"], "spoken-equivalence-v2")
        self.assertEqual(v3.compare("Oh no", "O no")["normalization"], "spoken-equivalence-v3")

    def test_unmerged_word_units_preserve_existing_forms(self):
        for text in ("O wretched me! I have nought; the 2d of May, ay.", "Tranquillity airs fulfil heirs O. Ay me"):
            old, new = v2.tokens(text), v3.tokens(text)
            merged = {unit.start for unit in new if unit.text.endswith("d") and unit.kind == "number"}
            self.assertEqual([u.text for u in old if u.start not in merged and not (u.text == "d")],
                             [u.text for u in new if u.start not in merged])
            for unit in new:
                if unit.start not in merged:
                    before = next(u for u in old if u.start == unit.start)
                    self.assertLessEqual(before.forms, unit.forms)

    def test_inflected_homophones_need_english_forms_for_every_member(self):
        for group in v3.INFLECTED:
            self.assertTrue(all(word + "s" in v3.COMMON for word in v3.MEMBERS[group]))
        self.assertIn(next(iter(v2.SAME_SOUND["heir"])), v3.INFLECTED)
        self.assertNotIn(next(iter(v2.SAME_SOUND["altar"])), v3.INFLECTED)


if __name__ == "__main__":
    unittest.main()
