from dataclasses import dataclass
import re

from transcriber.contract import Cue, TranscriptWindow

from .explicit_notation import MASS_ENERGY, NAMED_SYMBOL_RULE, NAMED_SYMBOLS, recognize_explicit
from .parser import MAX_PARSE_CHARS, EXPLICIT_ORDINALS, SYMBOLIC_ORDINALS
from .tokenizer import Form, Kind, MAX_SOURCE_CHARS, POSTFIX_MODIFIERS
from .spoken_numbers import (
    COMPACT_DIFFERENTIALS, NUMERIC_TAIL_WORDS, bounded_power_value, compact_variables,
    bounded_numeric_restatement, explicit_negation_marker, power_value_indices,
    mean_regions, restatement_indices, tokenize_explicit, trig_token,
)

NARRATION_NOTATION_VERSION = "explicit-narration-v28"
MAX_JOIN_CUES = 3
MAX_GAP_MS = 1000
MAX_JOIN_DURATION_MS = 30000
MAX_JOIN_CHARS = 3602

MATH_KINDS = frozenset({
    Kind.NUMBER, Kind.FRACTION, Kind.SCIENTIFIC, Kind.NUMERIC_INVALID, Kind.SYMBOL, Kind.OPERATOR, Kind.RELATION, Kind.POWER,
    Kind.POWER_HINT, Kind.EXPONENT, Kind.SUBSCRIPT, Kind.FUNCTION,
    Kind.GROUP, Kind.SCOPE, Kind.MODIFIER,
})
MATH_WORDS = frozenset({"mc", "square", "factorial", "power", *EXPLICIT_ORDINALS, *SYMBOLIC_ORDINALS})
CONTINUATION = frozenset({
    Kind.OPERATOR, Kind.RELATION, Kind.POWER, Kind.POWER_HINT,
})
PARTIAL_WORDS = frozenset({"divided", "multiplied", "raised", "subscript"})
UNAMBIGUOUS_NAMES = frozenset({"pi", "theta", "epsilon", "zeta", "xi", "upsilon", "hbar"})
SYMBOL_CONTEXT = frozenset({"letter", "symbol", "variable", "constant", "angle", "denote", "denoted"})
SYMBOL_PROSE_BEFORE = frozenset({"river", "raspberry", "test", "testing", "life", "not", "one"})
SYMBOL_PROSE_AFTER = frozenset({"day", "version", "versions", "test", "tests", "testing", "release",
                               "releases", "ray", "rays", "radiation", "waves", "variant", "variants",
                               "fatty", "evidence", "fraternity", "sorority", "force", "airlines"})
MASS_PREFIX = re.compile(
    r"(?<!\w)e[ \t]*(?:equals|is equal to|=)[ \t]*m[ \t]*$",
    re.IGNORECASE | re.ASCII,
)
MASS_C = re.compile(r"c(?:[ \t]|$|²)", re.IGNORECASE | re.ASCII)
MASS_LEFT = re.compile(
    r"(?<!\w)e[ \t]*(?:equals|is equal to|=)[ \t]*m[ \t]*c[ \t]*$",
    re.IGNORECASE | re.ASCII,
)
MASS_SPLIT = re.compile(r"(?<!\w)" + MASS_ENERGY.pattern + r"(?!\w)", MASS_ENERGY.flags)
SENTENCE_END = (".", "!", "?", ";", "…")
OPEN_GROUP_EDGE = re.compile(r"(?:\bopen\s+(?:parenthes(?:is|es)|brackets?)|[\[(])[\s,]*$", re.IGNORECASE)
CLOSE_GROUP_EDGE = re.compile(r"^[\s,]*(?:close\s+(?:parenthes(?:is|es)|brackets?)\b|[\])])", re.IGNORECASE)
NAMED_FACTOR_EDGE = re.compile(r"^[\s,]*asterisk\b", re.IGNORECASE)
DIFFERENTIAL_EDGE = re.compile(r"^\s*,\s*([A-Za-z]{2})(?!\w)")

