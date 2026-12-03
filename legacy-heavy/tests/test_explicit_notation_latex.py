import unittest

from stem.dictionary import validate_latex
from stem.explicit_notation import recognize_explicit
from stem.expression import Binary, BinaryOp, Number, Span, Symbol
from stem.notation_latex import SYMBOL_TEX, to_latex
from stem.parser import parse_expression
from stem.tokenizer import GREEK


class ExplicitNotationLatexTests(unittest.TestCase):
    def test_log_orthographic_alias_compatibility(self):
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
                self.assertEqual(validate_latex(match.latex()), match.latex())
        for source in ("natural log of data", "logarithm of x plus y", "natural-log of x squared",
                       "log-base 1 of x", "logarithm-base x of y", "log-base 5 of 1 over 25 plus x",
                       "natural-logarithmic", "log-based model", "sign of x", "pie squared"):
            self.assertIsNone(recognize_explicit(source), source)

    def test_bounded_compound_function_compatibility(self):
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
                self.assertEqual(validate_latex(latex), latex)
        for source in ("L of ab", "L of ab equals M of a plus L of b",
                       "L of ab equals L of a plus L of c", "A of ab equals A of a plus A of b",
                       "log of x squared", "log of x plus y", "exponentiation of m times log of x",
                       "x to the power of m equals exponentiation of n times log of x",
                       "log of x to the power of m equals n times log of x",
                       "exponentiation of x plus y equals exponentiation of x times exponentiation of z",
                       "log of exponentiation of x equals exponentiation of log of x which equals y"):
            self.assertIsNone(recognize_explicit(source), source)

    def test_bounded_differential_compatibility(self):
        for source, latex in (
            ("dA over dy equals 2x", r"\frac{dA}{dy}=2x"),
            ("dA equals 4x squared dx", "dA=4x^{2}dx"),
            ("dx over dy", r"\frac{dx}{dy}"),
            ("dx times dy", r"dx\times dy"),
            ("dA equals LdW", "dA=LdW"),
            ("udv plus vdu equals 0", "udv+vdu=0"),
            ("dc equals 2da plus db", "dc=2da+db"),
        ):
            with self.subTest(source=source):
                result = recognize_explicit(source)
                self.assertIsNotNone(result)
                self.assertEqual(result.source_text, source)
                self.assertEqual(result.latex(), latex)
                self.assertEqual(validate_latex(latex), latex)
        for source in ("dx", "dx dy", "dx plus dy", "da", "LdW", "udv",
                       "da equals 1", "dA equals LdQ", "dV equals zero",
                       "x equals 2dL", "dx over dy plus dz",
                       "ads equals zero", "differential of x plus y"):
            self.assertIsNone(recognize_explicit(source), source)

    def test_bounded_logarithm_compatibility(self):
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
                self.assertEqual(result.source_text, source)
                self.assertEqual(result.latex(), latex)
                self.assertEqual(validate_latex(latex), latex)
        for source in ("log base 5", "log base 1 of x", "log base x of y",
                       "log base 5 of 1 over 25 plus x", "log of x plus y",
                       "log of x squared", "log of exp x", "log of data",
                       "log of x y", "log of am"):
            self.assertIsNone(recognize_explicit(source), source)

    def test_indefinite_integral_compatibility(self):
        for source, latex in (
            ("integral of x squared dx", r"\int x^{2}\,dx"),
            ("integral of dx over x", r"\int\frac{dx}{x}"),
            ("integral of the square root of the quantity 1 plus x squared, dx", r"\int\sqrt{1+x^{2}}\,dx"),
            ("integral of x to the power of m dx", r"\int x^{m}\,dx"),
            ("integral of y dx equals the integral of dx over x", r"\int y\,dx=\int\frac{dx}{x}"),
        ):
            with self.subTest(source=source):
                result = recognize_explicit(source)
                self.assertIsNotNone(result)
                self.assertEqual(result.source_text, source)
                self.assertEqual(result.latex(), latex)
                self.assertEqual(validate_latex(latex), latex)
        for source in ("integral of x squared", "integral of x dx from zero to one",
                       "integral of x dx dy", "integral of x dx plus y"):
            self.assertIsNone(recognize_explicit(source), source)

    def test_common_recitations(self):
        for spoken, expected in (
            ("E Equals M C Square", "E=mc^{2}"),
            ("x squared", "x^{2}"), ("X cubed", "X^{3}"),
            ("x to the power of five", "x^{5}"),
            ("a squared plus b squared equals c squared", "a^{2}+b^{2}=c^{2}"),
            ("x squared plus three x minus two", "x^{2}+3x-2"),
            ("F equals m a", "F=ma"),
            ("pi r squared", r"\pi r^{2}"),
            ("square root of x", r"\sqrt{x}"),
            ("cube root of x", r"\sqrt[3]{x}"),
            ("x divided by y", r"\frac{x}{y}"),
            ("sine of theta", r"\sin\left(\theta\right)"),
            ("x sub two", "x_{2}"),
            ("x is greater than or equal to zero", r"x\geq0"),
            ("three factorial", "3!"),
            ("three plus four equals eight", "3+4=8"),
            ("two times three", r"2\times3"),
            ("a times b", r"a\times b"),
            ("x plus or minus y", r"x\pm y"),
            ("x is not equal to y", r"x\neq y"),
            ("capital x equals lowercase X", "X=x"),
        ):
            with self.subTest(spoken=spoken):
                result = recognize_explicit(spoken)
                self.assertIsNotNone(result)
                self.assertEqual(result.latex(), expected)
                self.assertEqual(validate_latex(result.latex()), expected)
                self.assertEqual(result.source_text, spoken)

    def test_expanded_notation(self):
        for spoken, expected in (
            ("A-Squared", "A^{2}"), ("B-squared", "B^{2}"), ("C-Cubed", "C^{3}"),
            ("theta‑squared", r"\theta^{2}"),
            ("x prime", r"x^{\prime}"), ("f double prime", r"f^{\prime\prime}"),
            ("f triple prime", r"f^{\prime\prime\prime}"), ("x′", r"x^{\prime}"),
            ("x sub two prime", r"x_{2}^{\prime}"),
            ("e to the negative x", "e^{-x}"), ("ten to the minus six", "10^{-6}"),
            ("x approximately equals y", r"x\approx y"), ("pi is approximately 3.14", r"\pi\approx3.14"),
            ("x is identically equal to y", r"x\equiv y"), ("x≈y", r"x\approx y"),
            ("absolute value of x", r"\left|x\right|"),
            ("fourth root of x", r"\sqrt[4]{x}"), ("nth root of x", r"\sqrt[n]{x}"),
            ("ninety degrees", r"90^{\circ}"), ("90°", r"90^{\circ}"),
            ("sine squared theta", r"\sin^{2}\left(\theta\right)"),
            ("cosine cubed of theta", r"\cos^{3}\left(\theta\right)"),
        ):
            with self.subTest(spoken=spoken):
                result = recognize_explicit(spoken)
                self.assertIsNotNone(result)
                self.assertEqual(result.latex(), expected)
                self.assertEqual(result.source_text, spoken)
                self.assertEqual(validate_latex(expected), expected)
        for source in ("x prime squared", "x to the minus n plus one", "absolute value of x plus y",
                       "fourth root of x squared plus y", "sine squared theta plus y", "x degrees", "two prime"):
            self.assertIsNone(recognize_explicit(source), source)

    def test_spoken_numbers_and_fractions(self):
        for spoken, expected in (
            ("x equals one hundred", "x=100"),
            ("x equals one hundred and twenty-three", "x=123"),
            ("x equals two million three hundred thousand and five", "x=2300005"),
            ("pi equals three point one four one five nine", r"\pi=3.14159"),
            ("x equals zero point zero two", "x=0.02"),
            ("x equals point five", "x=0.5"),
            ("x equals three point 14", "x=3.14"),
            ("x equals 1,234,567.25", "x=1234567.25"),
            ("x equals one half", r"x=\frac{1}{2}"),
            ("x equals three quarters", r"x=\frac{3}{4}"),
            ("x equals one-half plus two thirds", r"x=\frac{1}{2}+\frac{2}{3}"),
            ("two fifths", r"\frac{2}{5}"),
            ("ten to the minus twenty-three", "10^{-23}"),
            ("x equals 1e-3", r"x=1\times10^{-3}"),
            ("1.602e-19", r"1.602\times10^{-19}"),
            ("three times ten to the eighth", r"3\times10^{8}"),
            ("forty-five degrees", r"45^{\circ}"),
            ("twenty five pi", r"25\pi"),
        ):
            with self.subTest(spoken=spoken):
                result = recognize_explicit(spoken)
                self.assertIsNotNone(result)
                self.assertEqual(result.latex(), expected)
                self.assertEqual(result.source_text, spoken)
        for source in ("x equals three point", "x equals three point fourteen",
                       "x equals one and a half", "x equals one and two thirds",
                       "x equals two third", "x equals one halves",
                       "x equals two hundred hundred", "x equals one thousand million",
                       "x equals two three", "x equals 1,00", "x equals 3.14.15",
                       "x equals one percent", "x equals one half of y",
                       "x equals one and 1/2", "x equals 1E3", "x equals 1%"):
            self.assertIsNone(recognize_explicit(source), source)

    def test_complete_fractional_coefficients_and_compact_products(self):
        for spoken, expected in (
            ("one-half H times S times N", r"\frac{1}{2}H\times S\times N"),
            ("A equals one-half R times C", r"A=\frac{1}{2}R\times C"),
            ("v equals four-thirds pi r cubed", r"v=\frac{4}{3}\pi r^{3}"),
            ("v equals one-third rs", r"v=\frac{1}{3}rs"),
            ("four-thirds x cubed", r"\frac{4}{3}x^{3}"),
            ("y equals one-half x squared", r"y=\frac{1}{2}x^{2}"),
            ("c-squared equals a-squared plus b-squared minus 2ab", "c^{2}=a^{2}+b^{2}-2ab"),
            ("x equals 2bx", "x=2bx"),
            ("one-half squared", r"\left(\frac{1}{2}\right)^{2}"),
        ):
            with self.subTest(spoken=spoken):
                result = recognize_explicit(spoken)
                self.assertIsNotNone(result)
                self.assertEqual(result.latex(), expected)
                self.assertEqual(result.source_text, spoken)
        for phrase in ("x equals 2kg", "x equals 2pm", "x equals 2cat",
                       "x equals 2abc", "x equals 2Hz", "x equals 2Pa", "x equals 2kW",
                       "x equals 2mA", "x equals 2ab cosine capital C plus y",
                       "d of 2 pi r-h plus 2 pi r-squared equals 0", "the quantity of d minus one-half plus x"):
            self.assertIsNone(recognize_explicit(phrase), phrase)

    def test_spoken_scope_and_exponents(self):
        for spoken, expected in (
            ("the quantity of d minus one-half squared equals five-fourths",
             r"\left(d-\frac{1}{2}\right)^{2}=\frac{5}{4}"),
            ("d times the quantity of d minus 1 equals the quantity of d minus one-half squared minus one-half squared",
             r"d\times\left(d-1\right)=\left(d-\frac{1}{2}\right)^{2}-\left(\frac{1}{2}\right)^{2}"),
            ("s equals one half times the quantity u plus v", r"s=\frac{1}{2}\times\left(u+v\right)"),
            ("the quantity x plus y end quantity squared", r"\left(x+y\right)^{2}"),
            ("a to the 3 fourths power", r"a^{\frac{3}{4}}"),
            ("a to the negative first", "a^{-1}"),
            ("3 to the negative second", "3^{-2}"),
            ("a to the m over n power", r"a^{\frac{m}{n}}"),
            ("10 to the 1 half power", r"10^{\frac{1}{2}}"),
            ("10 to the 3rd power", "10^{3}"),
            ("w to the nth power", "w^{n}"),
            ("2 to the negative 3 eighths power", r"2^{-\frac{3}{8}}"),
            ("x to the third power plus y", "x^{3}+y"),
            ("fourth root of a cubed", r"\sqrt[4]{a^{3}}"),
            ("eighth root of 2 cubed", r"\sqrt[8]{2^{3}}"),
            ("37 squared equals 1,369", "37^{2}=1369"),
        ):
            with self.subTest(spoken=spoken):
                result = recognize_explicit(spoken)
                self.assertIsNotNone(result)
                self.assertEqual(result.latex(), expected)
                self.assertEqual(result.source_text, spoken)
        for spoken in ("x to the third", "x to the m over n", "x to the n plus one",
                       "the quantity x plus y minus z", "the quantity of b-x-squared",
                       "fourth root of x squared plus y", "x to the 11th power"):
            self.assertIsNone(recognize_explicit(spoken), spoken)

    def test_function_composition_and_differential_scope(self):
        for spoken, expected in (
            ("c-squared equals a-squared plus b-squared minus 2ab cosine capital C",
             r"c^{2}=a^{2}+b^{2}-2ab\cos\left(C\right)"),
            ("c-squared equals a-squared plus b-squared minus 2ab, cosine, capital C",
             r"c^{2}=a^{2}+b^{2}-2ab\cos\left(C\right)"),
            ("x equals 2ab cosine capital C", r"x=2ab\cos\left(C\right)"),
            ("sine of 45 degrees", r"\sin\left(45^{\circ}\right)"),
            ("sine of 45 degrees is about 0.7071", r"\sin\left(45^{\circ}\right)\approx0.7071"),
            ("cosine of negative 45 degrees", r"\cos\left(-45^{\circ}\right)"),
            ("d of pi r-squared h equals 0", r"d\left(\pi r^{2}h\right)=0"),
            ("d of four-thirds x cubed", r"d\left(\frac{4}{3}x^{3}\right)"),
            ("d of open parenthesis x plus y close parenthesis equals 0", r"d\left(x+y\right)=0"),
            ("differential of x", r"d\left(x\right)"),
        ):
            with self.subTest(spoken=spoken):
                result = recognize_explicit(spoken)
                self.assertIsNotNone(result)
                self.assertEqual(result.latex(), expected)
                self.assertEqual(result.source_text, spoken)
                self.assertEqual(validate_latex(expected), expected)
        for source in ("d of x plus y equals 0", "d of x", "d of 2 pi r-h plus 2 pi r-squared equals 0",
                       "x equals 2ab, cosine, capital C", "x equals 2ab, cosine, y",
                       "sine of x degrees", "cosine of x plus y", "sine of 45 degrees Celsius",
                       "x is about 3", "sine of 45 degrees is about"):
            self.assertIsNone(recognize_explicit(source), source)

    def test_calculus_quantities_keep_case_and_power_scope(self):
        for spoken, expected in (
            ("dA equals 2x dy", "dA=2xdy"),
            ("dL squared equals dx squared plus dy squared",
             r"\left(dL\right)^{2}=\left(dx\right)^{2}+\left(dy\right)^{2}"),
            ("dA equals d of four-thirds x cubed", r"dA=d\left(\frac{4}{3}x^{3}\right)"),
            ("delta A is approximately equal to 2x delta y", r"\delta A\approx2x\delta y"),
            ("capital delta A is approximately equal to 2x capital delta y",
             r"\Delta A\approx2x\Delta y"),
            ("ΔA equals 2x Δy", r"\Delta A=2x\Delta y"),
            ("δA equals 2x δy", r"\delta A=2x\delta y"),
            ("ΔA equals δy", r"\Delta A=\delta y"),
            ("ΔL squared equals ΔX squared plus ΔY squared",
             r"\left(\Delta L\right)^{2}=\left(\Delta X\right)^{2}+\left(\Delta Y\right)^{2}"),
            ("ΔA divided by ΔW", r"\frac{\Delta A}{\Delta W}"),
            ("lowercase delta L squared equals delta X squared plus delta Y squared",
             r"\left(\delta L\right)^{2}=\left(\delta X\right)^{2}+\left(\delta Y\right)^{2}"),
            ("delta A divided by delta W", r"\frac{\delta A}{\delta W}"),
        ):
            with self.subTest(spoken=spoken):
                result = recognize_explicit(spoken)
                self.assertIsNotNone(result)
                self.assertEqual(result.latex(), expected)
                self.assertEqual(result.source_text, spoken)
                self.assertEqual(validate_latex(expected), expected)
        for source in ("dx", "dL squared", "dV equals zero", "x equals 2dL", "delta A",
                       "ΔArea equals Δy", "Δα equals Δy", "ΔA",
                       "d of 2 pi r-h plus 2 pi r-squared equals 0", "differential of x plus y"):
            self.assertIsNone(recognize_explicit(source), source)

    def test_bounded_additions(self):
        for spoken, expected in (
            ("the quantity x plus y times the quantity x minus y", r"\left(x+y\right)\times\left(x-y\right)"),
            ("x squared minus y squared equals the quantity of x plus y times the quantity of x minus y",
             r"x^{2}-y^{2}=\left(x+y\right)\times\left(x-y\right)"),
            ("pi times the quantity of capital R squared minus lowercase r squared", r"\pi\times\left(R^{2}-r^{2}\right)"),
            ("open parentheses x squared plus y squared close parentheses", r"\left(x^{2}+y^{2}\right)"),
            ("x-dot equals y", r"\dot{x}=y"),
            ("x double dot equals y", r"\ddot{x}=y"),
            ("2 to the zeroth power", "2^{0}"),
            ("2 to the 0th power", "2^{0}"),
            ("c squared equals a squared plus b squared minus 2ab asterisk", r"c^{2}=a^{2}+b^{2}-2ab\ast"),
            ("exp of x", r"\exp\left(x\right)"),
            ("exponential of x", r"\exp\left(x\right)"),
        ):
            with self.subTest(spoken=spoken):
                result = recognize_explicit(spoken)
                self.assertIsNotNone(result)
                self.assertEqual(result.latex(), expected)
                self.assertEqual(result.source_text, spoken)
        for source in ("asterisk", "the quantity x plus y times z",
                       "the quantity x squared plus y", "the quantity x plus y minus z",
                       "exponential of x plus y", "open parentheses x plus y"):
            self.assertIsNone(recognize_explicit(source), source)

    def test_precedence_groups_and_fraction_scope(self):
        for source, expected in (
            ("a+b*c", r"a+b\times c"),
            ("(a+b)*c", r"\left(a+b\right)\times c"),
            ("a-(b-c)", r"a-\left(b-c\right)"),
            ("-x^2", "-x^{2}"),
            ("(-x)^2", r"\left(-x\right)^{2}"),
            ("x^2^3", "x^{2^{3}}"),
            ("x^(n+1)", "x^{n+1}"),
            ("(x^2)^3", r"\left(x^{2}\right)^{3}"),
            ("(a+b)/(c-d)", r"\frac{a+b}{c-d}"),
            ("a/(b/c)", r"\frac{a}{\frac{b}{c}}"),
            ("(a/b)/c", r"\frac{\frac{a}{b}}{c}"),
            ("a/b+c", r"\frac{a}{b}+c"),
            ("x_1^2", "x_{1}^{2}"),
            ("3!^2", r"\left(3!\right)^{2}"),
            ("[x+1]^2", r"\left[x+1\right]^{2}"),
            ("a<=b<c", r"a\leq b<c"),
            ("a·b", r"a\cdot b"),
            ("2(x+1)", r"2\left(x+1\right)"),
            ("sqrt", None),
        ):
            with self.subTest(source=source):
                if expected is None:
                    self.assertIsNone(recognize_explicit(source))
                    continue
                self.assertEqual(to_latex(parse_expression(source), source), expected)

    def test_every_greek_symbol_has_bounded_approved_typography(self):
        for name in GREEK:
            for symbol in (name, name.capitalize()):
                with self.subTest(symbol=symbol):
                    self.assertIn(symbol, SYMBOL_TEX)
                    source = ("capital " if symbol[0].isupper() else "") + name
                    self.assertEqual(to_latex(parse_expression(source), source), SYMBOL_TEX[symbol])
                    validate_latex(SYMBOL_TEX[symbol])
        for source, expected in (
            ("pi plus alpha", r"\pi+\alpha"),
            ("pi x squared", r"\pi x^{2}"),
            ("alpha beta squared", r"\alpha\beta^{2}"),
            ("x equals h bar", r"x=\hbar"),
            ("x equals infinity", r"x=\infty"),
        ):
            self.assertEqual(recognize_explicit(source).latex(), expected)

    def test_source_offsets_remain_unchanged(self):
        source = " \tE Equals M C Square. "
        result = recognize_explicit(source)
        before = result.key()
        self.assertEqual(result.latex(), "E=mc^{2}")
        self.assertEqual(source[result.start:result.end], "E Equals M C Square")
        self.assertEqual(result.key(), before)
        self.assertEqual(result.latex(), result.latex())

    def test_invalid_tree_and_output_limits_fail_closed(self):
        with self.assertRaises(ValueError):
            to_latex(Symbol(Span(0, 1), r"\input"), "x")
        with self.assertRaises(ValueError):
            to_latex(Number(Span(0, 1), "1}"), "1")
        with self.assertRaises(ValueError):
            to_latex(Symbol(Span(0, 3), "x"), "x")
        with self.assertRaises(ValueError):
            to_latex(object(), "x")
        source = "+".join(["9" * 64] * 9)
        with self.assertRaises(ValueError):
            to_latex(parse_expression(source), source)

    def test_implicit_multiplication_cannot_concatenate_numbers(self):
        source = "2 3"
        tree = Binary(Span(0, 3), BinaryOp.MULTIPLY,
                      Number(Span(0, 1), "2"), Number(Span(2, 3), "3"))
        self.assertEqual(to_latex(tree, source), r"2\times3")


if __name__ == "__main__":
    unittest.main()
