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

    def test_bounded_arithmetic_means(self):
        for source, expected in (
            ("Average plus 7 and minus 7, and you get 0", r"\frac{+7-7}{2}=0"),
            ("average of one, one, nine, and nine, which is also five", r"\frac{1+1+9+9}{4}=5"),
            ("arithmetic mean of 2 and 3 equals 2.5", r"\frac{2+3}{2}=2.5"),
            ("average of zero and one equals one half", r"\frac{0+1}{2}=\frac{1}{2}"),
        ):
            with self.subTest(source=source):
                result = recognize_explicit(source)
                self.assertIsNotNone(result)
                self.assertEqual(result.latex(), expected)
                self.assertEqual(result.source_text, source)
                validate(result.tree, source)
        for source in (
            "Average plus 7 and minus 7, and you get 1",
            "average of 2 or 3 equals 2.5",
            "average of 2, 3, and so on equals 2.5",
            "average of 2 and 3",
            "average of 2 and 3 equals 2.5 meters",
            "average of one hundred and five equals 52.5",
            "average of 1, 1, 1, 1, 1, 1, 1, 1, and 1 equals 1",
        ):
            with self.subTest(source=source):
                self.assertIsNone(recognize_explicit(source))

    def test_explicit_bounded_numeric_negation(self):
        for source, expected in (
            ("negative of five", "-5"),
            ("negative of 2.5", "-2.5"),
            ("positive five", "+5"),
        ):
            with self.subTest(source=source):
                match = recognize_explicit(source)
                self.assertIsNotNone(match)
                self.assertEqual(match.source_text, source)
                self.assertEqual(match.latex(), expected)
                validate(match.tree, source)
        for source in ("negative of x", "negative of five plus 2",
                       "x equals negative of five", "negative of 5 meters",
                       "negative of 5 squared", "negative of 1,5"):
            with self.subTest(source=source):
                self.assertIsNone(recognize_explicit(source))

    def test_verified_numeric_product_restatements(self):
        for source, expected in (
            ("three times a thousand, or three thousand", r"3\times1000=3000"),
            ("2,000 times 3, or 6,000", r"2000\times3=6000"),
            ("a hundred times two, or two hundred", r"100\times2=200"),
            ("0.1 times 0.2, or 0.02", r"0.1\times0.2=0.02"),
        ):
            with self.subTest(source=source):
                match = recognize_explicit(source)
                self.assertIsNotNone(match)
                self.assertEqual(match.source_text, source)
                self.assertEqual(match.latex(), expected)
                validate(match.tree, source)
        for source in (
            "3 times 5, or 16", "3 times 5, or 1,5",
            "0.1 times 0.2, or 0.020000000000000004",
            "x equals 3 times 5, or 15", "3 times 5, or 15 plus 1",
            "3 times 5, or 15 or 20", "3 times 5, or 15 percent",
            "three times a thousand, or three thousand square miles",
        ):
            with self.subTest(source=source):
                self.assertIsNone(recognize_explicit(source))

    def test_bounded_power_value_relations(self):
        for source, expected in (
            ("R-squared value is about 0.87", r"R^{2}\approx0.87"),
            ("R-squared is 0.02", "R^{2}=0.02"),
            ("r-squared of 0.87", "r^{2}=0.87"),
            ("r-squared is zero", "r^{2}=0"),
            ("R-squared was .88", "R^{2}=0.88"),
            ("u cubed value was about negative five", r"u^{3}\approx-5"),
            ("z squared is 12", "z^{2}=12"),
        ):
            with self.subTest(source=source):
                match = recognize_explicit(source)
                self.assertIsNotNone(match)
                self.assertEqual(match.source_text, source)
                self.assertEqual(match.latex(), expected)
                validate(match.tree, source)
        for source in ("x is five", "x squared of 5", "x squared is about",
                       "x squared is 5 meters", "x squared is 5 plus y", "R-squared was .8.9",
                       "R-squared value is about 0.87 percent"):
            with self.subTest(source=source):
                self.assertIsNone(recognize_explicit(source))

    def test_complete_bounded_radical_chain_rule(self):
        for root, radical in (("square root", r"\sqrt{z}"), ("cube root", r"\sqrt[3]{z}")):
            source = f"d of cosine {root} of z equals negative sine {root} of z, d of {root} of z"
            expected = (r"d\left(\cos\left(" + radical + r"\right)\right)=-\sin\left("
                        + radical + r"\right)\times d\left(" + radical + r"\right)")
            result = recognize_explicit(source)
            self.assertIsNotNone(result)
            self.assertEqual(result.source_text, source)
            self.assertEqual(result.latex(), expected)
            validate(result.tree, source)
        for source in (
            "d of cosine square root of z equals negative sine square root of z, d of square root of y",
            "d of cosine square root of z equals negative sine square root of z, d of cube root of z",
            "d of cosine square root of z equals negative sine square root of z, d of square root of z plus y",
            "d of cosine z equals negative sine z, dz",
        ):
            with self.subTest(source=source):
                self.assertIsNone(recognize_explicit(source))

    def test_compact_fraction_products_and_radical_denominators(self):
        for source, latex in (
            ("one-half ab equals z", r"\frac{1}{2}ab=z"),
            ("three-fourths xy equals z", r"\frac{3}{4}xy=z"),
            ("d of the square root of z equals dz over the quantity of 2 times the square root of z",
             r"d\left(\sqrt{z}\right)=\frac{dz}{2\times\sqrt{z}}"),
            ("x divided by the quantity of 3 times the cube root of z",
             r"\frac{x}{3\times\sqrt[3]{z}}"),
            ("x divided by the quantity of 3 times the square root of z end quantity",
             r"\frac{x}{3\times\sqrt{z}}"),
        ):
            with self.subTest(source=source):
                result = recognize_explicit(source)
                self.assertIsNotNone(result)
                self.assertEqual(result.source_text, source)
                self.assertEqual(result.latex(), latex)
                validate(result.tree, source)
        for source in (
            "one-half kg equals z", "one-half ab",
            "d of the square root of z plus y",
            "x divided by the quantity of 3 times the square root of z plus y",
            "x divided by the quantity of 3 times the square root of z squared",
            "x divided by the quantity of 3 times the square root of the problem",
        ):
            with self.subTest(source=source):
                self.assertIsNone(recognize_explicit(source))

    def test_bounded_trigonometric_quotients_and_nested_radicals(self):
        for source, latex in (
            ("sine capital X divided by sine capital Y equals p over lowercase q",
             r"\frac{\sin\left(X\right)}{\sin\left(Y\right)}=\frac{p}{q}"),
            ("cosine of u divided by sine of v",
             r"\frac{\cos\left(u\right)}{\sin\left(v\right)}"),
            ("cosine square root of z", r"\cos\left(\sqrt{z}\right)"),
            ("d of cosine square root of z", r"d\left(\cos\left(\sqrt{z}\right)\right)"),
        ):
            with self.subTest(source=source):
                result = recognize_explicit(source)
                self.assertIsNotNone(result)
                self.assertEqual(result.source_text, source)
                self.assertEqual(result.latex(), latex)
                validate(result.tree, source)
        for source in ("sine x divided by y", "sine x over sine y",
                       "sine x divided by sine y plus z",
                       "sine x divided by sine y times z",
                       "cosine square root of x plus y", "cosine square root",
                       "cosine square root of x squared"):
            with self.subTest(source=source):
                self.assertIsNone(recognize_explicit(source))

    def test_numeric_ordinal_denominators(self):
        for source, latex in (
            ("1 3rd plus 1 6th equals 1 half", r"\frac{1}{3}+\frac{1}{6}=\frac{1}{2}"),
            ("x equals 1 4th", r"x=\frac{1}{4}"),
            ("x equals one 8th", r"x=\frac{1}{8}"),
            ("x equals 1-10th", r"x=\frac{1}{10}"),
            ("10 to the 3rd power", "10^{3}"),
        ):
            with self.subTest(source=source):
                result = recognize_explicit(source)
                self.assertIsNotNone(result)
                self.assertEqual(result.source_text, source)
                self.assertEqual(result.latex(), latex)
                validate(result.tree, source)
        for source in ("x equals 2 3rd", "x equals 0 4th", "x equals 1 1st",
                       "x equals 1 3th", "x equals 1 4th place"):
            with self.subTest(source=source):
                self.assertIsNone(recognize_explicit(source))

    def test_bounded_compound_function_relations(self):
        for source, latex in (
            ("L of ab equals L of a plus L of b", r"L\left(ab\right)=L\left(a\right)+L\left(b\right)"),
            ("F of xy equals F of x times F of y", r"F\left(xy\right)=F\left(x\right)\times F\left(y\right)"),
            ("log of x to the power of m equals m times log of x", r"\log\left(x^{m}\right)=m\times\log\left(x\right)"),
            ("x to the power of m equals exponentiation of m times log of x", r"x^{m}=\exp\left(m\times\log\left(x\right)\right)"),
            ("a to the power of b equals exponentiation of b times log a", r"a^{b}=\exp\left(b\times\log\left(a\right)\right)"),
            ("exponentiation of x plus y equals exponentiation of x times exponentiation of y",
             r"\exp\left(x+y\right)=\exp\left(x\right)\times\exp\left(y\right)"),
            ("log of exponentiation of x equals exponentiation of log of x which equals x",
             r"\log\left(\exp\left(x\right)\right)=\exp\left(\log\left(x\right)\right)=x"),
        ):
            with self.subTest(source=source):
                result = recognize_explicit(source)
                self.assertIsNotNone(result)
                self.assertEqual(result.source_text, source)
                self.assertEqual(result.latex(), latex)
                validate(result.tree, source)
        for source in ("L of ab", "L of ab equals M of a plus L of b",
                       "L of ab equals L of a plus L of c", "A of ab equals A of a plus A of b",
                       "log of x squared", "log of x plus y", "exponentiation of m times log of x",
                       "x to the power of m equals exponentiation of n times log of x",
                       "log of x to the power of m equals n times log of x",
                       "exponentiation of x plus y equals exponentiation of x times exponentiation of z",
                       "log of exponentiation of x equals exponentiation of log of x which equals y"):
            self.assertIsNone(recognize_explicit(source), source)

    def test_explicit_logarithms_and_nested_functions(self):
        for source, latex in (
            ("log base 5 of 1 over 25 equals negative 2", r"\log_{5}\left(\frac{1}{25}\right)=-2"),
            ("log base two of eight equals three", r"\log_{2}\left(8\right)=3"),
            ("log of xy equals log of x plus log of y", r"\log\left(xy\right)=\log\left(x\right)+\log\left(y\right)"),
            ("log of exponentiation of x equals exponentiation of log of x", r"\log\left(\exp\left(x\right)\right)=\exp\left(\log\left(x\right)\right)"),
            ("natural logarithm of x", r"\ln\left(x\right)"),
            ("log of open parenthesis x plus y close parenthesis", r"\log\left(x+y\right)"),
        ):
            with self.subTest(source=source):
                result = recognize_explicit(source)
                self.assertIsNotNone(result)
                self.assertEqual(result.latex(), latex)
                self.assertEqual(result.source_text, source)
                validate(result.tree, source)
        for source in ("log base 5", "log base 1 of x", "log base x of y",
                       "log base 5 of 1 over 25 plus x", "log of x plus y",
                       "log of x squared", "log of exp x", "log of data",
                       "log of x y", "log of am"):
            self.assertIsNone(recognize_explicit(source), source)

    def test_indefinite_integrals_have_explicit_differential_scope(self):
        for source, latex in (
            ("integral of x squared dx", r"\int x^{2}\,dx"),
            ("integral of dx over x", r"\int\frac{dx}{x}"),
            ("integral of the square root of the quantity 1 plus x squared, dx", r"\int\sqrt{1+x^{2}}\,dx"),
            ("integral of x to the power of m dx", r"\int x^{m}\,dx"),
            ("integral of y dx equals the integral of dx over x", r"\int y\,dx=\int\frac{dx}{x}"),
            ("integral of y dx equals integral of dx over x", r"\int y\,dx=\int\frac{dx}{x}"),
            ("integral of x squared dx equals one-third x cubed plus C", r"\int x^{2}\,dx=\frac{1}{3}x^{3}+C"),
        ):
            with self.subTest(source=source):
                result = recognize_explicit(source)
                self.assertIsNotNone(result)
                self.assertEqual(result.latex(), latex)
                self.assertEqual(result.source_text, source)
                self.assertEqual(result.tree.span, Span(0, len(source)))
                validate(result.tree, source)

    def test_integrals_abstain_on_missing_or_ambiguous_scope(self):
        for source in ("integral of x squared", "integral of dx", "integral of the problem",
                       "integral of x dx from zero to one", "integral of x dx plus y",
                       "integral of x dx dy", "integral of dx squared plus dy squared",
                       "integral of x, plus y dx", "integral of x squared dx equals one-third x cubed plus constant",
                       "integral of integral of x dx dy", "two times integral of x dx",
                       "integral of dx over x plus y"):
            with self.subTest(source=source):
                self.assertIsNone(recognize_explicit(source))
        with self.assertRaises(ParseError):
            parse_expression("integral of x squared dx")

    def test_scientific_literals_and_explicit_ten_products(self):
        for source, symbolic, latex in (
            ("1.602e-19", "1.602*10^-19", r"1.602\times10^{-19}"),
            ("2.5E+6", "2.5*10^6", r"2.5\times10^{6}"),
            ("1e−3", "1*10^-3", r"1\times10^{-3}"),
            ("1.2e3", "1.2*10^3", r"1.2\times10^{3}"),
            ("x equals 1e-3", "x=1*10^-3", r"x=1\times10^{-3}"),
            ("three times ten to the eighth", "3*10^8", r"3\times10^{8}"),
            ("six point two times ten to the negative fifth", "6.2*10^-5", r"6.2\times10^{-5}"),
            ("ten to the power of minus three", "10^-3", "10^{-3}"),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.assert_expression(source, symbolic).latex(), latex)
        fraction = recognize_explicit("x to the negative one half")
        self.assertIsNotNone(fraction)
        self.assertEqual(fraction.latex(), r"x^{-\frac{1}{2}}")

    def test_scientific_literals_abstain_on_malformed_and_ambiguous_forms(self):
        for source in ("x equals 1E3", "x equals 1e-", "x equals 1e--3",
                       "x equals 1e-3.5", "x equals 1e-3kg", "x equals 1e-3e4",
                       "x equals 1e-1000", "x equals 1,000e-3", "x equals 1e-3x",
                       "1e-3 squared", "x to the fifth", "ten to the eighth",
                       "three times ten to the eighth plus two"):
            with self.subTest(source=source):
                self.assertIsNone(recognize_explicit(source))
        self.assertEqual(key("1.602e-19"), key("1.602*e-19"))

    def test_log_orthographic_aliases_preserve_structural_identity(self):
        for alias, canonical in (
            ("natural log of x", "natural logarithm of x"),
            ("natural-log of x", "natural logarithm of x"),
            ("natural‐logarithm of x", "natural logarithm of x"),
            ("natural‑log of x", "natural logarithm of x"),
            ("logarithm of x", "log of x"),
            ("log-base 5 of 1 over 25 equals negative 2", "log base 5 of 1 over 25 equals negative 2"),
            ("logarithm‑base two of eight equals three", "log base two of eight equals three"),
        ):
            with self.subTest(alias=alias):
                match = recognize_explicit(alias)
                expected = recognize_explicit(canonical)
                self.assertIsNotNone(match)
                self.assertIsNotNone(expected)
                self.assertEqual(match.key(), expected.key())
                self.assertEqual(match.latex(), expected.latex())
                self.assertEqual(match.source_text, alias)
                validate(match.tree, alias)
        for source in ("natural log of data", "logarithm of x plus y", "natural-log of x squared",
                       "log-base 1 of x", "logarithm-base x of y", "log-base 5 of 1 over 25 plus x",
                       "natural-logarithmic", "log-based model", "sign of x", "pie squared"):
            self.assertIsNone(recognize_explicit(source), source)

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