EXPONENT_RESTART = re.compile(r"^\s*(?:power of|to the power of)\b", re.IGNORECASE)
SPOKEN_EXPONENT = re.compile(r"\b(?:to the power of|raised to the power of|to the power|raised to)\s+.+$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class NarrationNotation:
    start: int
    end: int
    source_text: str
    latex: str
    rule: str


@dataclass(frozen=True, slots=True)
class NotationCueSpan:
    cue_index: int
    start: int
    end: int
    start_ms: int
    end_ms: int
    source_text: str


@dataclass(frozen=True, slots=True)
class CueNotation:
    latex: str
    rule: str
    spans: tuple[NotationCueSpan, ...]

    @property
    def start_ms(self):
        return self.spans[0].start_ms

    @property
    def end_ms(self):
        return self.spans[-1].end_ms


@dataclass(frozen=True, slots=True)
class WindowNotation:
    book_key: str
    window_start_ms: int
    window_end_ms: int
    matches: tuple[CueNotation, ...]
    policy_version: str = NARRATION_NOTATION_VERSION


def word(token, value):
    return token is not None and token.kind is Kind.WORD and token.value.lower() == value


def mathematical(token, previous):
    if token.kind in MATH_KINDS:
        return True
    if token.kind is Kind.WORD:
        return token.value.lower() in MATH_WORDS or (
            word(token, "of") and previous is not None and (
                previous.kind is Kind.FUNCTION
                or (previous.kind is Kind.SCOPE and previous.value == "quantity")
                or (previous.kind is Kind.SYMBOL and previous.value in ("d", "D"))
            )
        )
    return False


def integral_marker(token):
    return token.kind is Kind.FUNCTION and token.value == "integral"


def significant(source):
    return tuple(t for t in tokenize_explicit(source) if t.kind is not Kind.WHITESPACE)


def starts_continuation(token):
    return token is not None and (
        token.kind in CONTINUATION
        or token.kind in (Kind.EXPONENT, Kind.SUBSCRIPT)
        or (token.kind is Kind.MODIFIER and token.value in POSTFIX_MODIFIERS)
        or (token.kind is Kind.GROUP and token.value in (")", "]"))
        or (token.kind is Kind.SCOPE and token.value in ("subscript", "end_exponent", "end_quantity", "all_divided_by"))
        or word(token, "factorial")
    )


def ends_continuation(token):
    return token is not None and (
        token.kind in CONTINUATION or token.kind is Kind.FUNCTION
        or (token.kind is Kind.MODIFIER and token.value not in POSTFIX_MODIFIERS)
        or (token.kind is Kind.GROUP and token.value in ("(", "["))
        or (token.kind is Kind.SCOPE and token.value not in ("end_exponent", "end_quantity"))
        or word(token, "of")
    )


def punctuation_continuation(tokens, first, last):
    if first > 0 and starts_continuation(tokens[first]):
        previous = first - 1
        while previous >= 0 and tokens[previous].kind is Kind.PUNCTUATION:
            previous -= 1
        if previous < first - 1 and previous >= 0 and mathematical(tokens[previous], None):
            return True
    following = last
    while following < len(tokens) and tokens[following].kind is Kind.PUNCTUATION:
        following += 1
    return following > last and following < len(tokens) and starts_continuation(tokens[following])


def prose_collision(run, before, after, *, signed_alternative=False):
    first, last = run[0], run[-1]
    if any(t.kind is Kind.SCIENTIFIC for t in run):
        if before is not None and before.value.lower() in ("model", "version", "serial", "code", "part"):
            return True
        if after is not None and after.start == last.end and after.kind is Kind.WORD:
            return True
    if (before is not None and before.kind is Kind.UNKNOWN
            or after is not None and after.kind is Kind.UNKNOWN):
        return True
    if (len(run) == 3 and first.kind is Kind.SYMBOL and first.form is Form.SPOKEN
            and first.value == "omega" and run[1].source_text == "-"
            and run[1].start == first.end and last.kind is Kind.NUMBER
            and last.start == run[1].end and last.value in ("3", "6", "9")):
        return True
    if last.kind is Kind.MODIFIER and last.value in POSTFIX_MODIFIERS:
        if last.value != "degrees" and first.kind is Kind.SYMBOL and first.value in ("a", "A", "I", "i"):
            return True
        if after is not None and after.value.lower() in (
                "example", "number", "numbers", "minister", "time", "suspect", "factor",
                "factors", "factorization", "rate", "rates", "fahrenheit", "celsius", "kelvin",
                "temperature", "warmer", "cooler", "outside", "heat", "weather"):
            return True
    if after is not None and after.kind is Kind.WORD:
        tail = after.value.lower()
        if tail in PARTIAL_WORDS or tail in NUMERIC_TAIL_WORDS:
            return True
        if tail == "of" and last.kind in (Kind.NUMBER, Kind.FRACTION, Kind.SCIENTIFIC):
            return True
        if (last.kind is Kind.FRACTION
                and re.search(r"\b[0-9]+(?:nd|rd|th)$", last.source_text, re.IGNORECASE)
                and tail in ("place", "rank", "position", "street", "avenue", "floor", "grade",
                             "chapter", "edition", "century", "day", "month", "round", "prize",
                             "row", "column", "birthday")):
            return True
        if last.kind is Kind.FRACTION and compact_variables(after.source_text):
            return True
        if last.kind in (Kind.NUMBER, Kind.FRACTION, Kind.SCIENTIFIC) and after.start == last.end:
            return True
        if word(last, "square") and tail in ("meter", "meters", "metre", "metres", "feet", "foot", "inch", "inches", "mile", "miles", "centimeter", "centimeters", "kilometer", "kilometers"):
            return True
        if last.kind is Kind.SYMBOL and last.value in ("a", "A", "I", "i"):
            return True
        if last.kind is Kind.EXPONENT and tail in ("away", "off"):
            return True
        if (not signed_alternative and all(t.kind in (Kind.NUMBER, Kind.OPERATOR) for t in run)
                and all(t.form is Form.SPOKEN for t in run)):
            return True
    if any(integral_marker(t) for t in run) and after is not None:
        if after.kind is Kind.WORD and after.value.lower() in ("constant", "with", "from", "to", "evaluated"):
            return True
        if after.start == last.end and after.kind is Kind.WORD:
            return True
    if before is not None and first.kind is Kind.SYMBOL and first.value in ("a", "A", "I"):
        if len(run) > 1 and run[1].kind in (Kind.SYMBOL, Kind.NUMBER):
            return True
    return False


def named_symbol_context(source, tokens, first, last):
    run = tokens[first:last]
    named = next((t for t in run if t.kind is Kind.SYMBOL and t.value in NAMED_SYMBOLS), None)
    if named is None:
        return False
    if named.form is Form.SYMBOLIC:
        return True
    before = tokens[first - 1] if first else None
    after = tokens[last] if last < len(tokens) else None
    prefix = source[:run[0].start].rstrip().lower()
    suffix = source[run[-1].end:].lstrip().lower()
    if (before is not None and before.value.lower() in SYMBOL_PROSE_BEFORE
            or after is not None and after.value.lower() in SYMBOL_PROSE_AFTER
            or re.search(r"\b(?:raspberry|life of|river)\s*$", prefix)
            or re.match(r"[-–]\s*\d", suffix)
            or re.match(r"of\s+(?:evidence|truth|difference)", suffix)):
        return False
    if any(t.kind is Kind.MODIFIER for t in run):
        return True
    if (before is not None and before.value.lower() in SYMBOL_CONTEXT
            or after is not None and after.value.lower() == "symbol"
            or re.search(r"\b(?:denoted by|represented by|value of|angle of)\s*$", prefix)):
        return True
    return named.value.lower() in UNAMBIGUOUS_NAMES


FRACTION_MATH_CONTEXT = re.compile(
    r"\b(?:angles?|triangles?|radius|radii|diameters?|circumference|hypotenuse|areas?|volumes?|"
    r"ratios?|proportions?|reciprocal|sine|cosine|tangent|focal distance|horizontal position|"
    r"vertical position|factor of|numerator|denominator|equations?|coefficients?|average|length|"
    r"(?:complete|full) turns?|generalized (?:cones?|cylinders?))\b",
    re.IGNORECASE,
)
FRACTION_COUNT_PREFIX = re.compile(
    r"\b(?:consists? of|made up of|divided into|split into|cut into|broken into|separated into)\s*$",
    re.IGNORECASE,
)
FRACTION_COMPARISON = re.compile(r"^\s+(?:is|are|was|were)\s+too\s+(?:small|large|big|high|low)\b",
                                 re.IGNORECASE)
FRACTION_RESTATEMENT = re.compile(r"^\s*(?:and|so|thus|therefore|in other words|that is)\b",
                                  re.IGNORECASE)


def fraction_context(source, run, preceding_context=""):
    if not any(t.kind is Kind.FRACTION for t in run):
        return True
    if any(t.kind in (Kind.RELATION, Kind.SYMBOL, Kind.FUNCTION, Kind.EXPONENT,
                      Kind.POWER, Kind.POWER_HINT) for t in run):
        return True
    if sum(t.kind in (Kind.NUMBER, Kind.FRACTION) for t in run) > 1:
        return True
    prefix = source[max(0, run[0].start - 60):run[0].start].lower()
    if re.search(r"\b(?:fraction|ratio)\s*$", prefix):
        return True
    if len(run) != 1 or run[0].kind is not Kind.FRACTION:
        return False
    fraction = run[0]
    numerator, denominator = map(int, fraction.value.split("/"))
    if numerator == denominator:
        return False
    left = re.split(r"[.!?;…]", source[max(0, fraction.start - 120):fraction.start])[-1]
    right = re.split(r"[.!?;…]", source[fraction.end:fraction.end + 120])[0]
    if FRACTION_COUNT_PREFIX.search(left):
        return False
    if FRACTION_MATH_CONTEXT.search(left + " " + right) or FRACTION_COMPARISON.match(right):
        return True
    return (bool(FRACTION_RESTATEMENT.match(left))
            and bool(FRACTION_MATH_CONTEXT.search(preceding_context[-120:])))


def degree_context(source, run):
    if not any(t.kind is Kind.MODIFIER and t.value == "degrees" and t.form is Form.SPOKEN
               for t in run):
        return True
    prefix = source[max(0, run[0].start - 80):run[0].start].lower()
    return (re.search(r"\b(?:angle|angles|rotation|rotate|turn|bearing|triangle)\b", prefix) is not None
            or any(t.kind is Kind.RELATION or trig_token(t) for t in run))


def compact_tail(run):
    return (len(run) >= 3 and run[-3].kind in (Kind.NUMBER, Kind.FRACTION)
            and all(t.kind is Kind.SYMBOL and len(t.source_text) == 1 for t in run[-2:])
            and run[-2].end == run[-1].start)


SPOKEN_DIFFERENTIAL_EDGE = re.compile(r"^\s*,\s*(?:d|differential)\s+of\b", re.IGNORECASE)


def spoken_differential_continuation(run, suffix):
    return (SPOKEN_DIFFERENTIAL_EDGE.match(suffix) is not None
            and any(t.kind is Kind.FUNCTION and t.value == "differential" for t in run)
            and any(t.kind is Kind.RELATION for t in run))


def incomplete_suffix(run, suffix):
    if (CLOSE_GROUP_EDGE.match(suffix) or NAMED_FACTOR_EDGE.match(suffix)
            or spoken_differential_continuation(run, suffix)):
        return True
    differential = DIFFERENTIAL_EDGE.match(suffix)
    return (differential is not None and differential.group(1) in COMPACT_DIFFERENTIALS
            and any(t.kind is Kind.FUNCTION and t.value == "differential" for t in run)
            and any(t.kind is Kind.RELATION for t in run))


def article_function_collision(run):
    return (len(run) >= 4 and run[0].kind is Kind.SYMBOL and run[0].source_text in ("a", "A")
            and (trig_token(run[1]) or run[1].value == "exp") and word(run[2], "of")
            and not any(t.kind in (Kind.RELATION, Kind.OPERATOR) for t in run))


def incomplete_boundary(source, tokens, first, last):
    run = tokens[first:last]
    prefix = source[max(0, run[0].start - 64):run[0].start]
    suffix = source[run[-1].end:run[-1].end + 64]
    if OPEN_GROUP_EDGE.search(prefix) or incomplete_suffix(run, suffix) or article_function_collision(run):
        return True
    if re.search(r"\b(?:the quantity(?: of)?|d of|differential of|integral of|reciprocal of)\s*(?:the\s+)?[, ]*\s*$",
                 prefix, re.IGNORECASE):
        return True
    if (any(trig_token(t) for t in run)
            and any(t.kind is Kind.MODIFIER and t.value == "degrees" for t in run)
            and re.match(r"\s+is\s+about\b", suffix, re.IGNORECASE)):
        return True
    if compact_tail(run) and re.match(r"\s*,\s*(?:sine|cosine|tangent|sin|cos|tan)\b",
                                      suffix, re.IGNORECASE):
        return True
    if first > 0 and tokens[first - 1].source_text == "," and run[0].kind is Kind.FUNCTION:
        boundary = first - 1
        while boundary > 0 and mathematical(tokens[boundary - 1],
                                             tokens[boundary - 2] if boundary > 1 else None):
            boundary -= 1
        if spoken_differential_continuation(tokens[boundary:first - 1],
                                           source[tokens[first - 1].start:run[-1].end]):
            return True
        prior = tokens[max(0, first - 4):first - 1]
        if compact_tail(prior):
            return True
    return False


def power_value_crosses(source, tokens, boundary):
    for i in power_value_indices(source, tokens):
        j = i + 1
        if tokens[j].kind is Kind.OPERATOR and j + 1 < len(tokens):
            j += 1
        if tokens[i - 2].start < boundary < tokens[j].end:
            yield tokens[i - 2].start


def power_value_context(source, run, after):
    if not power_value_indices(source, run):
        return True
    if not bounded_power_value(source, run):
        return False
    nominal = run[2].source_text.lower() == "of"
    if nominal and not re.search(r"\b(?:our|your|their|its|the|a|an|with)\s*$",
                                 source[:run[0].start], re.IGNORECASE):
        return False
    if after is None or after.kind is Kind.PUNCTUATION and after.source_text in (".", ",", ";", "!"):
        return True
    suffix = source[run[-1].end:]
    if re.match(r"^[ \t]+after[ \t]+all[ \t]*(?:[.!;,]|$)", suffix, re.IGNORECASE):
        return True
    return nominal and re.match(
        r"^[ \t]+(?:is|was)[ \t]+(?!not\b|about\b|approximately\b|equal\b)[A-Za-z]{3,}\b",
        suffix, re.IGNORECASE) is not None


RESTATEMENT_MEASURE_SUFFIX = re.compile(
    r"[ \t]+(?:square|cubic)[ \t]+(?:miles?|yards?|feet|foot|inches?|inch|"
    r"(?:kilo|centi|milli)?met(?:er|re)s?)(?![\w])",
    re.IGNORECASE,
)
RESTATEMENT_MORE = re.compile(
    r"^[ \t]*,?[ \t]*(?:or|and|to|through|plus|minus|times|divided|equals|which equals)\b",
    re.IGNORECASE,
)


def restatement_crosses(tokens, boundary):
    for i in restatement_indices(tokens):
        if i >= 3 and i + 1 < len(tokens) and tokens[i - 3].start < boundary < tokens[i + 1].end:
            yield tokens[i - 3].start


def restatement_unit_continuation(source, tokens, first):
    if not starts_continuation(tokens[first]):
        return False
    for i in range(max(0, first - 5), first - 1):
        if not restatement_indices(tokens[i:i + 1]) or tokens[i + 1].kind is not Kind.NUMBER:
            continue
        gap = source[tokens[i + 1].end:tokens[first].start]
        measure = RESTATEMENT_MEASURE_SUFFIX.match(gap)
        if measure is not None and re.fullmatch(r"[ \t]*,?[ \t]*", gap[measure.end():]):
            return True
    return False


def restatement_context(source, run):
    if not restatement_indices(run):
        return True
    if not bounded_numeric_restatement(run):
        return False
    suffix = source[run[-1].end:]
    measure = RESTATEMENT_MEASURE_SUFFIX.match(suffix)
    if measure is not None:
        suffix = suffix[measure.end():]
    if RESTATEMENT_MORE.match(suffix):
        return False
    suffix = suffix.lstrip(" \t")
    return not suffix or suffix[0] in ".,;!"


SIGNED_SCALAR_SUBJECT = re.compile(
    r"\b(?:number|value|residual|error|difference|coefficient|coordinate|result|"
    r"integer|scalar|quantity|score)[ \t]+(?:is|was|of|equals)"
    r"(?:[ \t]+(?:about|approximately))?[ \t]*$",
    re.IGNORECASE,
)
DETACHED_QUANTITY = re.compile(
    r"\b(?:number|count|sum|product|total|average|mean|length|area|volume|"
    r"difference|value|amount|quantity|size|weight|height|width|distance)"
    r"[ \t]+of[ \t]+(?:[A-Za-z]+[ \t]+){1,5}$",
    re.IGNORECASE,
)


def signed_scalar(run):
    return (len(run) == 2 and run[0].kind is Kind.OPERATOR
            and run[0].value in ("+", "-")
            and run[1].kind in (Kind.NUMBER, Kind.FRACTION, Kind.SCIENTIFIC))


def explicit_signed_scalar(run):
    return (signed_scalar(run) and run[1].kind is Kind.NUMBER
            and run[0].source_text.lower() in ("positive", "negative"))


def signed_scalar_prefix(source, run, preceding_context=""):
    prefix = source[:run[0].start]
    if preceding_context and not re.search(r"[.!?;…]", prefix):
        prefix = preceding_context[-120:] + " " + prefix
    return re.split(r"[.!?;…]", prefix[-160:])[-1]


def signed_scalar_alternative(source, tokens, first, last):
    run = tokens[first:last]
    if (not explicit_signed_scalar(run)
            or not SIGNED_SCALAR_SUBJECT.search(signed_scalar_prefix(source, run))
            or last + 2 >= len(tokens) or not word(tokens[last], "or")):
        return False
    other = tokens[last + 1:last + 3]
    if (not explicit_signed_scalar(other) or other[0].value == run[0].value
            or any(c not in " \t" for left, right in zip(
                tokens[last - 1:last + 2], tokens[last:last + 3])
                   for c in source[left.end:right.start])):
        return False
    suffix = source[other[-1].end:].lstrip(" \t")
    return not suffix or suffix[0] in ".,;!"


def signed_scalar_context(source, run, preceding_context):
    if not signed_scalar(run):
        return True
    prefix = signed_scalar_prefix(source, run, preceding_context)
    if explicit_negation_marker(run[0]):
        suffix = source[run[-1].end:].lstrip(" \t")
        return (SIGNED_SCALAR_SUBJECT.search(prefix) is not None
                and (not suffix or suffix[0] in ".,;!"))
    if run[0].source_text.lower() in ("plus", "minus"):
        return DETACHED_QUANTITY.search(prefix) is None
    return True


COMPACT_NUMERIC_HYPHEN = re.compile(r"[0-9]+-[0-9]+[sS]?")
EXPLICIT_ARITHMETIC_PREFIX = re.compile(
    r"\b(?:calculate|compute|evaluate|simplify|subtract)[ \t]+$", re.IGNORECASE,
)


def hyphen_operator_context(source, run, preceding_context=""):
    start, end = run[0].start, run[-1].end
    if (run[0].kind is Kind.OPERATOR and run[0].source_text == "-"
            and start > 0 and (source[start - 1].isalnum() or source[start - 1] == "_")):
        return False
    if COMPACT_NUMERIC_HYPHEN.fullmatch(source[start:end]) is None:
        return True
    prefix = signed_scalar_prefix(source, run, preceding_context)
    return EXPLICIT_ARITHMETIC_PREFIX.search(prefix) is not None


def recognize_narration(source: str, *, preceding_context="") -> tuple[NarrationNotation, ...]:
    if not isinstance(source, str) or len(source) > MAX_SOURCE_CHARS:
        raise ValueError("Invalid notation narration source")
    tokens = significant(source)
    regions = tuple(mean_regions(source))
    matches = []
    for start, end in regions:
        result = recognize_explicit(source[start:end])
        if result is not None:
            try:
                latex = result.latex()
            except ValueError:
                continue
            matches.append(NarrationNotation(start, end, source[start:end], latex, result.rule))
    first = 0
    while first < len(tokens):
        if not mathematical(tokens[first], None):
            first += 1
            continue
        last = first + 1
        while last < len(tokens):
            if (RESTATEMENT_MEASURE_SUFFIX.match(source, tokens[last - 1].end)
                    and restatement_indices(tokens[first:last])):
                break
            gap = source[tokens[last - 1].end:tokens[last].start]
            comma_before_differential = (
                tokens[last].source_text == "," and last + 2 < len(tokens)
                and tokens[last + 1].kind is Kind.FUNCTION and tokens[last + 1].value == "d_quantity"
                and any(integral_marker(t) for t in tokens[first:last]))
            if any(c not in " \t" for c in gap) or not (
                    comma_before_differential or mathematical(tokens[last], tokens[last - 1])):
                break
            last += 1
        run = tokens[first:last]
        before = tokens[first - 1] if first else None
        after = tokens[last] if last < len(tokens) else None
        start, end = run[0].start, run[-1].end
        numeric_punctuation = (after is not None and after.source_text in (",", ".", ":")
                               and last < len(tokens) - 1 and tokens[last + 1].kind is Kind.NUMBER
                               and run[-1].kind in (Kind.NUMBER, Kind.SCIENTIFIC) and after.start == end
                               and (after.source_text in (",", ":") or after.end == tokens[last + 1].start))
        numeric_suffix = (first >= 2 and before is not None and before.source_text in (",", ".", ":")
                          and tokens[first - 2].kind is Kind.NUMBER and tokens[first - 2].end == before.start
                          and run[0].kind in (Kind.NUMBER, Kind.SCIENTIFIC)
                          and (before.source_text in (",", ":") or before.end == start))
        numeric_unit = (after is not None and after.source_text in ("%", "‰", "‱")
                        and run[-1].kind in (Kind.NUMBER, Kind.FRACTION, Kind.SCIENTIFIC))
        if (not any(start < b and a < end for a, b in regions)
                and end - start <= MAX_PARSE_CHARS and not (numeric_punctuation or numeric_suffix or numeric_unit)
                and not incomplete_boundary(source, tokens, first, last)
                and not punctuation_continuation(tokens, first, last)
                and not prose_collision(run, before, after, signed_alternative=
                                        signed_scalar_alternative(source, tokens, first, last))
                and power_value_context(source, run, after)
                and restatement_context(source, run)
                and not restatement_unit_continuation(source, tokens, first)
                and signed_scalar_context(source, run, preceding_context)
                and hyphen_operator_context(source, run, preceding_context)):
            candidate = source[start:end]
            result = recognize_explicit(candidate)
            if (result is not None and degree_context(source, run) and fraction_context(source, run, preceding_context)
                    and (result.rule != NAMED_SYMBOL_RULE
                                       or named_symbol_context(source, tokens, first, last))):
                try:
                    latex = result.latex()
                except ValueError:
                    pass
                else:
                    begin, finish = start + result.start, start + result.end
                    matches.append(NarrationNotation(begin, finish, source[begin:finish], latex, result.rule))
        first = last
    return tuple(sorted(matches, key=lambda match: (match.start, match.end)))


def linked(left, right, left_tokens, right_tokens):
    lhs, rhs = left.text.rstrip(), right.text.lstrip()
    if not left_tokens or not right_tokens:
        return False
    last, first = left_tokens[-1], right_tokens[0]
    if starts_continuation(first) or ends_continuation(last):
        return True
    if lhs.endswith(",") and spoken_differential_continuation(left_tokens[:-1], ", " + rhs):
        return True
    if (not lhs.endswith(SENTENCE_END) and len(left_tokens) >= 2
            and left_tokens[-2].kind is Kind.FUNCTION and left_tokens[-2].value == "log_base"
            and last.kind is Kind.NUMBER and word(first, "of")):
        return True
    if (not lhs.endswith(SENTENCE_END) and any(integral_marker(t) for t in left_tokens)
            and first.kind is Kind.FUNCTION and first.value == "d_quantity"):
        return True
    if not lhs.endswith(SENTENCE_END) and trig_token(first):
        tail = left_tokens[:-1] if last.source_text == "," else left_tokens
        if compact_tail(tail) and any(t.kind is Kind.RELATION for t in tail):
            return True
    if (last.kind in (Kind.NUMBER, Kind.FRACTION, Kind.SCIENTIFIC, Kind.NUMERIC_INVALID)
            and first.source_text.lower() in NUMERIC_TAIL_WORDS):
        return True
    if MASS_PREFIX.search(lhs) and MASS_C.match(rhs):
        return True
    if MASS_LEFT.search(lhs) and word(first, "square"):
        return True
    if last.kind is Kind.SYMBOL and last.value.lower() == "c" and word(first, "square"):
        return True
    joined = lhs + " " + rhs
    boundary = len(lhs)
    if not lhs.endswith(SENTENCE_END) and any(a < boundary < b for a, b in mean_regions(joined)):
        return True
    if any(m.start() < boundary < m.end() for m in MASS_SPLIT.finditer(joined)):
        return True
    joined_tokens = significant(joined)
    if not lhs.endswith(SENTENCE_END) and next(power_value_crosses(joined, joined_tokens, boundary), None) is not None:
        return True
    if not lhs.endswith(SENTENCE_END) and next(restatement_crosses(joined_tokens, boundary), None) is not None:
        return True
    for token in joined_tokens:
        if (not lhs.endswith(SENTENCE_END) and token.start == boundary + 1
                and token.kind is Kind.RELATION and token.source_text.lower().split() == ["which", "equals"]):
            return True
        if not (token.start < boundary < token.end and token.kind in MATH_KINDS):
            continue
        if integral_marker(token) and any(
                t.end <= token.start and t.kind in (Kind.RELATION, Kind.OPERATOR, Kind.POWER,
                                                    Kind.POWER_HINT, Kind.EXPONENT, Kind.FUNCTION)
                for t in left_tokens):
            continue
        return True
    return False


def join_source(cues):
    pieces, positions = [], []
    cursor = 0
    for cue in cues:
        if pieces:
            cursor += 1
        positions.append(cursor)
        pieces.append(cue.text)
        cursor += len(cue.text)
    return " ".join(pieces), tuple(positions)


def project(match, cues, positions, first):
    spans = []
    for index, (cue, position) in enumerate(zip(cues, positions)):
        start = max(0, match.start - position)
        end = min(len(cue.text), match.end - position)
        if start >= end:
            continue
        while start < end and cue.text[start] in " \t":
            start += 1
        while end > start and cue.text[end - 1] in " \t":
            end -= 1
        if start < end:
            spans.append(NotationCueSpan(first + index, start, end, cue.start_ms,
                                         cue.end_ms, cue.text[start:end]))
    if not spans:
        raise ValueError("Notation has no source cue span")
    return CueNotation(match.latex, match.rule, tuple(spans))


def recognize_run(cues, first, preceding_cue=None):
    if len(cues) > MAX_JOIN_CUES:
        return ()
    if len(cues) > 1:
        if cues[-1].end_ms - cues[0].start_ms > MAX_JOIN_DURATION_MS:
            return ()
        if any(right.start_ms - left.end_ms > MAX_GAP_MS
               or left.text.rstrip().endswith(SENTENCE_END)
               for left, right in zip(cues, cues[1:])):
            return ()
    source, positions = join_source(cues)
    if len(source) > MAX_JOIN_CHARS:
        return ()
    context = ""
    if (preceding_cue is not None
            and 0 <= cues[0].start_ms - preceding_cue.end_ms <= MAX_GAP_MS
            and not preceding_cue.text.rstrip().endswith(SENTENCE_END)):
        context = preceding_cue.text
    return tuple(project(match, cues, positions, first)
                 for match in recognize_narration(source, preceding_context=context))


def incomplete_following_cue(match, cue, next_cue):
    if next_cue is None or not 0 <= next_cue.start_ms - cue.end_ms <= MAX_GAP_MS:
        return False
    last = match.spans[-1]
    lhs = cue.text.rstrip()
    joined = lhs + " " + next_cue.text.lstrip()
    joined_tokens = significant(joined)
    if not lhs.endswith(SENTENCE_END) and any(
            a < len(lhs) < b and a < last.end and last.start < b
            for a, b in mean_regions(joined)):
        return True
    if not lhs.endswith(SENTENCE_END) and any(
            last.start <= start < last.end
            for start in (*power_value_crosses(joined, joined_tokens, len(lhs)),
                          *restatement_crosses(joined_tokens, len(lhs)))):
        return True
    if cue.text[last.end:].strip(" \t,.!?;…"):
        return False
    source = " ".join(span.source_text for span in match.spans)
    if SPOKEN_EXPONENT.search(source) is not None and EXPONENT_RESTART.match(next_cue.text) is not None:
        return True
    if not cue.text.rstrip().endswith(SENTENCE_END):
        following = significant(next_cue.text)
        if following and starts_continuation(following[0]):
            return True
        if following and following[0].kind is Kind.FUNCTION and following[0].value == "d_quantity":
            parts = significant(source)
            if (len(parts) == 2 and parts[0].kind is Kind.OPERATOR
                    and parts[0].value in ("+", "-") and parts[1].kind is Kind.SYMBOL):
                return True
        if incomplete_suffix(significant(source), next_cue.text):
            return True
        if cue.text.rstrip().endswith(",") and incomplete_suffix(significant(source), ", " + next_cue.text):
            return True
    if (not cue.text.rstrip().endswith(SENTENCE_END)
            and re.match(r"\s*(?:sine|cosine|tangent|sin|cos|tan)\b", next_cue.text, re.IGNORECASE)
            and compact_tail(significant(source))):
        return True
    return False


def incomplete_preceding_cue(match, cue, previous_cue):
    if previous_cue is None or not 0 <= cue.start_ms - previous_cue.end_ms <= MAX_GAP_MS:
        return False
    lhs = previous_cue.text.rstrip()
    rhs = cue.text.lstrip()
    offset = len(lhs) + 1 - (len(cue.text) - len(rhs))
    first = match.spans[0]
    if not lhs.endswith(SENTENCE_END) and any(
            a < len(lhs) < b and a < offset + first.end and offset + first.start < b
            for a, b in mean_regions(lhs + " " + rhs)):
        return True
    if cue.text[:match.spans[0].start].strip(" \t,"):
        return False
    if OPEN_GROUP_EDGE.search(previous_cue.text):
        return True
    if previous_cue.text.rstrip().endswith(SENTENCE_END):
        return False
    before = significant(previous_cue.text)
    current = significant(cue.text)
    if not before or not current:
        return False
    if previous_cue.text.rstrip().endswith(",") and spoken_differential_continuation(before[:-1], ", " + cue.text):
        return True
    prior = before[-2] if before[-1].source_text == "," and len(before) > 1 else before[-1]
    return ((starts_continuation(current[0]) and mathematical(prior, None))
            or ends_continuation(prior))


def recognize_window(window: TranscriptWindow, following_window=None, preceding_window=None) -> WindowNotation:
    if type(window) is not TranscriptWindow or any(type(cue) is not Cue for cue in window.cues):
        raise ValueError("Expected a validated transcript window")
    window = TranscriptWindow(window.identity, window.start_ms, window.end_ms, window.cues)
    following_cue = None
    if (type(following_window) is TranscriptWindow and following_window.identity == window.identity
            and following_window.start_ms == window.end_ms and following_window.cues
            and type(following_window.cues[0]) is Cue):
        following_cue = following_window.cues[0]
    preceding_cue = None
    if (type(preceding_window) is TranscriptWindow and preceding_window.identity == window.identity
            and preceding_window.end_ms == window.start_ms and preceding_window.cues
            and type(preceding_window.cues[-1]) is Cue):
        preceding_cue = preceding_window.cues[-1]
    tokens = tuple(significant(cue.text) for cue in window.cues)
    matches = []
    first = 0
    for index in range(1, len(window.cues) + 1):
        if index < len(window.cues) and linked(window.cues[index - 1], window.cues[index],
                                                tokens[index - 1], tokens[index]):
            continue
        neighbor = window.cues[first - 1] if first else preceding_cue
        matches.extend(recognize_run(window.cues[first:index], first, neighbor))
        first = index
    complete = []
    for match in matches:
        index = match.spans[-1].cue_index
        next_cue = window.cues[index + 1] if index + 1 < len(window.cues) else following_cue
        start_index = match.spans[0].cue_index
        previous_cue = window.cues[start_index - 1] if start_index else preceding_cue
        if (not incomplete_following_cue(match, window.cues[index], next_cue)
                and not incomplete_preceding_cue(match, window.cues[start_index], previous_cue)):
            complete.append(match)
    return WindowNotation(window.identity.cache_key(), window.start_ms, window.end_ms, tuple(complete))
