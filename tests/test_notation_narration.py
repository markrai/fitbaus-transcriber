import unittest

from transcriber.contract import AudioIdentity, Cue, TranscriptWindow

from transcriber.stem.notation_narration import (
    MAX_GAP_MS, MAX_JOIN_DURATION_MS, NARRATION_NOTATION_VERSION,
    NotationCueSpan, recognize_narration, recognize_window,
)


class NarrationNotationTests(unittest.TestCase):
    def pairs(self, source):
        matches = recognize_narration(source)
        for match in matches:
            self.assertEqual(source[match.start:match.end], match.source_text)
        return [(match.source_text, match.latex) for match in matches]

    def test_ambiguous_ascii_hyphen_admission(self):
        for source in (
            "The survey covered 2011-12.",
            "The novel was named Story-17.",
            "Read the digits as 7-2.",
            "The latter digit order is 7-2.",
            "They counted 40-40s in the next position.",
            "Their numeral was 40-40s, repeated as 40-40s.",
            "7-2",
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_explicit_subtraction_and_signed_numbers_remain(self):
        for source, expected in (
            ("Compute 7-2.", ("7-2", "7-2")),
            ("7-2=5.", ("7-2=5", "7-2=5")),
            ("7 - 2.", ("7 - 2", "7-2")),
            ("7−2.", ("7−2", "7-2")),
            ("The value is -5.", ("-5", "-5")),
            ("The value is negative five.", ("negative five", "-5")),
            ("x equals 7-2.", ("x equals 7-2", "x=7-2")),
            ("x equals -5.", ("x equals -5", "x=-5")),
        ):
            with self.subTest(source=source):
                self.assertIn(expected, self.pairs(source))

    def test_signed_numeric_alternatives(self):
        self.assertEqual(self.pairs("Whether a number is positive five or negative five,"),
                         [("positive five", "+5"), ("negative five", "-5")])
        self.assertEqual(self.pairs("The residual is negative two or positive three."),
                         [("negative two", "-2"), ("positive three", "+3")])
        self.assertEqual(self.pairs("The value is about negative of 5."),
                         [("negative of 5", "-5")])
        self.assertEqual(self.pairs("The negative of 5 people arrived."), [])
        self.assertEqual(self.pairs("The residual is negative of 5 meters."), [])
        self.assertEqual(self.pairs("The survey was positive five or negative five ratings."), [])
        self.assertEqual(self.pairs("The value is positive five or negative five percent."), [])
        self.assertNotIn(("positive five", "+5"),
                         self.pairs("The value is positive five or positive three."))

    def test_detached_quantity_operations(self):
        for source in (
            "Divide by the number of points minus 2.",
            "The total of all observations plus 3.",
            "The length of the path minus 4.",
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])
        self.assertEqual(self.pairs("The number of points. Consider minus 2."),
                         [("minus 2", "-2")])
        self.assertEqual(self.pairs("Average plus 5 and minus 5, and you get 0."),
                         [("Average plus 5 and minus 5, and you get 0", r"\frac{+5-5}{2}=0")])
        self.assertEqual(self.pairs("The number of points minus 2. Then x squared."),
                         [("x squared", "x^{2}")])

    def test_bounded_arithmetic_mean_context(self):
        phrase = "average of one, one, nine, and nine, which is also five"
        self.assertEqual(self.pairs("The mean is the " + phrase + ". Then x squared."),
                         [(phrase, r"\frac{1+1+9+9}{4}=5"), ("x squared", "x^{2}")])
        self.assertEqual(self.pairs("Average plus 7 and minus 7, and you get 1."), [])
        self.assertEqual(self.pairs("Average plus 7 and minus 7, and you get 0 meters."), [])
        self.assertEqual(self.pairs("The average distance was five miles."), [])

    def test_verified_numeric_restatements_in_context(self):
        for phrase, suffix, expected in (
            ("three times a thousand, or three thousand", " square miles.", r"3\times1000=3000"),
            ("2,000 times 3, or 6,000", " square miles.", r"2000\times3=6000"),
            ("two times 3, or six", " cubic metres.", r"2\times3=6"),
            ("0.1 times 0.2, or 0.02", ".", r"0.1\times0.2=0.02"),
        ):
            with self.subTest(phrase=phrase):
                self.assertEqual(self.pairs("The value is about " + phrase + suffix),
                                 [(phrase, expected)])
        for source in (
            "Consider 3 times 5, or 16.", "Consider 3 times 5, or 15%.",
            "Consider 3 times 5, or 15 percent.", "Consider 3 times 5, or 15 years.",
            "Consider 3 times 5, or 15 or 20.", "Consider 3 times 5, or 15, or 20.",
            "Consider 3 times 5, or 15 square miles plus 2.",
            "Consider 3 times 5, or 15 square miles, minus 2.",
            "Consider 3 times 5, or 16 cubic metres plus 2.",
            "Consider x equals 3 times 5, or 15.",
            "Consider 0.1 times 0.2, or 0.020000000000000004.",
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_numeric_restatement_unit_boundary_preserves_independent_expression(self):
        self.assertEqual(self.pairs("Consider 3 times 5, or 15 square miles. Then x squared."),
                         [("3 times 5, or 15", r"3\times5=15"), ("x squared", "x^{2}")])

    def test_power_value_relations_in_context(self):
        for source, phrase, expected in (
            ("The statistic R-squared value is about 0.87.", "R-squared value is about 0.87", r"R^{2}\approx0.87"),
            ("Here R-squared is 0.02.", "R-squared is 0.02", "R^{2}=0.02"),
            ("Our r-squared of 0.87 is quite good.", "r-squared of 0.87", "r^{2}=0.87"),
            ("So r-squared is zero.", "r-squared is zero", "r^{2}=0"),
            ("The R-squared was .88 after all.", "R-squared was .88", "R^{2}=0.88"),
            ("The computed u cubed value was about negative five.", "u cubed value was about negative five", r"u^{3}\approx-5"),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [(phrase, expected)])
        for source in ("The x is five.", "The result is 5 meters.",
                       "Consider x squared is 5 meters.", "Consider x squared is 5%.",
                       "R-squared is about 0.87 percent.", "R-squared was .8.9.",
                       "R-squared of 0.87 is unclear.", "x squared is 5 plus y."):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])
        self.assertEqual(self.pairs("Consider x squared is useful."), [("x squared", "x^{2}")])

    def test_radical_spelling_aliases(self):
        for separator in (" ", "-", "‐", "‑"):
            for name, argument, expected in (
                ("square", "five", r"\sqrt{5}"),
                ("second", "five", r"\sqrt{5}"),
                ("cube", "x", r"\sqrt[3]{x}"),
                ("third", "x", r"\sqrt[3]{x}"),
                ("fourth", "x", r"\sqrt[4]{x}"),
            ):
                phrase = name + separator + "root of " + argument
                with self.subTest(phrase=phrase):
                    self.assertEqual(self.pairs("Take the " + phrase + "."), [(phrase, expected)])

    def test_radical_aliases_abstain_on_prose_and_ambiguous_scope(self):
        for source in (
            "The third root of a tree was damaged.",
            "The second root of the problem is unclear.",
            "The square-rooted plant grew.",
            "The square-root of x plus y.",
            "The cube-root of the issue.",
            "Take the third root of x plus y.",
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_mass_energy_in_ordinary_prose(self):
        for phrase in ("E Equals M C Square", "e equals mc squared", "E=mc²"):
            source = "Einstein's equation " + phrase + " is famous."
            self.assertEqual(self.pairs(source), [(phrase, "E=mc^{2}")])

    def test_multiple_expressions_preserve_surrounding_prose(self):
        text = "📘 Consider x squared plus three x minus two, and then y cubed. The result is unchanged."
        self.assertEqual(self.pairs(text), [
            ("x squared plus three x minus two", "x^{2}+3x-2"),
            ("y cubed", "y^{3}"),
        ])
        first, second = recognize_narration(text)
        self.assertEqual(text[:first.start], "📘 Consider ")
        self.assertEqual(text[first.end:second.start], ", and then ")
        self.assertEqual(text[second.end:], ". The result is unchanged.")

    def test_radical_chain_rule_preserves_differential_factor(self):
        phrase = "d of cosine square root of z equals negative sine square root of z, d of square root of z"
        expected = r"d\left(\cos\left(\sqrt{z}\right)\right)=-\sin\left(\sqrt{z}\right)\times d\left(\sqrt{z}\right)"
        self.assertEqual(self.pairs("We obtain " + phrase + "."), [(phrase, expected)])
        for source in (
            phrase[:-1] + "y.",
            phrase + " plus y.",
            "d of cosine square root of z equals negative sine square root of z, d of the unknown.",
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_compact_fraction_equations_and_radical_denominator_narration(self):
        phrase = "one-half ab equals z"
        self.assertEqual(self.pairs("We obtain " + phrase + "."),
                         [(phrase, r"\frac{1}{2}ab=z")])
        phrase = "d of the square root of z equals dz over the quantity of 2 times the square root of z"
        self.assertEqual(self.pairs("We obtain " + phrase + "."),
                         [(phrase, r"d\left(\sqrt{z}\right)=\frac{dz}{2\times\sqrt{z}}")])
        for source in ("We spent one-half my savings.",
                       "One-half kg equals z.",
                       "The quantity of 2 times the square root of z plus y.",
                       "d of the square root of z plus y."):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_trig_quotient_and_nested_radical_narration(self):
        phrase = "sine capital X divided by sine capital Y equals p over lowercase q"
        self.assertEqual(self.pairs("We obtain " + phrase + "."),
                         [(phrase, r"\frac{\sin\left(X\right)}{\sin\left(Y\right)}=\frac{p}{q}")])
        self.assertEqual(self.pairs("Consider cosine square root of z."),
                         [("cosine square root of z", r"\cos\left(\sqrt{z}\right)")])
        for source in ("We need sine x divided by sine y plus z.",
                       "The cosine square root of x plus y is unclear.",
                       "The cosine square root of the problem is unclear."):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_numeric_ordinal_fraction_equations_and_prose(self):
        phrase = "1 3rd plus 1 6th equals 1 half"
        self.assertEqual(self.pairs("The result is " + phrase + "."),
                         [(phrase, r"\frac{1}{3}+\frac{1}{6}=\frac{1}{2}")])
        for source in ("We stopped at 1 3rd Avenue.", "He finished in 1 4th place.",
                       "The angle was measured. We took 1 3rd Street.",
                       "The equation x equals 2 3rd.", "The result is x equals 1 4th place."):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_fraction_context_in_rotations_and_generalized_solids(self):
        for source, phrase, latex in (
            ("We make a complete turn, so each step is one-third.", "one-third", r"\frac{1}{3}"),
            ("It is one-third that of the generalized cylinder.", "one-third", r"\frac{1}{3}"),
        ):
            with self.subTest(source=source):
                self.assertIn((phrase, latex), self.pairs(source))
        self.assertEqual(self.pairs("The generalized cylinder consists of two halves."), [])

    def test_standalone_fractions_in_mathematical_context(self):
        for source, spoken, latex in (
            ("The angle measures one-fourth.", "one-fourth", r"\frac{1}{4}"),
            ("The ratio becomes exactly one-third.", "one-third", r"\frac{1}{3}"),
            ("The length is one-half.", "one-half", r"\frac{1}{2}"),
            ("The volume is roughly one-third the height times the area.", "one-third", r"\frac{1}{3}"),
            ("7 fifths is too small.", "7 fifths", r"\frac{7}{5}"),
            ("10 sevenths is too large.", "10 sevenths", r"\frac{10}{7}"),
            ("The focal distance is 1-fourth.", "1-fourth", r"\frac{1}{4}"),
            ("The ratio is three halves.", "three halves", r"\frac{3}{2}"),
        ):
            with self.subTest(source=source):
                self.assertIn((spoken, latex), self.pairs(source))

    def test_standalone_fraction_prose_and_counting_stay_unannotated(self):
        for source in (
            "One half of the audience left.",
            "Three quarters of the book remained.",
            "We spent one-third of the budget.",
            "The triangle consists of two halves.",
            "The area was divided into three thirds.",
            "The radius is long. One-third of the guests stayed.",
            "The angle was measured. She took one-third.",
            "She said one-third.",
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_functions_fractions_and_noncanonical_equations(self):
        self.assertEqual(self.pairs("Take the square root of x, followed by y divided by z."),
                         [("square root of x", r"\sqrt{x}"), ("y divided by z", r"\frac{y}{z}")])
        self.assertEqual(self.pairs("We can write x sub two equals seven. This is arbitrary."),
                         [("x sub two equals seven", "x_{2}=7")])
        self.assertEqual(self.pairs("Suppose a squared plus b squared equals c squared."),
                         [("a squared plus b squared equals c squared", "a^{2}+b^{2}=c^{2}")])
        self.assertEqual(self.pairs("The narrator says three plus four equals eight."),
                         [("three plus four equals eight", "3+4=8")])

    def test_ordinary_prose_and_ambiguous_expressions_are_not_salvaged(self):
        for source in (
            "We walk two times a day.",
            "A squared away cabinet is useful.",
            "The square root of the problem is unclear.",
            "It is at least five people.",
            "An ordinary story about infinity.",
            "The result is x to the power of n plus one.",
            "Consider a plus b over c.",
            "Take the square root of x plus y.",
            "We wrote x squared plus.",
            "We wrote x squared, plus y squared.",
            "We wrote x squared. Plus y squared.",
            "We wrote x squared divided.",
            "We wrote x squared squared.",
            "The phrase e equals mc square meters is not an equation.",
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])
        self.assertEqual(self.pairs("We heard x squared and then discussed nothing."), [("x squared", "x^{2}")])
        self.assertEqual(self.pairs("x squared and y squared"), [
            ("x squared", "x^{2}"), ("y squared", "y^{2}"),
        ])

    def test_named_symbols_and_prose_collisions(self):
        from transcriber.stem.tokenizer import GREEK
        from transcriber.stem.notation_latex import LOWER_GREEK
        for name in GREEK:
            with self.subTest(name=name):
                self.assertEqual(self.pairs("Use the Greek letter " + name + "."),
                                 [(name, LOWER_GREEK[name])])
        for source, phrase, latex in (
            ("The value of pi is important.", "pi", r"\pi"),
            ("Consider two pi r.", "two pi r", r"2\pi r"),
            ("Use three theta here.", "three theta", r"3\theta"),
            ("Use capital sigma here.", "capital sigma", r"\Sigma"),
            ("Recall h-bar.", "h-bar", r"\hbar"),
            ("Take π.", "π", r"\pi"),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [(phrase, latex)])
        for source in ("Infinity is a concept.", "An infinity of possibilities.",
                       "The river delta.", "Beta testing.", "An alpha version.",
                       "Not one iota of evidence.", "A gamma ray.",
                       "Omega-3 fatty acids.", "Raspberry Pi.", "Pi Day.",
                       "Life of Pi.", "We ate pie.", "Two beta versions."):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_hyphenated_powers_preserve_conjunctions(self):
        source = "A-Squared and B-Squared and C-Squared"
        self.assertEqual(self.pairs(source), [
            ("A-Squared", "A^{2}"), ("B-Squared", "B^{2}"), ("C-Squared", "C^{2}"),
        ])
        first, second, third = recognize_narration(source)
        self.assertEqual(source[first.end:second.start], " and ")
        self.assertEqual(source[second.end:third.start], " and ")
        self.assertEqual(self.pairs("Consider x-cubed plus y-squared."), [
            ("x-cubed plus y-squared", "x^{3}+y^{2}"),
        ])
        for prose in ("A-squared away cabinet.", "A-squaredness is not a formula.",
                      "The square-rooted plant."):
            self.assertEqual(self.pairs(prose), [])

    def test_expanded_notation_and_prose_guards(self):
        for source, phrase, latex in (
            ("Consider f double prime.", "f double prime", r"f^{\prime\prime}"),
            ("The angle is ninety degrees.", "ninety degrees", r"90^{\circ}"),
            ("The angle is 90°.", "90°", r"90^{\circ}"),
            ("Consider e to the negative x.", "e to the negative x", "e^{-x}"),
            ("Take the fourth root of x.", "fourth root of x", r"\sqrt[4]{x}"),
            ("Take the absolute value of x.", "absolute value of x", r"\left|x\right|"),
            ("We have x approximately equals y.", "x approximately equals y", r"x\approx y"),
            ("Take sine squared theta.", "sine squared theta", r"\sin^{2}\left(\theta\right)"),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [(phrase, latex)])
        for source in ("A prime example.", "A prime number.", "It is ninety degrees outside.",
                       "It is 90 degrees Fahrenheit.", "The temperature is 90 degrees.",
                       "The absolute value of a property.", "Take the fourth root of x squared plus y.",
                       "We have x to the negative n plus one.", "We have sine squared theta plus y."):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_indefinite_integral_narration(self):
        for source, phrase, latex in (
            ("Take the integral of x squared dx.", "the integral of x squared dx", r"\int x^{2}\,dx"),
            ("The integral of dx over x.", "The integral of dx over x", r"\int\frac{dx}{x}"),
            ("Consider the integral of the square root of the quantity 1 plus x squared, dx.",
             "the integral of the square root of the quantity 1 plus x squared, dx", r"\int\sqrt{1+x^{2}}\,dx"),
            ("Take the integral of x to the power of m dx.", "the integral of x to the power of m dx", r"\int x^{m}\,dx"),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [(phrase, latex)])
        for source in ("The integral of x squared.", "The integral of the problem.",
                       "The integral of x dx from zero to one.",
                       "The integral of dx squared plus dy squared.",
                       "The integral of x dx dy.",
                       "The integral of x squared dx equals one-third x cubed plus constant."):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_scientific_literals_and_spoken_ten_products(self):
        for source, phrase, latex in (
            ("The result is 1.602e-19.", "1.602e-19", r"1.602\times10^{-19}"),
            ("We have x equals 1e-3.", "x equals 1e-3", r"x=1\times10^{-3}"),
            ("Use 2.5E+6.", "2.5E+6", r"2.5\times10^{6}"),
            ("Consider three times ten to the eighth.", "three times ten to the eighth", r"3\times10^{8}"),
            ("Use six point two times ten to the negative fifth.", "six point two times ten to the negative fifth", r"6.2\times10^{-5}"),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [(phrase, latex)])
        for source in ("Model 1E-3 was discontinued.", "Version 2.5e3 is available.",
                       "We have x equals 1e-3kg.", "We have x equals 1e--3.",
                       "We have x equals 1e-3.5.", "We have x equals 1e-1000.",
                       "We have x equals 1,000e-3.", "We have x equals 1e-3%.",
                       "We have x equals 1e-3,000.", "We have x equals 1e-.",
                       "We have x equals 1E3.", "We have x to the fifth."):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_numeric_phrases_are_atomic(self):
        for source, phrase, latex in (
            ("We have pi equals three point one four.", "pi equals three point one four", r"\pi=3.14"),
            ("The result is x equals one hundred and five.", "x equals one hundred and five", "x=105"),
            ("Take x equals one half.", "x equals one half", r"x=\frac{1}{2}"),
            ("Use the fraction three quarters.", "three quarters", r"\frac{3}{4}"),
            ("The angle is forty-five degrees.", "forty-five degrees", r"45^{\circ}"),
            ("We have x equals 1,000.", "x equals 1,000", "x=1000"),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [(phrase, latex)])
        for source in ("We have x equals three point fourteen.", "We have x equals three point.",
                       "We have x equals one and a half.", "We have x equals one and two thirds.",
                       "We have x equals two third.", "We have x equals one half of y.",
                       "We have x equals one percent.", "We have x equals a hundred.",
                       "We have x equals 1,00.", "We have x equals 1, 000.",
                       "We have x equals 3.14.15.", "We have x equals one and 1/2.",
                       "We have x equals 1E3.",
                       "We have x equals 1%.", "We have x equals 1:2.",
                       "We have x equals 1, 000 plus y.", "We walked one hundred miles.",
                       "One half of the audience left.", "Three quarters of the book remained.",
                       "Three point five was the rating.", "Forty-five degrees outside."):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])
        self.assertEqual(self.pairs("At this point x squared."), [("x squared", "x^{2}")])
        self.assertEqual(self.pairs("x equals one and y equals two"), [
            ("x equals one", "x=1"), ("y equals two", "y=2"),
        ])

    def test_completeness_regressions_from_mathematical_narration(self):
        for source, spoken, tex in (
            ("Then each triangle will have area 1 half h times s.", "1 half h times s", r"\frac{1}{2}h\times s"),
            ("The area of the polygon is one-half H times S times N.", "one-half H times S times N", r"\frac{1}{2}H\times S\times N"),
            ("A equals one-half R times C.", "A equals one-half R times C", r"A=\frac{1}{2}R\times C"),
            ("We can combine this with v equals four-thirds pi r cubed.", "v equals four-thirds pi r cubed", r"v=\frac{4}{3}\pi r^{3}"),
            ("Here I prefer to use the equation y equals one-half x squared.", "y equals one-half x squared", r"y=\frac{1}{2}x^{2}"),
            ("This gives c-squared equals a-squared plus b-squared minus 2bx.", "c-squared equals a-squared plus b-squared minus 2bx", "c^{2}=a^{2}+b^{2}-2bx"),
            ("Consider A-Squared and B-Squared and C-Squared.", "A-Squared", "A^{2}"),
        ):
            with self.subTest(source=source):
                self.assertIn((spoken, tex), self.pairs(source))
        for source in (
            "The quantity of d minus one-half plus x.",
            "d of 2 pi r-h plus 2 pi r-squared equals 0.",
            "c-squared equals the quantity of b-x-squared plus a-squared minus x-squared.",
            "x equals 2kg.", "x equals 2pm.", "x equals 2cat.", "x equals 2Hz.",
            "x equals 2Pa.", "x equals 2kW.", "x equals 2mA.",
            "Take the integral of the square root of x.",
            "Take the reciprocal of the square root of x.",
            "x equals 0, 1, 3, 2, 5, 6, 4.", "n equals 2, 3, 4, etc.",
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_spoken_scope_preserves_full_source(self):
        for source, spoken, tex in (
            ("The quantity of d minus one-half squared equals five-fourths.",
             "The quantity of d minus one-half squared equals five-fourths",
             r"\left(d-\frac{1}{2}\right)^{2}=\frac{5}{4}"),
            ("How should we define something like a to the 3 fourths power?",
             "a to the 3 fourths power", r"a^{\frac{3}{4}}"),
            ("The result is 10 to the 3rd power.", "10 to the 3rd power", "10^{3}"),
            ("It must be the fourth root of a cubed.", "fourth root of a cubed", r"\sqrt[4]{a^{3}}"),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [(spoken, tex)])
        for source in ("The quantity of b-x-squared plus a-squared minus x-squared.",
                       "The reciprocal of the eighth root of 2 cubed.",
                       "The quantity x plus y minus z.",
                       "The first power tool is useful."):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_function_composition_retains_source_and_scope(self):
        for source, spoken, expected in (
            ("Our formula now reads c-squared equals a-squared plus b-squared minus 2ab, cosine, capital C.",
             "c-squared equals a-squared plus b-squared minus 2ab, cosine, capital C",
             r"c^{2}=a^{2}+b^{2}-2ab\cos\left(C\right)"),
            ("The cosine of negative 45 degrees.", "cosine of negative 45 degrees", r"\cos\left(-45^{\circ}\right)"),
            ("The sine of 45 degrees is about 0.7071.", "sine of 45 degrees is about 0.7071",
             r"\sin\left(45^{\circ}\right)\approx0.7071"),
            ("We get d of pi r-squared h equals 0.", "d of pi r-squared h equals 0",
             r"d\left(\pi r^{2}h\right)=0"),
            ("Modify my guess to four-thirds x cubed.", "four-thirds x cubed", r"\frac{4}{3}x^{3}"),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [(spoken, expected)])
        for source in ("d of x plus y equals 0.", "d of 2 pi r-h plus 2 pi r-squared equals 0.",
                       "The temperature is 45 degrees.", "It is about 45 degrees.",
                       "Sine of 45 degrees Celsius.", "x equals 2ab, cosine, y.",
                       "x equals 2ab, cosine, capital C.", "sine of 45 degrees is about."):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_calculus_quantities_from_measurement(self):
        for source, spoken, tex in (
            ("Consider ΔA equals 2x Δy.", "ΔA equals 2x Δy", r"\Delta A=2x\Delta y"),
            ("Consider δA equals 2x δy.", "δA equals 2x δy", r"\delta A=2x\delta y"),
            ("The differential equation dA equals 2 pi r dr.", "dA equals 2 pi r dr",
             r"dA=2\pi rdr"),
            ("In essence, our rectangular approximation delta A is approximately equal to 2x delta y",
             "delta A is approximately equal to 2x delta y", r"\delta A\approx2x\delta y"),
            ("The Pythagorean relation gives delta L squared is approximately equal to delta X squared plus delta Y squared.",
             "delta L squared is approximately equal to delta X squared plus delta Y squared",
             r"\left(\delta L\right)^{2}\approx\left(\delta X\right)^{2}+\left(\delta Y\right)^{2}"),
            ("We get dL squared equals dx squared plus dy squared.",
             "dL squared equals dx squared plus dy squared",
             r"\left(dL\right)^{2}=\left(dx\right)^{2}+\left(dy\right)^{2}"),
            ("So we can rewrite our equation as dA equals d of four-thirds x cubed.",
             "dA equals d of four-thirds x cubed", r"dA=d\left(\frac{4}{3}x^{3}\right)"),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [(spoken, tex)])
        for source in ("The river delta.", "Delta Airlines.", "We use 2dL of water.",
                       "Consider ΔArea equals Δy.", "Consider Δα equals Δy.",
                       "The value equals 2dL.", "We have dV equals zero.",
                       "A delta wing aircraft.", "differential of x plus y.",
                       "d of 2 pi r-h plus 2 pi r-squared equals 0."):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_precision_audit_suppresses_incomplete_narration(self):
        for source in (
            "The angle has a sine of four-fifths and a cosine of three-fifths.",
            "d of cosine w equals negative sine w, dw.",
            "x squared plus y squared close parentheses",
            "open parentheses x squared plus y squared",
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])
        for source, expected in (
            ("c squared equals a squared plus b squared minus 2ab asterisk.", r"c^{2}=a^{2}+b^{2}-2ab\ast"),
            ("open parentheses x squared plus y squared close parentheses", r"\left(x^{2}+y^{2}\right)"),
            ("a cosine t", r"a\cos\left(t\right)"),
            ("x equals a sine of t", r"x=a\sin\left(t\right)"),
            ("c squared equals a squared plus b squared minus 2ab.", "c^{2}=a^{2}+b^{2}-2ab"),
            ("d of cosine w equals negative sine w.", r"d\left(\cos\left(w\right)\right)=-\sin\left(w\right)"),
            ("open parenthesis x plus y close parenthesis squared", r"\left(x+y\right)^{2}"),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [(source.rstrip("."), expected)])

    def test_bounded_additions_in_narration(self):
        for source, spoken, expected in (
            ("We obtain x-dot, y-dot, z-dot.", "x-dot", r"\dot{x}"),
            ("Consider x double dot equals y.", "x double dot equals y", r"\ddot{x}=y"),
            ("The result is 2 to the zeroth power.", "2 to the zeroth power", "2^{0}"),
            ("Consider exponential of x.", "exponential of x", r"\exp\left(x\right)"),
            ("Consider pi times the quantity of capital R squared minus lowercase r squared.",
             "pi times the quantity of capital R squared minus lowercase r squared", r"\pi\times\left(R^{2}-r^{2}\right)"),
        ):
            with self.subTest(source=source):
                self.assertIn((spoken, expected), self.pairs(source))
        for source in ("There is a dot on the page.", "This has an asterisk.",
                       "The quantity x plus y times z.", "The quantity x squared plus y."):
            with self.subTest(source=source):
                self.assertEqual(self.pairs(source), [])

    def test_bounds_and_determinism(self):
        for source in (None, 4, "x" * 32769, "x\x00", "\ud800"):
            with self.subTest(source_type=type(source).__name__), self.assertRaises(ValueError):
                recognize_narration(source)
        self.assertEqual(self.pairs("x squared\n y cubed"), [("x squared", "x^{2}"), ("y cubed", "y^{3}")])
        text = "The answer is x squared."
        self.assertEqual(recognize_narration(text), recognize_narration(text))


