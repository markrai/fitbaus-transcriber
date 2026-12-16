import unittest

from transcriber import narrator_equivalence as equivalence
from transcriber import narrator_lab_text
from transcriber.narrator_lexicon import COMMON


# Written text and a transcript that say the same thing.
SAME = (
    ("he cannot go", "he can't go"),
    ("over their heads", "over there heads"),
    ('Cow 6:52 says', 'Cow 6.52 says'),
    ('Cow 14:1 says', 'Cow 14.1 says'),
    ('Cow 9:42–47 says', 'Cow nine forty two to forty seven says'),
    ('Cow 2:62 says', 'Cow two verse sixty-two says'),
    ('at 5:00 he', "at five o'clock he"),
    ('the 7th century', 'the seventh century'),
    ('4,000 men', '4 thousand men'),
    ('240,000 people', '240 thousand people'),
    ('1,914 men', 'one thousand nine hundred and fourteen men'),
    ('in 1914 he', 'in nineteen fourteen he'),
    ('in 1905', 'in nineteen oh five'),
    ('in 1900', 'in nineteen hundred'),
    ('Baldwin 1564–1578 ruled', 'Baldwin fifteen sixty four fifteen seventy eight ruled'),
    ('1564–1578', '1564 to 1578'),
    ('1564 to 1578', '1564-1578'),
    ('Chapter XXXVIII', 'Chapter 38'),
    ('Chapter 7', 'Chapter VII'),
    ('Chapter LII. x', 'Chapter 52. x'),
    ('M. Beaumont was', 'Monsieur Beaumont was'),
    ('every one knew', 'everyone knew'),
    ('Gathering 5:33 says', 'Gathering 533 says'),
    ('Gathering 5:33 says', 'Gathering five thirty-three says'),
    ('$5 million was', 'five million dollars was'),
    ('£300 a year', '300 pounds a year'),
    ('5 km away', 'five kilometres away'),
    ('5 km away', '5 kilometers away'),
    ('3½ miles', 'three and a half miles'),
    ('3 June 1914', 'the third of June 1914'),
    ('June 3', 'June 3rd'),
    ('at 5:30 p.m. he', 'at five thirty PM he'),
    ('the 1980s were', 'the nineteen eighties were'),
    ('colour of the centre', 'color of the center'),
    ('aeroplanes', 'airplanes'),
    ('recognised', 'recognized'),
    ("it's fine", 'it is fine'),
    ('cannot go', 'can not go'),
    ('do not', "don't"),
    ('Henry VIII died', 'Henry the Eighth died'),
    ('Khosrow II died', 'Khosrow the second died'),
    ('50% of', 'fifty per cent of'),
    ('a hundred men', '100 men'),
    ('a hundred men', 'one hundred men'),
    ('Roads, toll', 'Rhodes, Toll'),
    ('Yarn, dyeing of', 'Yarn, dying of'),
    ('Barley, price of', 'Barley, Priceof'),
    ('Sañu’s', "Sanu's"),
    ('twenty-four men', '24 men'),
    ('(ca. 550) he', 'circa 550 he'),
    ('(fl. 993–1002)', 'flourished 993 to 1002'),
    ('-5 degrees', 'minus five degrees'),
    ('0.75 of', 'point seven five of'),
    ('two hundred and forty thousand', '240,000'),
    ('the St. Lawrence', 'the Saint Lawrence'),
    ('No. 5 was', 'number five was'),
    ('1/2 of', 'half of'),
    ('1/2 of', 'one half of'),
    ('rivalled', 'rivaled'),
    ('year 101', 'year one hundred one'),
    ('1002 men', 'one thousand and two men'),
    ('1002', 'ten oh two'),
    ('12th-century walls', 'twelfth century walls'),
    ('Smith & Sons', 'Smith and Sons'),
    ('$3.50 each', 'three dollars and fifty cents each'),
    ('Dr. Smith', 'Doctor Smith'),
    ('sky line', 'skyline'),
    ('40 to 50', 'forty to fifty'),
    ('1st. Then', 'first. Then'),
    ('141,500,000 miles', '141 million 500 thousand miles'),
)
# Pairs that must stay different, with the kind of difference required (None: any but a spelling variant).
DIFFERENT = (
    ('Cow 6:52 says', 'Cow 52 says', 'number'),
    ('6.52 m', '652 m', 'number'),
    ('Cow 6:52 says', 'Cow 6.53 says', 'number'),
    ('1564 men', '1578 men', 'number'),
    ('320', '3220', 'number'),
    ('165 men', '156 men', 'number'),
    ('-5 degrees', '5 degrees', None),
    ('5 km', '5 miles', None),
    ('can go', "can't go", None),
    ('the 7th', 'the 7', None),
    ('is not here', 'is now here', 'substitution'),
    ('went east', 'went west', 'substitution'),
    ('the man left', 'the men left', 'substitution'),
    ('15 men', '50 men', 'number'),
    ('1,000 men', '1,000,000 men', 'number'),
    ('June 3', 'June 13', 'number'),
    ('$5', '£5', 'number'),
    ('3½ miles', '3 miles', 'number'),
    ('four men', 'for men', 'number'),
    ('Chapter 7', 'Chapter 8', 'number'),
    ('the city behind', 'the Hacidhi behind', 'substitution'),
    ('was not seen', 'was seen', 'missing'),
    ('of the city', 'of city', 'missing'),
    ('5:33', '5:34', 'number'),
    ('eighth century', '1st century', 'number'),
    ('with fear', 'without fear', None),
    ('3.5 miles', '35 miles', 'number'),
    ('punishment.', 'police.', 'substitution'),
    ('5%', '5', None),
    ('1914–18', '1914–80', 'number'),
    ('the U.S. army', 'the army', 'missing'),
    ('he did', 'he did did', 'extra'),
    ('two', 'too', 'number'),
)


