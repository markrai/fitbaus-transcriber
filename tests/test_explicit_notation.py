import unittest

from transcriber.stem.explicit_notation import recognize_explicit
from transcriber.stem.expression import Span, structural_key, validate
from transcriber.stem.parser import ParseError, parse_expression


def key(source):
    return structural_key(parse_expression(source), source)


class ExplicitNotationTests(unittest.TestCase):
    def assert_expression(self, spoken, symbolic):
        match = recognize_explicit(spoken)
        self.assertIsNotNone(match, spoken)
        self.assertEqual(match.key(), key(symbolic), spoken)
        self.assertEqual(spoken[match.start:match.end], match.source_text)
        self.assertEqual(match.tree.span, Span(0, len(match.source_text)))
        validate(match.tree, match.source_text)
        return match

    def test_radical_aliases_preserve_structural_identity(self):
        for alias, canonical in (("second root of five", "square root of five"),
                                 ("third-root of x", "cube root of x"),
                                 ("square‑root of x", "square root of x"),
                                 ("fourth‐root of x", "fourth root of x")):
            with self.subTest(alias=alias):
                match = recognize_explicit(alias)
                expected = recognize_explicit(canonical)
                self.assertIsNotNone(match)
                self.assertEqual(match.key(), expected.key())
                self.assertEqual(match.latex(), expected.latex())
                self.assertEqual(match.source_text, alias)
                validate(match.tree, alias)

    def test_mass_energy_recitation_is_always_admitted_in_supported_forms(self):
        for source in (
            "E Equals M C Square", "e equals m c squared", "E equals MC squared",
            "e is equal to mc square", "E=mc²", " E equals M C square. ",
        ):
            with self.subTest(source=source):
                match = self.assert_expression(source, "E=m*c^2")
                self.assertEqual(match.rule, "mass_energy_recitation")

    def test_compositional_expressions_without_dictionary(self):
        for spoken, symbolic in (
            ("x squared", "x^2"), ("X squared", "X^2"), ("x cubed", "x^3"),
            ("x to the power of five", "x^5"),
            ("a squared plus b squared equals c squared", "a²+b²=c²"),
            ("square root of x", "√x"), ("x divided by y", "x/y"),
            ("x sub two", "x_2"), ("pi r squared", "pi*r²"),
            ("F equals m a", "F=m*a"), ("sine of theta", "sin(θ)"),
            ("x is greater than or equal to zero", "x>=0"),
            ("x squared plus three x minus two", "x²+3*x-2"),
            ("x squared plus seven x minus nineteen", "x²+7*x-19"),
            ("two times three", "2*3"), ("three factorial", "3!"),
            ("capital x equals lowercase X", "X=x"),
            ("x squared equals five", "x²=5"),
            ("three plus four equals eight", "3+4=8"),
            ("open parenthesis x plus y close parenthesis squared", "(x+y)²"),
        ):
            with self.subTest(spoken=spoken):
                self.assert_expression(spoken, symbolic)

    def test_named_greek_symbols_and_coefficients(self):
        from transcriber.stem.tokenizer import GREEK
        from transcriber.stem.notation_latex import LOWER_GREEK, UPPER_GREEK
        for name in GREEK:
            for phrase, expected in ((name, LOWER_GREEK[name]),
                                     ("capital " + name, UPPER_GREEK[name.capitalize()])):
                with self.subTest(phrase=phrase):
                    result = recognize_explicit(phrase)
                    self.assertIsNotNone(result)
                    self.assertEqual(result.rule, "named_math_symbol")
                    self.assertEqual(result.latex(), expected)
        for phrase, expected in (("two pi", r"2\pi"), ("two pi r", r"2\pi r"),
                                 ("three theta", r"3\theta"), ("h bar", r"\hbar"),
                                 ("h-bar", r"\hbar"), ("π", r"\pi")):
            with self.subTest(phrase=phrase):
                result = recognize_explicit(phrase)
                self.assertIsNotNone(result)
                self.assertEqual(result.latex(), expected)
        for phrase in ("infinity", "two infinity", "three x", "pi r", "two pi day"):
            self.assertIsNone(recognize_explicit(phrase), phrase)

    def test_exact_source_spans_and_case(self):
        source = " \tX squared. \t"
        match = self.assert_expression(source, "X²")
        self.assertEqual((match.start, match.end), (2, 11))
        self.assertEqual(match.source_text, "X squared")
        self.assertEqual(match.tree.exponent.span, Span(2, 9))

    def test_no_ordinary_prose_or_ambiguous_scope(self):
        for source in (
            "", " ", "x", "three", "infinity", "A B", "three x", "a square",
            "a squared away", "the square root of the problem",
            "one over the other", "two times a day", "the sign of x",
            "I am a scientist", "at least five people", "a plus",
            "e equals mc", "e equals mc square meters", "E equals M C square plus one",
            "x to the power of n plus one", "a plus b over c",
            "square root of x plus y", "negative x squared", "x squared squared",
            "x equals", "x equals y?", "x=1; y=2", "x squared is useful",
            "we can write x squared", "x squared and y squared",
            "x squared!", "x\\frac{1}{2}", "x\u200b squared",
        ):
            with self.subTest(source=source):
                self.assertIsNone(recognize_explicit(source))

    def test_legacy_parser_remains_strict(self):
        for source in ("m c squared", "E equals M C Square", "x squared plus three x minus two"):
            with self.subTest(source=source), self.assertRaises(ParseError):
                parse_expression(source)

    def test_bounds(self):
        for source in (None, 123, "x" * 4097, "x\nsquared", "x\x00", "\ud800"):
            with self.subTest(source_type=type(source).__name__), self.assertRaises(ValueError):
                recognize_explicit(source)
        self.assertIsNone(recognize_explicit(" plus ".join(["x"] * 80)))


if __name__ == "__main__":
    unittest.main()