class CueNotationTests(unittest.TestCase):
    identity = AudioIdentity("home", "book", "a" * 64)

    def window(self, *texts, gap=100, duration=1000):
        cues = tuple(Cue(i * (duration + gap), i * (duration + gap) + duration, text)
                     for i, text in enumerate(texts))
        return TranscriptWindow(self.identity, 0, 300000, cues)

    def matches(self, *texts, **kwargs):
        window = self.window(*texts, **kwargs)
        result = recognize_window(window)
        self.assertEqual(result.book_key, self.identity.cache_key())
        self.assertEqual(result.policy_version, NARRATION_NOTATION_VERSION)
        self.assertEqual((result.window_start_ms, result.window_end_ms), (0, 300000))
        for match in result.matches:
            for part in match.spans:
                cue = window.cues[part.cue_index]
                self.assertEqual(cue.text[part.start:part.end], part.source_text)
                self.assertEqual((part.start_ms, part.end_ms), (cue.start_ms, cue.end_ms))
        return result.matches

    def test_arithmetic_mean_cue_boundaries(self):
        left = "The result is the average of one, one, nine, and nine,"
        right = "which is also five."
        matches = self.matches(left, right)
        self.assertEqual([m.latex for m in matches], [r"\frac{1+1+9+9}{4}=5"])
        self.assertEqual([p.source_text for p in matches[0].spans],
                         ["average of one, one, nine, and nine,", "which is also five"])
        self.assertEqual(self.matches(left, right, gap=MAX_GAP_MS + 1), ())
        self.assertEqual(self.matches(left, "which is also six."), ())
        current = TranscriptWindow(self.identity, 0, 300000, (
            Cue(295000, 300000, left),
        ))
        following = TranscriptWindow(self.identity, 300000, 600000, (
            Cue(300000, 305000, right),
        ))
        self.assertEqual(recognize_window(current, following).matches, ())
        self.assertEqual(recognize_window(following, preceding_window=current).matches, ())

    def test_signed_scalar_and_quantity_cue_boundaries(self):
        matches = self.matches("The residual is about negative", "of 5,")
        self.assertEqual([m.latex for m in matches], ["-5"])
        self.assertEqual([p.source_text for p in matches[0].spans], ["negative", "of 5"])
        self.assertEqual(self.matches("The residual is about negative", "of 5,",
                                      gap=MAX_GAP_MS + 1), ())
        self.assertEqual(self.matches("Divide by the number of points", "minus 2."), ())
        self.assertEqual(self.matches("The residual is about negative of", "5 meters."), ())
        current = TranscriptWindow(self.identity, 0, 300000, (
            Cue(295000, 300000, "The residual is about negative"),
        ))
        following = TranscriptWindow(self.identity, 300000, 600000, (
            Cue(300000, 305000, "of 5,"),
        ))
        self.assertEqual(recognize_window(current, following).matches, ())
        self.assertEqual(recognize_window(following, preceding_window=current).matches, ())

    def test_verified_numeric_restatement_cue_boundaries(self):
        for left, right, expected, spans in (
            ("The area is about three times a thousand,", "or three thousand square miles.",
             r"3\times1000=3000", ["three times a thousand,", "or three thousand"]),
            ("The area is about 2,000 times 3,", "or 6,000 square miles.",
             r"2000\times3=6000", ["2,000 times 3,", "or 6,000"]),
            ("The value is 3 times 5, or", "15.",
             r"3\times5=15", ["3 times 5, or", "15"]),
        ):
            with self.subTest(left=left, right=right):
                matches = self.matches(left, right)
                self.assertEqual([m.latex for m in matches], [expected])
                self.assertEqual([p.source_text for p in matches[0].spans], spans)
                self.assertEqual(self.matches(left, right, gap=MAX_GAP_MS + 1), ())
        self.assertEqual(self.matches("The value is 3 times 5,", "or 16."), ())
        self.assertEqual(self.matches("The value is 3 times 5,", "or 15 percent."), ())
        self.assertEqual(self.matches("The area is 3 times 5,", "or 15 square miles", "plus 2."), ())
        current = TranscriptWindow(self.identity, 0, 300000, (
            Cue(295000, 300000, "The value is 3 times 5,"),
        ))
        following = TranscriptWindow(self.identity, 300000, 600000, (
            Cue(300000, 305000, "or 15."),
        ))
        self.assertEqual(recognize_window(current, following).matches, ())
        self.assertEqual(recognize_window(following, preceding_window=current).matches, ())

    def test_power_value_relation_cue_boundaries(self):
        for left, right in (("The R-squared", "value is about 0.87."),
                            ("The R-squared value is", "about 0.87."),
                            ("The R-squared was", ".87.")):
            with self.subTest(left=left, right=right):
                matches = self.matches(left, right)
                expected = "R^{2}=0.87" if left.endswith("was") else r"R^{2}\approx0.87"
                self.assertEqual([m.latex for m in matches], [expected])
                self.assertEqual(len(matches[0].spans), 2)
                self.assertEqual(self.matches(left, right, gap=MAX_GAP_MS + 1), ())
        current = TranscriptWindow(self.identity, 0, 300000, (
            Cue(295000, 300000, "The R-squared"),
        ))
        following = TranscriptWindow(self.identity, 300000, 600000, (
            Cue(300000, 305000, "value is about 0.87."),
        ))
        self.assertEqual(recognize_window(current, following).matches, ())
        self.assertEqual(recognize_window(following, preceding_window=current).matches, ())

    def test_radical_chain_rule_across_cues_and_windows(self):
        first = "d of cosine square root of z equals negative sine square root of z,"
        second = "d of square root of z."
        matches = self.matches(first, second)
        self.assertEqual([m.latex for m in matches],
                         [r"d\left(\cos\left(\sqrt{z}\right)\right)=-\sin\left(\sqrt{z}\right)\times d\left(\sqrt{z}\right)"])
        self.assertEqual([s.source_text for s in matches[0].spans], [first, second[:-1]])
        self.assertEqual(self.matches(first, "d of square root of y."), ())
        prior = TranscriptWindow(self.identity, 0, 300000, (Cue(298000, 299900, first),))
        current = TranscriptWindow(self.identity, 300000, 600000, (Cue(300000, 302000, second),))
        self.assertEqual(recognize_window(prior, following_window=current).matches, ())
        self.assertEqual(recognize_window(current, preceding_window=prior).matches, ())

    def test_radical_differential_quotient_across_cues(self):
        matches = self.matches("d of the square root of z equals",
                               "dz over the quantity of 2 times the square root of z.")
        self.assertEqual([m.latex for m in matches],
                         [r"d\left(\sqrt{z}\right)=\frac{dz}{2\times\sqrt{z}}"])
        self.assertEqual([s.source_text for s in matches[0].spans],
                         ["d of the square root of z equals",
                          "dz over the quantity of 2 times the square root of z"])
        self.assertEqual(self.matches("d of the square root of z equals",
                                      "dz over the quantity of 2 times the square root of z.",
                                      gap=MAX_GAP_MS + 1), ())

    def test_trigonometric_quotient_across_cues(self):
        matches = self.matches("Sine capital X divided by sine capital Y",
                               "equals p over lowercase q.")
        self.assertEqual([m.latex for m in matches],
                         [r"\frac{\sin\left(X\right)}{\sin\left(Y\right)}=\frac{p}{q}"])
        self.assertEqual([s.source_text for s in matches[0].spans],
                         ["Sine capital X divided by sine capital Y", "equals p over lowercase q"])
        self.assertEqual(self.matches("Sine capital X divided by sine capital Y",
                                      "equals p over lowercase q.", gap=MAX_GAP_MS + 1), ())

    def test_numeric_ordinal_denominator_across_cues(self):
        matches = self.matches("The result is 1", "3rd plus 1 6th equals 1 half.")
        self.assertEqual([m.latex for m in matches], [r"\frac{1}{3}+\frac{1}{6}=\frac{1}{2}"])
        self.assertEqual([s.source_text for s in matches[0].spans],
                         ["1", "3rd plus 1 6th equals 1 half"])
        self.assertEqual(self.matches("The result is 1", "3rd plus 1 6th equals 1 half.",
                                      gap=MAX_GAP_MS + 1), ())

    def test_standalone_fraction_restatement_needs_adjacent_context(self):
        matches = self.matches("The angles of the triangle are equal,",
                               "in other words, one-third.")
        self.assertEqual([m.latex for m in matches], [r"\frac{1}{3}"])
        self.assertEqual(matches[0].spans[0].cue_index, 1)
        self.assertEqual(self.matches("The angles of the triangle are equal.",
                                      "in other words, one-third."), ())
        self.assertEqual(self.matches("The angles of the triangle are equal,",
                                      "in other words, one-third.", gap=MAX_GAP_MS + 1), ())
        self.assertEqual(self.matches("The guests left early,",
                                      "in other words, one-third."), ())

    def test_standalone_fraction_restatement_across_window_boundary(self):
        prior = TranscriptWindow(self.identity, 0, 300000,
                                 (Cue(298000, 299900, "The angles of the triangle are equal,"),))
        current = TranscriptWindow(self.identity, 300000, 600000,
                                   (Cue(300000, 302000, "in other words, one-third."),))
        self.assertEqual(recognize_window(current).matches, ())
        matches = recognize_window(current, preceding_window=prior).matches
        self.assertEqual([m.latex for m in matches], [r"\frac{1}{3}"])
        self.assertEqual(matches[0].spans[0].source_text, "one-third")

    def test_split_integral_marker_does_not_swallow_preceding_equations(self):
        matches = self.matches(
            "Rewrite p equals one half times the",
            "quantity a plus b, q equals one half times the quantity a minus b, then take the integral",
            "of S dT equals the integral of one-fourth times the quantity U plus V d the quantity",
            "U minus V, which equals one-fourth times the integral U dU minus U dV plus V dU minus V",
            "dv. Continue.",
        )
        self.assertEqual([m.latex for m in matches],
                         [r"p=\frac{1}{2}\times\left(a+b\right)",
                          r"q=\frac{1}{2}\times\left(a-b\right)"])
        self.assertEqual([s.cue_index for s in matches[0].spans], [0, 1])
        self.assertEqual([s.cue_index for s in matches[1].spans], [1])

    def test_split_integral_marker_without_prior_expression_still_joins(self):
        matches = self.matches("Take the integral", "of x squared dx.")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].latex, r"\int x^{2}\,dx")
        self.assertEqual([s.source_text for s in matches[0].spans],
                         ["the integral", "of x squared dx"])

    def test_signed_symbol_followed_by_differential_is_incomplete(self):
        self.assertEqual(self.matches("Consider minus V", "dv."), ())
        matches = self.matches("Consider minus V.", "dv.")
        self.assertEqual([m.latex for m in matches], ["-V"])

    def test_compound_function_cue_provenance(self):
        matches = self.matches("We get x to the power of m equals", "exponentiation of m times log of x.")
        self.assertEqual([m.latex for m in matches], [r"x^{m}=\exp\left(m\times\log\left(x\right)\right)"])
        self.assertEqual([s.source_text for s in matches[0].spans],
                         ["x to the power of m equals", "exponentiation of m times log of x"])
        self.assertEqual(self.matches("We get x to the power of m equals",
                                      "exponentiation of m times log of x.", gap=MAX_GAP_MS + 1), ())
        matches = self.matches("Then log of exponentiation of x equals exponentiation of log of x",
                               "which equals x", "because the operations are inverse.")
        self.assertEqual([m.latex for m in matches],
                         [r"\log\left(\exp\left(x\right)\right)=\exp\left(\log\left(x\right)\right)=x"])
        self.assertEqual([s.cue_index for s in matches[0].spans], [0, 1])
        matches = self.matches("Consider L of ab equals L of a plus L of b.")
        self.assertEqual([m.latex for m in matches], [r"L\left(ab\right)=L\left(a\right)+L\left(b\right)"])
        for text in ("The log of x plus y.", "Consider exponentiation of m times log of x.",
                     "We use L of ab."):
            self.assertEqual(self.matches(text), ())

    def test_bounded_differential_cue_provenance(self):
        matches = self.matches("We obtain dA equals", "LdW.")
        self.assertEqual([m.latex for m in matches], ["dA=LdW"])
        self.assertEqual([s.source_text for s in matches[0].spans], ["dA equals", "LdW"])
        self.assertEqual(self.matches("We obtain dA equals", "LdW.", gap=MAX_GAP_MS + 1), ())
        matches = self.matches("Consider dx over dy.")
        self.assertEqual([m.latex for m in matches], [r"\frac{dx}{dy}"])
        matches = self.matches("Then udv plus vdu equals 0.")
        self.assertEqual([m.latex for m in matches], ["udv+vdu=0"])
        for text in ("The code is LdW.", "The ads equals zero.", "We have dx plus dy."):
            self.assertEqual(self.matches(text), ())

    def test_log_orthographic_aliases_preserve_cue_provenance(self):
        for source, phrase, latex in (
            ("Consider natural‑log of x.", "natural‑log of x", r"\ln\left(x\right)"),
            ("Take logarithm of x.", "logarithm of x", r"\log\left(x\right)"),
            ("We have log-base two of eight equals three.", "log-base two of eight equals three",
             r"\log_{2}\left(8\right)=3"),
        ):
            matches = self.matches(source)
            self.assertEqual([m.latex for m in matches], [latex])
            self.assertEqual([part.source_text for part in matches[0].spans], [phrase])
        matches = self.matches("Take logarithm‑base 5", "of 1 over 25 equals negative 2.")
        self.assertEqual([m.latex for m in matches], [r"\log_{5}\left(\frac{1}{25}\right)=-2"])
        self.assertEqual([part.source_text for part in matches[0].spans],
                         ["logarithm‑base 5", "of 1 over 25 equals negative 2"])
        self.assertEqual(self.matches("Take logarithm‑base 5", "of 1 over 25 equals negative 2.",
                                      gap=MAX_GAP_MS + 1), ())
        for source in ("Keep a natural log of data.", "The logarithm of the value.",
                       "A natural-logarithmic scale.", "The log-based model is ready.",
                       "The natural log of x plus y.", "The sign of x.", "The pie is delicious."):
            self.assertEqual(self.matches(source), ())

    def test_explicit_logarithm_cue_provenance(self):
        matches = self.matches("Take log base 5", "of 1 over 25 equals negative 2.")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].latex, r"\log_{5}\left(\frac{1}{25}\right)=-2")
        self.assertEqual([s.source_text for s in matches[0].spans],
                         ["log base 5", "of 1 over 25 equals negative 2"])
        self.assertEqual(self.matches("Take log base 5", "of 1 over 25 equals negative 2.",
                                      gap=MAX_GAP_MS + 1), ())
        matches = self.matches("We write log of xy equals", "log of x plus log of y.")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].latex, r"\log\left(xy\right)=\log\left(x\right)+\log\left(y\right)")
        matches = self.matches("Take log of exponentiation of x.")
        self.assertEqual([m.latex for m in matches], [r"\log\left(\exp\left(x\right)\right)"])
        for text in ("Keep a log of data.", "The log of x plus y.", "The log base 5 is missing."):
            self.assertEqual(self.matches(text), ())

    def test_integral_cue_provenance(self):
        matches = self.matches("The integral of y dx", "equals the integral of dx over x.")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].latex, r"\int y\,dx=\int\frac{dx}{x}")
        self.assertEqual([part.source_text for part in matches[0].spans],
                         ["The integral of y dx", "equals the integral of dx over x"])
        matches = self.matches("Take the integral of x squared,", "dx.")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].latex, r"\int x^{2}\,dx")
        self.assertEqual((matches[0].start_ms, matches[0].end_ms), (0, 2100))
        self.assertEqual(self.matches("Take the integral of x squared,", "dx.", gap=MAX_GAP_MS + 1), ())

    def test_scientific_notation_preserves_cue_provenance(self):
        matches = self.matches("The result is x equals", "1.602e-19.")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].latex, r"x=1.602\times10^{-19}")
        self.assertEqual([span.source_text for span in matches[0].spans],
                         ["x equals", "1.602e-19"])
        self.assertEqual((matches[0].start_ms, matches[0].end_ms), (0, 2100))
        matches = self.matches("Use three times ten to the", "eighth.")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].latex, r"3\times10^{8}")

    def test_hyphenated_root_across_cues_preserves_source_spans(self):
        matches = self.matches("Take the cube-root", "of x.")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].latex, r"\sqrt[3]{x}")
        self.assertEqual([span.source_text for span in matches[0].spans],
                         ["cube-root", "of x"])
        self.assertEqual(self.matches("Take the cube-root", "of x.", gap=MAX_GAP_MS + 1), ())

    def test_cross_cue_math_with_prose_at_both_edges(self):
        one = "Consider x squared plus"
        two = " y squared equals r squared, which is a circle."
        matches = self.matches(one, two)
        self.assertEqual(len(matches), 1)
        match = matches[0]
        self.assertEqual(match.latex, "x^{2}+y^{2}=r^{2}")
        self.assertEqual(match.spans, (
            NotationCueSpan(0, len("Consider "), len(one), 0, 1000, "x squared plus"),
            NotationCueSpan(1, 1, two.index(","), 1100, 2100, "y squared equals r squared"),
        ))
        self.assertEqual((match.start_ms, match.end_ms), (0, 2100))

    def test_three_cues_and_split_operators(self):
        cases = (
            (("x squared", "plus y squared equals", "r squared."), "x^{2}+y^{2}=r^{2}"),
            (("Einstein said E equals", "M C", "square in this example."), "E=mc^{2}"),
            (("E equals M", "C", "square."), "E=mc^{2}"),
            (("E equals M", "C squared."), "E=mc^{2}"),
            (("x is greater", "than or equal to zero."), r"x\geq0"),
            (("x", "squared."), "x^{2}"),
            (("x divided", "by y."), r"\frac{x}{y}"),
        )
        for texts, expected in cases:
            with self.subTest(texts=texts):
                matches = self.matches(*texts)
                self.assertEqual(len(matches), 1)
                self.assertEqual(matches[0].latex, expected)
                self.assertEqual(len(matches[0].spans), len(texts))

    def test_split_number_phrases_are_joined_or_withheld(self):
        for texts, expected in (
            (("x equals one", "hundred and five."), "x=105"),
            (("pi equals three point", "one four."), r"\pi=3.14"),
            (("x equals one", "half."), r"x=\frac{1}{2}"),
            (("x equals three point one", "four."), "x=3.14"),
        ):
            with self.subTest(texts=texts):
                matches = self.matches(*texts)
                self.assertEqual(len(matches), 1)
                self.assertEqual(matches[0].latex, expected)
                self.assertEqual(len(matches[0].spans), 2)
        self.assertEqual(self.matches("x equals three point", "fourteen."), ())
        self.assertEqual(self.matches("x equals one", "half.", gap=MAX_GAP_MS + 1), ())
        self.assertEqual(self.matches("x equals one", "and a half."), ())

    def test_precision_audit_cue_and_window_boundaries(self):
        self.assertEqual(self.matches("close parentheses which equals open parentheses open parentheses",
                                      "a squared plus 2ac plus c squared minus b squared times b squared",
                                      "close parentheses, close parentheses"), ())
        self.assertEqual(self.matches("d of cosine w equals negative sine w,", "dw."), ())
        self.assertEqual(self.matches("c squared equals a squared plus b squared minus 2ab", "asterisk."), ())
        current = TranscriptWindow(self.identity, 0, 300000, (
            Cue(290000, 294000, "x squared."),
            Cue(295000, 300000, "the quantity of 1 plus o squared"),
        ))
        following = TranscriptWindow(self.identity, 300000, 600000, (
            Cue(300000, 305000, "minus 1, all divided by O."),
            Cue(306000, 308000, "Consider y squared."),
        ))
        self.assertEqual([m.latex for m in recognize_window(current, following).matches], ["x^{2}"])
        self.assertEqual([m.latex for m in recognize_window(following, preceding_window=current).matches], ["y^{2}"])
        prefix = TranscriptWindow(self.identity, 0, 300000, (
            Cue(295000, 300000, "open parentheses open parentheses"),
        ))
        interior = TranscriptWindow(self.identity, 300000, 600000, (
            Cue(300000, 305000, "x squared plus y squared"),
            Cue(306100, 308000, "Consider z squared."),
        ))
        self.assertEqual([m.latex for m in recognize_window(interior, preceding_window=prefix).matches], ["z^{2}"])

    def test_exponent_restart_withholds_only_the_incomplete_expression(self):
        current = TranscriptWindow(self.identity, 0, 300000, (
            Cue(290000, 294000, "x squared."),
            Cue(295000, 300000, "48,597 is approximately equal to 10 to the power of 1."),
        ))
        following = TranscriptWindow(self.identity, 300000, 600000, (
            Cue(300000, 305000, "power of 4.6866, and we get y squared."),
        ))
        self.assertEqual([m.latex for m in recognize_window(current, following).matches], ["x^{2}"])
        self.assertEqual([m.latex for m in recognize_window(following).matches], ["y^{2}"])
        self.assertEqual(len(recognize_window(current).matches), 2)
        self.assertEqual(self.matches("x equals 10 to the power of 1.", "power of 4.5."), ())
        matches = self.matches("c-squared equals a-squared plus b-squared minus 2ab,",
                               "cosine, capital C.")
        self.assertEqual([m.latex for m in matches], [r"c^{2}=a^{2}+b^{2}-2ab\cos\left(C\right)"])
        self.assertEqual(self.matches("c-squared equals a-squared plus b-squared minus 2ab,",
                                      "cosine, capital C.", gap=MAX_GAP_MS + 1), ())
        self.assertEqual([m.latex for m in self.matches("x equals 10 to the power of 1.", "Now y squared.")],
                         ["x=10^{1}", "y^{2}"])

    def test_quantity_scope_across_cues(self):
        matches = self.matches("s equals one half times the", "quantity u plus v.")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].latex, r"s=\frac{1}{2}\times\left(u+v\right)")
        self.assertEqual([span.source_text for span in matches[0].spans],
                         ["s equals one half times the", "quantity u plus v"])
        self.assertEqual(self.matches("s equals one half times the", "quantity u plus v.",
                                      gap=MAX_GAP_MS + 1), ())

    def test_law_of_cosines_across_cues(self):
        matches = self.matches("c-squared equals a-squared", "plus b-squared minus 2ab cosine capital C remains valid.")
        self.assertEqual([m.latex for m in matches], [r"c^{2}=a^{2}+b^{2}-2ab\cos\left(C\right)"])
        self.assertEqual(len(matches[0].spans), 2)

    def test_independent_cues_are_not_multiplied_or_duplicated(self):
        matches = self.matches("Consider x squared.", "We also have y cubed.", "z squared", "w cubed")
        self.assertEqual([m.latex for m in matches], ["x^{2}", "y^{3}", "z^{2}", "w^{3}"])
        self.assertEqual([m.spans[0].cue_index for m in matches], [0, 1, 2, 3])

    def test_linked_runs_fail_closed_at_limits_and_sentence_boundaries(self):
        self.assertEqual(self.matches("x squared plus", "y squared.", gap=MAX_GAP_MS + 1), ())
        self.assertEqual(self.matches("x squared plus", "y squared.", duration=MAX_JOIN_DURATION_MS // 2), ())
        self.assertEqual(self.matches("x squared", "plus", "y squared", "equals z squared"), ())
        self.assertEqual(self.matches("x squared.", "plus y squared."), ())
        self.assertEqual(self.matches("x to the power of", "n plus one."), ())
        self.assertEqual(len(self.matches("x squared plus", "y squared.", gap=MAX_GAP_MS)), 1)

    def test_empty_and_invalid_windows(self):
        self.assertEqual(self.matches(), ())
        with self.assertRaises(ValueError):
            recognize_window([])
        with self.assertRaises(ValueError):
            self.matches("x\x00")


if __name__ == "__main__":
    unittest.main()
