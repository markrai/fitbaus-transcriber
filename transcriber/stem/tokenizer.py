from dataclasses import dataclass
from enum import Enum
import re
import unicodedata

TOKENIZER_VERSION = "math-tokens-v1"
MAX_SOURCE_CHARS = 32768
MAX_TOKENS = 8192


class Kind(str, Enum):
    NUMBER = "number"
    FRACTION = "fraction"
    SCIENTIFIC = "scientific"
    NUMERIC_INVALID = "numeric_invalid"
    SYMBOL = "symbol"
    WORD = "word"
    OPERATOR = "operator"
    RELATION = "relation"
    POWER = "power"
    POWER_HINT = "power_hint"
    EXPONENT = "exponent"
    SUBSCRIPT = "subscript"
    FUNCTION = "function"
    GROUP = "group"
    SCOPE = "scope"
    MODIFIER = "modifier"
    WHITESPACE = "whitespace"
    PUNCTUATION = "punctuation"
    UNKNOWN = "unknown"


class Form(str, Enum):
    SPOKEN = "spoken"
    SYMBOLIC = "symbolic"
    RAW = "raw"


@dataclass(frozen=True)
class Token:
    kind: Kind
    value: str
    form: Form
    start: int
    end: int
    source_text: str


NUMBERS = (
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen"
).split()
GREEK = (
    "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi "
    "omicron pi rho sigma tau upsilon phi chi psi omega"
).split()
GREEK_CHARS = "αβγδεζηθικλμνξοπρστυφχψω"
GREEK_UPPER = "ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ"

