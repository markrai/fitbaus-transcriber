from dataclasses import dataclass
import re

from .expression import Tree, parse_arithmetic_mean, structural_key
from .notation_latex import to_latex
from .parser import MAX_PARSE_CHARS, ParseError, parse_tokens
from .tokenizer import Form, GREEK, Kind, POSTFIX_MODIFIERS, Token
from .spoken_numbers import (
    CALCULUS_QUANTITIES, bounded_explicit_negation, bounded_numeric_restatement,
    bounded_power_value, latin_variable, tokenize_explicit,
)

NOTATION_VERSION = "explicit-notation-v24"
NAMED_SYMBOL_RULE = "named_math_symbol"
NAMED_SYMBOLS = frozenset(GREEK) | frozenset(name.capitalize() for name in GREEK) | {"hbar"}

MASS_ENERGY = re.compile(
    r"e[ \t]*(?:equals|is equal to|=)[ \t]*(?P<m>m)[ \t]*(?P<c>c)"
    r"[ \t]*(?P<power>squared|square|²)",
    re.IGNORECASE | re.ASCII,
)
MASS_ENERGY_MARKER = "mass_energy_recitation"
EXPLICIT_MARKERS = frozenset({
    Kind.RELATION, Kind.OPERATOR, Kind.EXPONENT, Kind.POWER, Kind.POWER_HINT,
    Kind.SUBSCRIPT, Kind.FUNCTION, Kind.FRACTION, Kind.SCIENTIFIC,
})


@dataclass(frozen=True, slots=True)
class ExplicitNotation:
    start: int
    end: int
    source_text: str
    tree: Tree
    rule: str

    def key(self):
        return structural_key(self.tree, self.source_text)

    def latex(self):
        return to_latex(self.tree, self.source_text)


def mass_energy_tokens(source, tokens):
    match = MASS_ENERGY.fullmatch(source)
    if match is None:
        return None
    relation = next((token for token in tokens if token.kind is Kind.RELATION), None)
    if relation is None:
        return None
    def symbol(name):
        start, end = match.span(name)
        return Token(Kind.SYMBOL, name, Form.SYMBOLIC, start, end, source[start:end])
    start, end = match.span("power")
    exponent = Token(Kind.EXPONENT, "2", Form.SPOKEN, start, end, source[start:end])
    first = Token(Kind.SYMBOL, "E", Form.SYMBOLIC, 0, 1, source[:1])
    return (first, relation, symbol("m"), symbol("c"), exponent)


def has_explicit_marker(tokens):
    return any(
        (token.kind in EXPLICIT_MARKERS and not
         (token.kind is Kind.FUNCTION and token.value in CALCULUS_QUANTITIES))
        or (token.kind is Kind.MODIFIER and token.value in POSTFIX_MODIFIERS)
        or (token.kind is Kind.SCOPE and token.value == "subscript")
        or (token.kind is Kind.WORD and token.value.lower() == "factorial")
        for token in tokens
    )


def named_symbol_tokens(tokens):
    parts = tuple(token for token in tokens if token.kind is not Kind.WHITESPACE)
    if not parts:
        return False
    coefficient = parts[0].kind is Kind.NUMBER
    if coefficient:
        parts = parts[1:]
    if parts and parts[0].kind is Kind.MODIFIER and parts[0].value in ("uppercase", "lowercase"):
        parts = parts[1:]
    if not parts or parts[0].kind is not Kind.SYMBOL or parts[0].value not in NAMED_SYMBOLS:
        return False
    if len(parts) == 1:
        return True
    return (coefficient and len(parts) == 2 and parts[0].value == "pi"
            and parts[1].kind is Kind.SYMBOL and parts[1].value in ("r", "R"))


def supported_calculus_context(tokens):
    quantities = [t for t in tokens if t.kind is Kind.FUNCTION and t.value in CALCULUS_QUANTITIES]
    if not quantities:
        return True
    if any(t.kind is Kind.FUNCTION and t.value == "integral" for t in tokens):
        return True
    if any(t.value == "d_quantity" for t in quantities):
        significant = tuple(t for t in tokens if t.kind is not Kind.WHITESPACE)
        if (len(significant) == 5
                and all(significant[i].kind is Kind.FUNCTION and significant[i].value == "d_quantity"
                        for i in (0, 3))
                and all(latin_variable(significant[i]) for i in (1, 4))
                and significant[2].kind is Kind.OPERATOR and significant[2].value in ("/", "*")):
            return True
        return (any(t.kind is Kind.RELATION for t in tokens)
                and (len(quantities) >= 2 or any(t.kind is Kind.FUNCTION and
                     t.value == "differential" for t in tokens)))
    return True


def recognize_explicit(source: str) -> ExplicitNotation | None:
    if not isinstance(source, str) or len(source) > MAX_PARSE_CHARS:
        raise ValueError("Invalid explicit notation source")
    if any(c in "\r\n\x00" or 0xD800 <= ord(c) <= 0xDFFF for c in source):
        raise ValueError("Invalid explicit notation character")
    start = len(source) - len(source.lstrip(" \t"))
    text = source[start:].rstrip(" \t")
    if text.endswith("."):
        text = text[:-1].rstrip(" \t")
    if not text:
        return None
    try:
        mean = parse_arithmetic_mean(text)
        if mean is not None:
            return ExplicitNotation(start, start + len(text), text, mean, "literal_expression")
        tokens = tokenize_explicit(text)
        canonical = mass_energy_tokens(text, tokens)
        if canonical is not None:
            tree = parse_tokens(text, canonical, explicit_notation=True)
            return ExplicitNotation(start, start + len(text), text, tree, MASS_ENERGY_MARKER)
        significant = tuple(t for t in tokens if t.kind is not Kind.WHITESPACE)
        if (not bounded_power_value(text, significant) or not bounded_numeric_restatement(significant)
                or not bounded_explicit_negation(significant)):
            return None
        if not supported_calculus_context(tokens):
            return None
        named = named_symbol_tokens(tokens)
        if not named and not has_explicit_marker(tokens):
            return None
        integral = any(t.kind is Kind.FUNCTION and t.value == "integral" for t in tokens)
        if any(token.kind in (Kind.UNKNOWN, Kind.NUMERIC_INVALID)
               or (token.kind is Kind.PUNCTUATION and not (integral and token.value == ","))
               for token in tokens):
            return None
        tree = parse_tokens(text, tokens, explicit_notation=True)
        return ExplicitNotation(start, start + len(text), text, tree, NAMED_SYMBOL_RULE if named else "literal_expression")
    except (ParseError, ValueError):
        return None