def edits(expected, transcript, context=""):
    return equivalence.compare(expected, transcript, context)["edits"]


def kinds(expected, transcript, context=""):
    return [row["kind"] for row in edits(expected, transcript, context)]


class SpokenEquivalenceTests(unittest.TestCase):
    def test_formats_of_one_spoken_value_agree(self):
        for expected, transcript in SAME:
            with self.subTest(expected=expected, transcript=transcript):
                self.assertEqual(edits(expected, transcript), [])

    def test_different_values_never_agree(self):
        for expected, transcript, kind in DIFFERENT:
            with self.subTest(expected=expected, transcript=transcript):
                found = {row["kind"] for row in edits(expected, transcript)} - {"variant"}
                self.assertTrue(found)
                if kind is not None:
                    self.assertIn(kind, found)

    def test_every_number_up_to_2100_reads_back_as_itself_and_not_as_a_neighbour(self):
        for value in range(1, 2101):
            words = " ".join(equivalence.cardinal(value))
            self.assertEqual(edits(f"the {value} men", f"the {words} men"), [], value)
            self.assertIn("number", kinds(f"the {value} men", f"the {value + 1} men"), value)
            self.assertIn("number", kinds(f"the {value + 1} men", f"the {words} men"), value)

    def test_every_chapter_numeral_up_to_100(self):
        numerals = {}
        for a, tens in enumerate(["", "X", "XX", "XXX", "XL", "L", "LX", "LXX", "LXXX", "XC"]):
            for b, ones in enumerate(["", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX"]):
                numerals[10 * a + b] = tens + ones
        for value in range(1, 99):
            self.assertEqual(edits(f"Chapter {numerals[value]}. The sea", f"Chapter {value}. The sea"), [], value)
            self.assertIn("number", kinds(f"Chapter {numerals[value]}. The sea", f"Chapter {value + 1}. The sea"))

    def test_one_missing_word_is_located_however_short(self):
        text = "He walked to the end of the pier and did not look back."
        words = text.split()
        for index in range(len(words)):
            found = edits(text, " ".join(words[:index] + words[index + 1:]))
            self.assertEqual([(row["kind"], row["words"]) for row in found], [("missing", 1)], words[index])
        self.assertEqual([row["where"] for row in edits(text, "walked to the end of the pier and did not look")],
                         ["opening", "closing"])

    def test_repeated_words_are_marked_as_repeats(self):
        for transcript, repeat in (("the old old man sat", True), ("the old man the old man sat", True),
                                   ("the old grey man sat", False)):
            found = edits("the old man sat", transcript)
            self.assertEqual([(row["kind"], row["repeat"]) for row in found], [("extra", repeat)], transcript)

    def test_names_may_be_spelled_differently_and_ordinary_words_may_not(self):
        self.assertEqual(kinds("then Khosrow spoke", "then Khusro spoke"), ["variant"])
        self.assertEqual(kinds("then Varahran spoke", "then Vara Ran spoke"), ["variant"])
        self.assertEqual(kinds("then Khosrow spoke", "then Benjamin spoke"), ["substitution"])
        for expected, heard in (("east", "west"), ("now", "not"), ("claim", "claimed"), ("man", "men")):
            self.assertIn(expected, COMMON)
            self.assertEqual(kinds(f"he said {expected} again", f"he said {heard} again"), ["substitution"])

    def test_context_before_the_piece_is_ignored(self):
        context, piece = "He walked to the pier.", "and did not look back."
        self.assertEqual(edits(piece, "walked to the pier and did not look back", context), [])
        found = edits(piece, "He walked to the pier. Did not look back.", context)
        self.assertEqual([(row["kind"], row["expected"], row["start"], row["where"]) for row in found],
                         [("missing", "and", 0, "opening")])

    def test_differences_beside_a_reformatted_number_are_still_found(self):
        found = edits("In 1914 the 4,000 men left the old town", "In nineteen fourteen 4 thousand men left the town")
        self.assertEqual([(row["kind"], row["expected"]) for row in found], [("missing", "the"), ("missing", "old")])

    def test_bounds_and_empty_input(self):
        with self.assertRaises(ValueError):
            edits(" — ", "words")
        with self.assertRaises(ValueError):
            edits("word " * (equivalence.MAX_UNITS + 1), "word")
        self.assertEqual(kinds("one word", ""), ["missing"])

    def test_the_first_equivalence_version_is_unchanged(self):
        self.assertEqual(narrator_lab_text.equivalence_words("The 7th of May, 5:33"),
                         ["the", "7th", "of", "may", "533"])


if __name__ == "__main__":
    unittest.main()