_WORDS = {
    **{word: (Kind.NUMBER, str(index)) for index, word in enumerate(NUMBERS)},
    **{word: (Kind.NUMBER, str(index * 10)) for index, word in enumerate(
        "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)},
    **{word: (Kind.SYMBOL, word) for word in GREEK},
    "plus": (Kind.OPERATOR, "+"),
    "minus": (Kind.OPERATOR, "-"),
    "negative": (Kind.OPERATOR, "-"),
    "positive": (Kind.OPERATOR, "+"),
    "times": (Kind.OPERATOR, "*"),
    "over": (Kind.OPERATOR, "/"),
    "equals": (Kind.RELATION, "="),
    "equal": (Kind.RELATION, "="),
    "squared": (Kind.EXPONENT, "2"),
    "cubed": (Kind.EXPONENT, "3"),
    "prime": (Kind.MODIFIER, "prime"),
    "capital": (Kind.MODIFIER, "uppercase"),
    "uppercase": (Kind.MODIFIER, "uppercase"),
    "lowercase": (Kind.MODIFIER, "lowercase"),
    "sub": (Kind.SCOPE, "subscript"),
    "subscript": (Kind.SCOPE, "subscript"),
    "infinity": (Kind.SYMBOL, "infinity"),
    **{word: (Kind.FUNCTION, canonical) for word, canonical in (
        ("sine", "sin"), ("sin", "sin"), ("cosine", "cos"), ("cos", "cos"),
        ("tangent", "tan"), ("tan", "tan"), ("log", "log"), ("ln", "ln"),
    )},
}

_PHRASES = {
    "is greater than or equal to": (Kind.RELATION, ">="),
    "is less than or equal to": (Kind.RELATION, "<="),
    "greater than or equal to": (Kind.RELATION, ">="),
    "less than or equal to": (Kind.RELATION, "<="),
    "is not equal to": (Kind.RELATION, "!="),
    "not equal to": (Kind.RELATION, "!="),
    "is greater than": (Kind.RELATION, ">"),
    "is less than": (Kind.RELATION, "<"),
    "greater than": (Kind.RELATION, ">"),
    "less than": (Kind.RELATION, "<"),
    "is equal to": (Kind.RELATION, "="),
    "equal to": (Kind.RELATION, "="),
    "at least": (Kind.RELATION, ">="),
    "at most": (Kind.RELATION, "<="),
    "is proportional to": (Kind.RELATION, "proportional"),
    "proportional to": (Kind.RELATION, "proportional"),
    "plus or minus": (Kind.OPERATOR, "+/-"),
    "minus or plus": (Kind.OPERATOR, "-/+"),
    "divided by": (Kind.OPERATOR, "/"),
    "multiplied by": (Kind.OPERATOR, "*"),
    "raised to the power of": (Kind.POWER, "^"),
    "raised to the power": (Kind.POWER, "^"),
    "to the power of": (Kind.POWER, "^"),
    "to the power": (Kind.POWER, "^"),
    "raised to": (Kind.POWER, "^"),
    "to the": (Kind.POWER_HINT, "^"),
    "square root": (Kind.FUNCTION, "sqrt"),
    "cube root": (Kind.FUNCTION, "cbrt"),
    "natural logarithm": (Kind.FUNCTION, "ln"),
    "open parenthesis": (Kind.GROUP, "("),
    "close parenthesis": (Kind.GROUP, ")"),
    "open bracket": (Kind.GROUP, "["),
    "close bracket": (Kind.GROUP, "]"),
    "end exponent": (Kind.SCOPE, "end_exponent"),
    "the quantity": (Kind.SCOPE, "quantity"),
    "all divided by": (Kind.SCOPE, "all_divided_by"),
    "h bar": (Kind.SYMBOL, "hbar"),
    "h-bar": (Kind.SYMBOL, "hbar"),
}

_SYMBOLS = {
    **{char: (Kind.SYMBOL, name) for char, name in zip(GREEK_CHARS, GREEK)},
    **{char: (Kind.SYMBOL, name.capitalize()) for char, name in zip(GREEK_UPPER, GREEK)},
    "ℏ": (Kind.SYMBOL, "hbar"),
    "∞": (Kind.SYMBOL, "infinity"),
    "+": (Kind.OPERATOR, "+"),
    "-": (Kind.OPERATOR, "-"),
    "−": (Kind.OPERATOR, "-"),
    "*": (Kind.OPERATOR, "*"),
    "×": (Kind.OPERATOR, "*"),
    "·": (Kind.OPERATOR, "dot"),
    "/": (Kind.OPERATOR, "/"),
    "÷": (Kind.OPERATOR, "/"),
    "±": (Kind.OPERATOR, "+/-"),
    "∓": (Kind.OPERATOR, "-/+"),
    "=": (Kind.RELATION, "="),
    "<": (Kind.RELATION, "<"),
    ">": (Kind.RELATION, ">"),
    "<=": (Kind.RELATION, "<="),
    ">=": (Kind.RELATION, ">="),
    "!=": (Kind.RELATION, "!="),
    "≤": (Kind.RELATION, "<="),
    "≥": (Kind.RELATION, ">="),
    "≠": (Kind.RELATION, "!="),
    "∝": (Kind.RELATION, "proportional"),
    "^": (Kind.POWER, "^"),
    "_": (Kind.SCOPE, "subscript"),
    "√": (Kind.FUNCTION, "sqrt"),
    "′": (Kind.MODIFIER, "prime"),
    **{char: (Kind.GROUP, char) for char in "()[]"},
}

_SUPERSCRIPT = dict(zip("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789"))
_SUBSCRIPT = dict(zip("₀₁₂₃₄₅₆₇₈₉", "0123456789"))
_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_PHRASE_PATTERNS = tuple(
    (re.compile(r"[ \t]+".join(phrase.split()), re.IGNORECASE | re.ASCII), kind, value)
    for phrase, (kind, value) in sorted(
        _PHRASES.items(), key=lambda row: (-len(row[0].split()), -len(row[0]), row[0]))
)


_RADICAL_ALIASES = {
    "square root": "sqrt", "cube root": "cbrt",
    "second root": "sqrt", "third root": "cbrt", "nth root": "root_n",
    **{ordinal + " root": "root_" + str(index)
       for index, ordinal in enumerate(("fourth", "fifth", "sixth", "seventh",
                                       "eighth", "ninth", "tenth"), 4)},
}

_LOG_ORTHOGRAPHIC_ALIASES = {
    "natural log": (Kind.FUNCTION, "ln"),
    "natural logarithm": (Kind.FUNCTION, "ln"),
    "log base": (Kind.FUNCTION, "log_base"),
    "logarithm base": (Kind.FUNCTION, "log_base"),
}


_EXPANDED_PHRASES = {
    **_PHRASES,
    **{phrase.replace(" ", separator): entry
       for phrase, entry in _LOG_ORTHOGRAPHIC_ALIASES.items()
       for separator in (" ", "-", "‐", "‑")},
    "logarithm of": (Kind.FUNCTION, "log"),
    **{phrase.replace(" ", separator): (Kind.FUNCTION, value)
       for phrase, value in _RADICAL_ALIASES.items()
       for separator in (" ", "-", "‐", "‑")},
    "integral of": (Kind.FUNCTION, "integral"),
    "integral of the": (Kind.FUNCTION, "integral"),
    "the integral of": (Kind.FUNCTION, "integral"),
    "the integral of the": (Kind.FUNCTION, "integral"),
    "asterisk": (Kind.SYMBOL, "asterisk"),
    "exponentiation of": (Kind.FUNCTION, "exp"),
    "exp": (Kind.FUNCTION, "exp"),
    "exponential of": (Kind.FUNCTION, "exp"),
    "dot": (Kind.MODIFIER, "dot"),
    "double dot": (Kind.MODIFIER, "double_dot"),
    "open parentheses": (Kind.GROUP, "("),
    "close parentheses": (Kind.GROUP, ")"),
    "the quantity of": (Kind.SCOPE, "quantity"),
    "quantity of": (Kind.SCOPE, "quantity"),
    "quantity": (Kind.SCOPE, "quantity"),
    "end quantity": (Kind.SCOPE, "end_quantity"),
    "is approximately equal to": (Kind.RELATION, "approx"),
    "approximately equal to": (Kind.RELATION, "approx"),
    "approximately equals": (Kind.RELATION, "approx"),
    "is approximately": (Kind.RELATION, "approx"),
    "is identically equal to": (Kind.RELATION, "equiv"),
    "identically equal to": (Kind.RELATION, "equiv"),
    "double prime": (Kind.MODIFIER, "double_prime"),
    "triple prime": (Kind.MODIFIER, "triple_prime"),
    "degrees": (Kind.MODIFIER, "degrees"),
    "absolute value": (Kind.FUNCTION, "abs"),
    **{name + " " + power: (Kind.FUNCTION, canonical + exponent)
       for name, canonical in (("sine", "sin"), ("sin", "sin"), ("cosine", "cos"),
                               ("cos", "cos"), ("tangent", "tan"), ("tan", "tan"))
       for power, exponent in (("squared", "2"), ("cubed", "3"))},
}
_EXPANDED_PATTERNS = tuple(
    (re.compile(r"[ \t]+".join(phrase.split()), re.IGNORECASE | re.ASCII), kind, value)
    for phrase, (kind, value) in sorted(
        _EXPANDED_PHRASES.items(), key=lambda row: (-len(row[0].split()), -len(row[0]), row[0]))
)
_EXPANDED_SYMBOLS = {**_SYMBOLS, "≈": (Kind.RELATION, "approx"),
                     "≡": (Kind.RELATION, "equiv"), "″": (Kind.MODIFIER, "double_prime"),
                     "‴": (Kind.MODIFIER, "triple_prime"), "°": (Kind.MODIFIER, "degrees")}
POSTFIX_MODIFIERS = frozenset({"prime", "double_prime", "triple_prime", "degrees", "dot", "double_dot"})
_HYPHENATED_DOT = re.compile(r"[-‐‑](double[ \t]+dot|dot)(?![\w])", re.IGNORECASE)
_HYPHENATED_POWER = re.compile(r"[-‐‑](squared|cubed)(?![\w])", re.IGNORECASE)


ORDINAL_LITERAL = re.compile(r"(?:0th|1st|2nd|3rd|[4-9]th|10th)(?![\w])", re.IGNORECASE)


def word_char(char):
    return char.isalpha() or unicodedata.category(char).startswith("M")


def phrase_at(text, start, expanded=False):
    for pattern, kind, value in (_EXPANDED_PATTERNS if expanded else _PHRASE_PATTERNS):
        match = pattern.match(text, start)
        if match is not None and (match.end() == len(text) or not word_char(text[match.end()])):
            if match.end() < len(text) and (text[match.end()].isdigit() or text[match.end()] == "_"):
                continue
            return match.end(), kind, value
    return None


def tokenize(text: str, *, expanded=False) -> tuple[Token, ...]:
    if not isinstance(text, str):
        raise ValueError("Tokenizer source must be text")
    if len(text) > MAX_SOURCE_CHARS:
        raise ValueError("Tokenizer source length limit")
    if any(char == "\x00" or 0xD800 <= ord(char) <= 0xDFFF for char in text):
        raise ValueError("Invalid tokenizer source character")
    symbols = _EXPANDED_SYMBOLS if expanded else _SYMBOLS
    tokens = []
    start = 0
    while start < len(text):
        if len(tokens) >= MAX_TOKENS:
            raise ValueError("Tokenizer token count limit")
        char = text[start]
        end = start + 1
        form = Form.RAW
        if char.isspace():
            while end < len(text) and text[end].isspace():
                end += 1
            kind, value = Kind.WHITESPACE, text[start:end]
        elif (expanded and tokens and tokens[-1].kind is Kind.SYMBOL
              and len(tokens[-1].value) == 1 and tokens[-1].end == start
              and (match := _HYPHENATED_DOT.match(text, start))):
            end = match.end()
            kind, value, form = Kind.MODIFIER, ("double_dot" if match.group(1).lower().startswith("double") else "dot"), Form.SPOKEN
        elif (expanded and tokens and tokens[-1].kind is Kind.SYMBOL
              and tokens[-1].end == start and (match := _HYPHENATED_POWER.match(text, start))):
            end = match.end()
            kind, value, form = Kind.EXPONENT, ("2" if match.group(1).lower() == "squared" else "3"), Form.SPOKEN
        elif char in _SUPERSCRIPT or char in _SUBSCRIPT:
            table = _SUPERSCRIPT if char in _SUPERSCRIPT else _SUBSCRIPT
            while end < len(text) and text[end] in table:
                end += 1
            kind = Kind.EXPONENT if table is _SUPERSCRIPT else Kind.SUBSCRIPT
            value, form = "".join(table[c] for c in text[start:end]), Form.SYMBOLIC
        elif expanded and (ordinal := ORDINAL_LITERAL.match(text, start)):
            end = ordinal.end()
            kind, value, form = Kind.WORD, ordinal.group().lower(), Form.SPOKEN
        elif match := _NUMBER.match(text, start):
            end = match.end()
            kind, value, form = Kind.NUMBER, match.group(), Form.SYMBOLIC
        elif word_char(char):
            phrase = phrase_at(text, start, expanded) if char.isascii() else None
            if phrase is not None:
                end, kind, value = phrase
                form = Form.SPOKEN
            else:
                while end < len(text) and word_char(text[end]):
                    end += 1
                word = text[start:end]
                if word in symbols:
                    kind, value = symbols[word]
                    form = Form.SYMBOLIC
                elif word.isascii() and word.lower() in _WORDS:
                    kind, value = _WORDS[word.lower()]
                    form = Form.SPOKEN
                elif len(word) == 1 and word.isascii() and word.isalpha():
                    kind, value, form = Kind.SYMBOL, word, Form.SYMBOLIC
                else:
                    kind, value = Kind.WORD, word
        elif start + 2 <= len(text) and text[start:start + 2] in symbols:
            end = start + 2
            kind, value = symbols[text[start:end]]
            form = Form.SYMBOLIC
        elif char in symbols:
            kind, value = symbols[char]
            form = Form.SYMBOLIC
        elif unicodedata.category(char).startswith("P"):
            kind, value = Kind.PUNCTUATION, char
        else:
            kind, value = Kind.UNKNOWN, char
        tokens.append(Token(kind, value, form, start, end, text[start:end]))
        start = end
    return tuple(tokens)
