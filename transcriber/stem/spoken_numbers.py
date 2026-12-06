import re
from fractions import Fraction

from .tokenizer import Form, Kind, NUMBERS, Token, tokenize

SMALL = {word: i for i, word in enumerate(NUMBERS)}
TENS = {word: i * 10 for i, word in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
SCALES = {"thousand": 1000, "million": 1000000, "billion": 1000000000,
          "trillion": 1000000000000}
FRACTIONS = {
    "half": (2, False), "halves": (2, True),
    "quarter": (4, False), "quarters": (4, True),
    "2nd": (2, False), "3rd": (3, False), "4th": (4, False),
    "5th": (5, False), "6th": (6, False), "7th": (7, False),
    "8th": (8, False), "9th": (9, False), "10th": (10, False),
    **{word + suffix: (n, bool(suffix))
       for n, word in ((3, "third"), (4, "fourth"), (5, "fifth"),
                       (6, "sixth"), (7, "seventh"), (8, "eighth"), (9, "ninth"),
                       (10, "tenth"), (100, "hundredth"), (1000, "thousandth"))
       for suffix in ("", "s")},
}
NUMBER_WORDS = frozenset(SMALL) | frozenset(TENS) | frozenset(SCALES) | {"hundred", "point"}
NUMERIC_TAIL_WORDS = frozenset(SCALES) | frozenset(FRACTIONS) | {
    "hundred", "point", "quadrillion", "quintillion", "dozen", "dozens",
    "percent", "percentage", "percentages", "per", "cent", "thousandths",
    "millionth", "millionths", "billionth", "billionths", "decimal", "decimals",
}
HYPHENS = frozenset("-‐‑")
GROUPED = re.compile(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?")
DIGITS = re.compile(r"[0-9]+")
DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]+)?")
MAX_INTEGER = 999999999999999
MAX_DECIMAL_DIGITS = 32
SCIENTIFIC = re.compile(r"[eE](?:[+\-−]+(?:[0-9]+(?:\.[0-9]+)*[\w]*)?|[0-9]+(?:\.[0-9]+)*[\w]*)")
SCIENTIFIC_EXPONENT = re.compile(r"[eE]([+\-−]?)([0-9]{1,3})")


def unit(word):
    if word in SMALL and SMALL[word] < 10:
        return SMALL[word]
    if len(word) == 1 and DIGITS.fullmatch(word):
        return int(word)
    return None


def under_hundred(words):
    if len(words) == 1:
        if words[0] in SMALL:
            return SMALL[words[0]]
        if words[0] in TENS:
            return TENS[words[0]]
        if DIGITS.fullmatch(words[0]) and len(words[0]) <= 2:
            return int(words[0])
    if len(words) == 2 and words[0] in TENS:
        digit = unit(words[1])
        if digit is not None and digit > 0:
            return TENS[words[0]] + digit
    raise ValueError("invalid spoken number")


def under_thousand(words):
    if len(words) >= 2 and words[1] == "hundred":
        digit = unit(words[0])
        if not digit:
            raise ValueError("invalid hundred")
        rest = words[2:]
        if rest and rest[0] == "and":
            rest = rest[1:]
            if not rest:
                raise ValueError("dangling conjunction")
        return digit * 100 + (under_hundred(rest) if rest else 0)
    return under_hundred(words)


def integer(words):
    if len(words) == 1 and DIGITS.fullmatch(words[0]):
        if len(words[0]) > 15:
            raise ValueError("spoken integer limit")
        return int(words[0])
    total, previous, start = 0, MAX_INTEGER + 1, 0
    for i, word in enumerate(words):
        if word not in SCALES:
            continue
        scale = SCALES[word]
        group = under_thousand(words[start:i])
        if not group or scale >= previous:
            raise ValueError("invalid scale order")
        total += group * scale
        previous, start = scale, i + 1
    rest = words[start:]
    if rest and rest[0] == "and" and total:
        rest = rest[1:]
        if not rest:
            raise ValueError("dangling conjunction")
    if rest:
        total += under_thousand(rest)
    elif not total:
        raise ValueError("missing integer")
    if total > MAX_INTEGER:
        raise ValueError("spoken integer limit")
    return total


def normalized_value(words):
    if len(words) == 1 and DECIMAL.fullmatch(words[0]):
        return Kind.NUMBER, words[0]
    if words[-1] in FRACTIONS:
        denominator, plural = FRACTIONS[words[-1]]
        numerator = integer(words[:-1])
        if numerator < 1 or numerator > 9999 or plural != (numerator != 1):
            raise ValueError("invalid fraction")
        return Kind.FRACTION, f"{numerator}/{denominator}"
    if "point" in words:
        if words.count("point") != 1:
            raise ValueError("repeated decimal point")
        point = words.index("point")
        whole = integer(words[:point]) if point else 0
        digits = []
        for word in words[point + 1:]:
            if word in SMALL and SMALL[word] < 10:
                digits.append(str(SMALL[word]))
            elif DIGITS.fullmatch(word):
                digits.append(word)
            else:
                raise ValueError("decimal digits required")
        tail = "".join(digits)
        if not 1 <= len(tail) <= MAX_DECIMAL_DIGITS:
            raise ValueError("decimal precision limit")
        return Kind.NUMBER, f"{whole}.{tail}"
    return Kind.NUMBER, str(integer(words))


def numeric_word(token):
    return token.source_text.lower()


def numeric_part(token):
    return token.kind is Kind.NUMBER or numeric_word(token) in NUMBER_WORDS or numeric_word(token) in FRACTIONS


def horizontal_gap(source, left, right):
    return all(c in " \t" for c in source[left.end:right.start])


COMPACT_VARIABLES = frozenset("abchkmnprstuvwxyz")
COMPACT_EXCLUSIONS = frozenset({
    "am", "an", "as", "at", "ax", "by", "cm", "ft", "hr", "km", "mm",
    "ms", "ns", "pm", "ps", "us", "ws", "wh", "yr", "yd", "nm", "nt",
    "hz", "kh", "pa", "mp", "kp", "na", "ma", "ka", "mw", "kw", "aw", "ah",
    "mh", "nh", "ph", "rh", "bh", "bar", "db", "kb", "mb", "gb", "tb", "pb",
})


def compact_variables(word):
    return (len(word) == 2 and word.isascii() and word.isalpha()
            and all(c in COMPACT_VARIABLES for c in word.lower())
            and word.lower() not in COMPACT_EXCLUSIONS)


def expand_compact_products(source, tokens):
    result = []
    for index, token in enumerate(tokens):
        previous = tokens[index - 1] if index else None
        attached = (previous is not None and previous.kind is Kind.NUMBER
                    and previous.form is Form.SYMBOLIC and previous.end == token.start)
        fractional = (previous is not None and previous.kind is Kind.FRACTION and index >= 2
                      and tokens[index - 2].kind is Kind.RELATION
                      and horizontal_gap(source, previous, token))
        fractional_lhs = (previous is not None and previous.kind is Kind.FRACTION
                          and index + 1 < len(tokens)
                          and tokens[index + 1].kind is Kind.RELATION
                          and tokens[index + 1].value == "="
                          and horizontal_gap(source, previous, token)
                          and horizontal_gap(source, token, tokens[index + 1]))
        if token.kind is Kind.WORD and (attached or fractional or fractional_lhs) and compact_variables(token.source_text):
            result.extend(Token(Kind.SYMBOL, char, Form.SYMBOLIC, token.start + offset,
                                token.start + offset + 1, char)
                          for offset, char in enumerate(token.source_text))
        elif attached and token.kind is Kind.WORD:
            result.append(Token(Kind.NUMERIC_INVALID, token.value, token.form,
                                token.start, token.end, token.source_text))
        else:
            result.append(token)
    return result


TRIG_FUNCTIONS = frozenset({"sin", "cos", "tan", "sin2", "cos2", "tan2",
                            "sin3", "cos3", "tan3"})


def trig_token(token):
    return token.kind is Kind.FUNCTION and token.value in TRIG_FUNCTIONS


def compact_coefficient(tokens, index):
    if index < 3:
        return False
    number, first, second = tokens[index - 3:index]
    return (number.kind is Kind.NUMBER and number.form is Form.SYMBOLIC
            and first.kind is Kind.SYMBOL and second.kind is Kind.SYMBOL
            and len(first.source_text) == len(second.source_text) == 1
            and number.end == first.start and first.end == second.start)


def equation_product(tokens, index):
    if not compact_coefficient(tokens, index) or index < 4:
        return False
    operator = tokens[index - 4]
    if operator.kind is not Kind.OPERATOR or operator.value not in ("+", "-", "*", "dot"):
        return False
    for token in reversed(tokens[:index - 4]):
        if token.kind is Kind.RELATION:
            return True
        if token.kind in (Kind.PUNCTUATION, Kind.UNKNOWN, Kind.WORD, Kind.NUMERIC_INVALID):
            return False
    return False


def normalize_named_functions(source, tokens):
    result = []
    i = 0
    while i < len(tokens):
        row = tokens[i:i + 11]
        if (len(row) == 11 and latin_variable(row[0]) and row[0].value.isupper()
                and row[0].value not in "AID"
                and all(row[j].kind is Kind.SYMBOL and row[j].value == row[0].value for j in (4, 8))
                and all(row[j].kind is Kind.WORD and row[j].value.lower() == "of" for j in (1, 5, 9))
                and row[2].kind is Kind.WORD and compact_variables(row[2].source_text)
                and latin_variable(row[6]) and latin_variable(row[10])
                and row[2].source_text == row[6].value + row[10].value
                and row[3].kind is Kind.RELATION and row[3].value == "="
                and row[7].kind is Kind.OPERATOR and row[7].value in ("+", "*")
                and all(horizontal_gap(source, left, right) for left, right in zip(row, row[1:]))):
            def marker(j):
                return Token(Kind.FUNCTION, "named:" + row[j].value, Form.SPOKEN,
                             row[j].start, row[j + 1].end, source[row[j].start:row[j + 1].end])
            product = row[2]
            result.extend((marker(0),
                           Token(Kind.SYMBOL, product.source_text[0], Form.SYMBOLIC,
                                 product.start, product.start + 1, product.source_text[0]),
                           Token(Kind.SYMBOL, product.source_text[1], Form.SYMBOLIC,
                                 product.start + 1, product.end, product.source_text[1]),
                           row[3], marker(4), row[6], row[7], marker(8), row[10]))
            i += 11
            continue
        result.append(tokens[i])
        i += 1
    return result


def normalize_inverse_continuation(source, tokens):
    result = []
    i = 0
    while i < len(tokens):
        row = tokens[i:i + 12]
        if (len(row) == 12
                and row[0].kind is Kind.FUNCTION and row[0].value == "log"
                and row[1].kind is Kind.WORD and row[1].value.lower() == "of"
                and row[2].kind is Kind.FUNCTION and row[2].value == "exp"
                and row[2].source_text.lower().split()[-1] == "of"
                and latin_variable(row[3]) and row[4].kind is Kind.RELATION and row[4].value == "="
                and row[5].kind is Kind.FUNCTION and row[5].value == "exp"
                and row[5].source_text.lower().split()[-1] == "of"
                and row[6].kind is Kind.FUNCTION and row[6].value == "log"
                and row[7].kind is Kind.WORD and row[7].value.lower() == "of"
                and latin_variable(row[8]) and row[8].value == row[3].value
                and row[9].kind is Kind.WORD and row[9].value.lower() == "which"
                and row[10].kind is Kind.RELATION and row[10].value == "="
                and latin_variable(row[11]) and row[11].value == row[3].value
                and all(horizontal_gap(source, left, right) for left, right in zip(row, row[1:]))):
            result.extend(row[:9])
            result.append(Token(Kind.RELATION, "=", Form.SPOKEN, row[9].start,
                                row[10].end, source[row[9].start:row[10].end]))
            result.append(row[11])
            i += 12
            continue
        result.append(tokens[i])
        i += 1
    return result


def normalize_log_tokens(source, tokens):
    result = []
    for index, token in enumerate(tokens):
        if (index >= 2 and token.kind is Kind.WORD and token.value.lower() == "of"
                and tokens[index - 2].kind is Kind.FUNCTION and tokens[index - 2].value == "log_base"
                and tokens[index - 1].kind is Kind.NUMBER
                and horizontal_gap(source, tokens[index - 2], tokens[index - 1])
                and horizontal_gap(source, tokens[index - 1], token)):
            result.append(Token(Kind.SCOPE, "log_argument", token.form, token.start, token.end, token.source_text))
        elif (index >= 2 and token.kind is Kind.WORD and compact_variables(token.source_text)
              and tokens[index - 2].kind is Kind.FUNCTION and tokens[index - 2].value in ("log", "ln")
              and tokens[index - 1].kind is Kind.WORD and tokens[index - 1].value.lower() == "of"
              and horizontal_gap(source, tokens[index - 2], tokens[index - 1])
              and horizontal_gap(source, tokens[index - 1], token)):
            result.extend(Token(Kind.SYMBOL, char, Form.SYMBOLIC, token.start + offset,
                                token.start + offset + 1, char)
                          for offset, char in enumerate(token.source_text))
        else:
            result.append(token)
    return result


def normalize_function_tokens(source, tokens):
    result = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        following = tokens[i + 1] if i + 1 < len(tokens) else None
        if (following is not None and token.source_text in ("d", "differential", "Differential")
                and following.kind is Kind.WORD and following.value.lower() == "of"
                and horizontal_gap(source, token, following)):
            result.append(Token(Kind.FUNCTION, "differential", Form.SPOKEN, token.start,
                                following.end, source[token.start:following.end]))
            i += 2
            continue
        if (token.kind is Kind.WORD and token.value.lower() == "the"
                and following is not None and following.kind is Kind.FUNCTION
                and following.value in ("sqrt", "cbrt")
                and i + 2 < len(tokens) and tokens[i + 2].kind is Kind.WORD
                and tokens[i + 2].value.lower() == "of"
                and result and horizontal_gap(source, result[-1], token)
                and horizontal_gap(source, token, following)
                and horizontal_gap(source, following, tokens[i + 2])):
            differential = result[-1].kind is Kind.FUNCTION and result[-1].value == "differential"
            quantity_product = (len(result) >= 3 and result[-3].kind is Kind.SCOPE
                                and result[-3].value == "quantity"
                                and result[-2].kind is Kind.NUMBER
                                and result[-1].kind is Kind.OPERATOR
                                and result[-1].value == "*" and result[-1].form is Form.SPOKEN)
            if differential or quantity_product:
                result.append(Token(Kind.FUNCTION, following.value, following.form,
                                    token.start, following.end, source[token.start:following.end]))
                i += 2
                continue
        if (token.source_text == "," and following is not None and trig_token(following)
                and equation_product(tokens, i) and horizontal_gap(source, token, following)):
            argument_index = i + 2
            argument_comma = argument_index < len(tokens) and tokens[argument_index].source_text == ","
            if argument_comma:
                argument_index += 1
            if (argument_index + 1 < len(tokens)
                    and tokens[argument_index].kind is Kind.MODIFIER
                    and tokens[argument_index].value in ("uppercase", "lowercase")
                    and tokens[argument_index + 1].kind is Kind.SYMBOL
                    and all(horizontal_gap(source, left, right)
                            for left, right in zip(tokens[i:argument_index + 1],
                                                   tokens[i + 1:argument_index + 2]))):
                result.append(Token(Kind.SCOPE, "trig_product_separator", Form.SPOKEN,
                                    token.start, token.end, token.source_text))
                result.append(following)
                if argument_comma:
                    comma = tokens[i + 2]
                    result.append(Token(Kind.SCOPE, "trig_argument_separator", Form.SPOKEN,
                                        comma.start, comma.end, comma.source_text))
                i = argument_index
                continue
        if (token.kind is Kind.WORD and token.value.lower() == "is"
                and following is not None and following.kind is Kind.WORD
                and following.value.lower() == "about" and i >= 3
                and i + 2 < len(tokens) and tokens[i + 2].kind is Kind.NUMBER
                and tokens[i - 1].kind is Kind.MODIFIER and tokens[i - 1].value == "degrees"
                and tokens[i - 2].kind is Kind.NUMBER
                and (trig_token(tokens[i - 3]) or (i >= 4
                     and tokens[i - 3].kind is Kind.WORD and tokens[i - 3].value.lower() == "of"
                     and trig_token(tokens[i - 4])))
                and horizontal_gap(source, tokens[i - 1], token)
                and horizontal_gap(source, token, following)
                and horizontal_gap(source, following, tokens[i + 2])):
            result.append(Token(Kind.RELATION, "approx", Form.SPOKEN, token.start,
                                following.end, source[token.start:following.end]))
            i += 2
            continue
        result.append(token)
        i += 1
    return result


CALCULUS_QUANTITIES = frozenset({"d_quantity", "delta_quantity", "Delta_quantity"})
COMPACT_DIFFERENTIALS = frozenset({"dx", "dy", "dz", "dt", "dr", "dh", "dw", "du", "dv",
                                   "ds", "dA", "dL", "dS", "dV", "dW", "dX", "dY", "dR", "dT"})


def latin_variable(token):
    return (token.kind is Kind.SYMBOL and len(token.value) == 1
            and token.value.isascii() and token.value.isalpha())


EQUATION_DIFFERENTIALS = frozenset({"da", "db", "dc", "dC", "dB"})
EQUATION_DIFFERENTIAL_PRODUCTS = frozenset({"udv", "vdu"})


def equation_differential_word(token):
    if token.kind is not Kind.WORD:
        return False
    text = token.source_text
    if text in COMPACT_DIFFERENTIALS or text in EQUATION_DIFFERENTIALS:
        return True
    if text in EQUATION_DIFFERENTIAL_PRODUCTS:
        return True
    return (len(text) == 3 and text[0].isascii() and text[0].isupper()
            and text[1:] in COMPACT_DIFFERENTIALS | EQUATION_DIFFERENTIALS
            and text[2].isupper())


def normalize_calculus_tokens(source, tokens):
    equation_context = (any(t.kind is Kind.RELATION and t.value == "=" for t in tokens)
                        and sum(equation_differential_word(t) for t in tokens) >= 2)
    result = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if (token.kind is Kind.WORD and len(token.source_text) == 2
                and token.source_text[0] in ("Δ", "δ")
                and token.source_text[1].isascii() and token.source_text[1].isalpha()):
            prefix, variable = token.source_text
            value = "Delta_quantity" if prefix == "Δ" else "delta_quantity"
            result.append(Token(Kind.FUNCTION, value, Form.SYMBOLIC,
                                token.start, token.start + 1, prefix))
            result.append(Token(Kind.SYMBOL, variable, Form.SYMBOLIC,
                                token.start + 1, token.end, variable))
            i += 1
            continue
        if (token.kind is Kind.WORD and token.source_text in COMPACT_DIFFERENTIALS
                or equation_context and equation_differential_word(token)):
            text = token.source_text
            start = token.start
            if len(text) == 3:
                result.append(Token(Kind.SYMBOL, text[0], Form.SYMBOLIC,
                                    start, start + 1, text[0]))
                start += 1
            result.append(Token(Kind.FUNCTION, "d_quantity", Form.SYMBOLIC,
                                start, start + 1, "d"))
            result.append(Token(Kind.SYMBOL, text[-1], Form.SYMBOLIC,
                                start + 1, token.end, text[-1]))
            i += 1
            continue
        delta_index = i
        explicit_case = None
        if token.kind is Kind.MODIFIER and token.value in ("uppercase", "lowercase") and i + 1 < len(tokens):
            delta_index += 1
            explicit_case = token.value
        delta = tokens[delta_index]
        if (delta.kind is Kind.SYMBOL and delta.value in ("delta", "Delta")
                and delta_index + 1 < len(tokens)
                and latin_variable(tokens[delta_index + 1])
                and horizontal_gap(source, delta, tokens[delta_index + 1])
                and (explicit_case is None or horizontal_gap(source, token, delta))):
            upper = explicit_case == "uppercase" or (explicit_case is None and delta.value == "Delta")
            result.append(Token(Kind.FUNCTION, "Delta_quantity" if upper else "delta_quantity",
                                delta.form, token.start, delta.end, source[token.start:delta.end]))
            i = delta_index + 1
            continue
        result.append(token)
        i += 1
    return result


def radical_chain_rule(tokens):
    if len(tokens) != 16:
        return False
    radical = tokens[2].value
    if radical not in ("sqrt", "cbrt"):
        return False
    expected = (
        (Kind.FUNCTION, "differential"), (Kind.FUNCTION, "cos"),
        (Kind.FUNCTION, radical), (Kind.WORD, "of"), (Kind.SYMBOL, tokens[4].value),
        (Kind.RELATION, "="), (Kind.OPERATOR, "-"), (Kind.FUNCTION, "sin"),
        (Kind.FUNCTION, radical), (Kind.WORD, "of"), (Kind.SYMBOL, tokens[4].value),
        (tokens[11].kind, tokens[11].value), (Kind.FUNCTION, "differential"),
        (Kind.FUNCTION, radical), (Kind.WORD, "of"), (Kind.SYMBOL, tokens[4].value),
    )
    return (all((t.kind, t.value) == pair for t, pair in zip(tokens, expected))
            and all(latin_variable(tokens[i]) and tokens[i].value == tokens[4].value
                    for i in (4, 10, 15))
            and ((tokens[11].kind is Kind.PUNCTUATION and tokens[11].value == ",")
                 or (tokens[11].kind is Kind.SCOPE and tokens[11].value == "chain_product_separator")))


def normalize_radical_chain_tokens(source, tokens):
    result = list(tokens)
    for i in range(len(tokens) - 15):
        row = tokens[i:i + 16]
        if (radical_chain_rule(row) and row[11].kind is Kind.PUNCTUATION
                and all(horizontal_gap(source, left, right) for left, right in zip(row, row[1:]))):
            comma = row[11]
            result[i + 11] = Token(Kind.SCOPE, "chain_product_separator", Form.SPOKEN,
                                   comma.start, comma.end, comma.source_text)
    return result


POWER_VALUE_CONNECTOR = re.compile(
    r"(?:(?:value[ \t]+)?(?:is|was)(?:[ \t]+(?:about|approximately))?|of)(?![\w])",
    re.IGNORECASE,
)
POWER_VALUE_EXISTING = frozenset({"is approximately"})
POWER_VALUE_STATISTIC = re.compile(r"[Rr][\-‐‑]squared", re.IGNORECASE | re.ASCII)


def power_value_subject(source, left, exponent):
    return (latin_variable(left) and exponent.kind is Kind.EXPONENT
            and exponent.value in ("2", "3")
            and horizontal_gap(source, left, exponent))


def power_value_relation(token):
    phrase = " ".join(token.source_text.lower().split())
    return (token.kind is Kind.RELATION and token.form is Form.SPOKEN
            and phrase not in POWER_VALUE_EXISTING
            and POWER_VALUE_CONNECTOR.fullmatch(phrase) is not None)


def power_value_indices(source, tokens):
    return tuple(i for i in range(2, len(tokens) - 1)
                 if power_value_relation(tokens[i])
                 and power_value_subject(source, tokens[i - 2], tokens[i - 1]))


def bounded_power_value(source, tokens):
    indices = power_value_indices(source, tokens)
    if not indices:
        return True
    if indices != (2,) or len(tokens) not in (4, 5) or tokens[-1].kind is not Kind.NUMBER:
        return False
    return len(tokens) == 4 or (tokens[3].kind is Kind.OPERATOR and tokens[3].value in ("+", "-"))


def normalize_power_value_relations(source, tokens):
    result = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if (len(result) >= 2 and power_value_subject(source, result[-2], result[-1])
                and horizontal_gap(source, result[-1], token)
                and (marker := POWER_VALUE_CONNECTOR.match(source, token.start))):
            phrase = " ".join(marker.group().lower().split())
            nominal = phrase == "of"
            statistic = POWER_VALUE_STATISTIC.fullmatch(
                source[result[-2].start:result[-1].end]) is not None
            j = i
            while j < len(tokens) and tokens[j].end <= marker.end():
                j += 1
            if (j > i and tokens[j - 1].end == marker.end() and j < len(tokens)
                    and phrase not in POWER_VALUE_EXISTING and (not nominal or statistic)
                    and horizontal_gap(source, tokens[j - 1], tokens[j])):
                scalar = j
                if tokens[scalar].kind is Kind.OPERATOR and tokens[scalar].value in ("+", "-"):
                    scalar += 1
                if scalar < len(tokens) and (scalar == j or horizontal_gap(source, tokens[j], tokens[scalar])):
                    number = tokens[scalar]
                    leading_decimal = (number.source_text == "." and scalar + 1 < len(tokens)
                                       and tokens[scalar + 1].kind in (Kind.NUMBER, Kind.NUMERIC_INVALID, Kind.SCIENTIFIC)
                                       and tokens[scalar + 1].form is Form.SYMBOLIC
                                       and number.end == tokens[scalar + 1].start)
                    if number.kind in (Kind.NUMBER, Kind.NUMERIC_INVALID, Kind.FRACTION, Kind.SCIENTIFIC) or leading_decimal:
                        relation = "approx" if phrase.endswith(("about", "approximately")) else "="
                        result.append(Token(Kind.RELATION, relation, Form.SPOKEN, token.start,
                                            marker.end(), source[token.start:marker.end()]))
                        if leading_decimal:
                            result.extend(tokens[j:scalar])
                            end = tokens[scalar + 1].end
                            digits = tokens[scalar + 1].value
                            valid = (tokens[scalar + 1].kind is Kind.NUMBER and DIGITS.fullmatch(digits)
                                     and len(digits) <= MAX_DECIMAL_DIGITS)
                            kind = Kind.NUMBER if valid else Kind.NUMERIC_INVALID
                            value = "0." + digits if valid else source[number.start:end]
                            result.append(Token(kind, value, Form.SYMBOLIC, number.start,
                                                end, source[number.start:end]))
                            i = scalar + 2
                        else:
                            i = j
                        continue
        result.append(token)
        i += 1
    return result


RESTATEMENT_SEPARATOR = re.compile(r",[ \t]+or", re.IGNORECASE)


def restatement_number(source, tokens, i):
    if i >= len(tokens):
        return None
    token = tokens[i]
    if token.kind in (Kind.NUMBER, Kind.NUMERIC_INVALID):
        return token, i + 1
    if (token.kind is Kind.SYMBOL and token.source_text.lower() == "a"
            and i + 1 < len(tokens) and horizontal_gap(source, token, tokens[i + 1])):
        scale = {"hundred": 100, **SCALES}.get(tokens[i + 1].source_text.lower())
        if scale is not None:
            end = tokens[i + 1].end
            return Token(Kind.NUMBER, str(scale), Form.SPOKEN, token.start, end,
                         source[token.start:end]), i + 2
    return None


def restatement_value(token):
    if (token.kind is not Kind.NUMBER or not DECIMAL.fullmatch(token.value)
            or len(token.value.split(".")[0]) > 15
            or ("." in token.value and len(token.value.split(".")[1]) > MAX_DECIMAL_DIGITS)):
        return None
    return Fraction(token.value)


def restatement_marker(token):
    return (token.kind in (Kind.RELATION, Kind.NUMERIC_INVALID)
            and RESTATEMENT_SEPARATOR.fullmatch(token.source_text) is not None)


def restatement_indices(tokens):
    return tuple(i for i, token in enumerate(tokens) if restatement_marker(token))


def bounded_numeric_restatement(tokens):
    indices = restatement_indices(tokens)
    if not indices:
        return True
    if (indices != (3,) or len(tokens) != 5
            or tokens[1].kind is not Kind.OPERATOR or tokens[1].value != "*"
            or tokens[3].kind is not Kind.RELATION or tokens[3].value != "="):
        return False
    left, right, result = (restatement_value(tokens[i]) for i in (0, 2, 4))
    return None not in (left, right, result) and left * right == result


def numeric_restatement_at(source, tokens, i):
    lhs = restatement_number(source, tokens, i)
    if lhs is None:
        return None
    left, j = lhs
    if j >= len(tokens):
        return None
    op = tokens[j]
    if (op.kind is not Kind.OPERATOR or op.value != "*" or op.form is not Form.SPOKEN
            or not horizontal_gap(source, left, op)):
        return None
    rhs = restatement_number(source, tokens, j + 1)
    if rhs is None:
        return None
    right, k = rhs
    if (not horizontal_gap(source, op, right) or k + 2 >= len(tokens)
            or tokens[k].source_text != "," or tokens[k + 1].source_text.lower() != "or"
            or not horizontal_gap(source, right, tokens[k])
            or not horizontal_gap(source, tokens[k], tokens[k + 1])):
        return None
    answer = restatement_number(source, tokens, k + 2)
    if answer is None:
        return None
    value, end = answer
    if not horizontal_gap(source, tokens[k + 1], value):
        return None
    separator = source[tokens[k].start:tokens[k + 1].end]
    if RESTATEMENT_SEPARATOR.fullmatch(separator) is None:
        return None
    a, b, c = map(restatement_value, (left, right, value))
    valid = None not in (a, b, c) and a * b == c
    marker = Token(Kind.RELATION if valid else Kind.NUMERIC_INVALID,
                   "=" if valid else separator, Form.SPOKEN,
                   tokens[k].start, tokens[k + 1].end, separator)
    return (left, op, right, marker, value), end


def normalize_numeric_restatements(source, tokens):
    result = []
    i = 0
    while i < len(tokens):
        match = numeric_restatement_at(source, tokens, i)
        if match is None:
            result.append(tokens[i])
            i += 1
        else:
            parts, i = match
            result.extend(parts)
    return result


def explicit_negation_marker(token):
    return (token.kind is Kind.OPERATOR and token.value == "-"
            and token.form is Form.SPOKEN
            and token.source_text.lower().split() == ["negative", "of"])


def bounded_explicit_negation(tokens):
    indices = tuple(i for i, token in enumerate(tokens) if explicit_negation_marker(token))
    return (not indices or (indices == (0,) and len(tokens) == 2
                            and tokens[1].kind is Kind.NUMBER))


def normalize_explicit_negation(source, tokens):
    result = []
    i = 0
    while i < len(tokens):
        row = tokens[i:i + 3]
        if (len(row) == 3 and row[0].kind is Kind.OPERATOR
                and row[0].source_text.lower() == "negative"
                and row[1].kind is Kind.WORD and row[1].source_text.lower() == "of"
                and row[2].kind in (Kind.NUMBER, Kind.NUMERIC_INVALID)
                and all(horizontal_gap(source, left, right)
                        for left, right in zip(row, row[1:]))):
            result.append(Token(Kind.OPERATOR, "-", Form.SPOKEN, row[0].start,
                                row[1].end, source[row[0].start:row[1].end]))
            i += 2
        else:
            result.append(tokens[i])
            i += 1
    return result


def tokenize_explicit(source):
    raw = tokenize(source, expanded=True)
    significant = tuple(t for t in raw if t.kind is not Kind.WHITESPACE)
    merged = []
    i = 0
    while i < len(significant):
        first = significant[i]
        leading_point = (numeric_word(first) == "point" and i + 1 < len(significant)
                         and significant[i + 1].kind is Kind.NUMBER
                         and horizontal_gap(source, first, significant[i + 1]))
        if first.kind is not Kind.NUMBER and not leading_point:
            merged.append(first)
            i += 1
            continue
        j = i + 1
        if first.kind is Kind.NUMBER and first.form is Form.SYMBOLIC:
            scientific = SCIENTIFIC.match(source, first.end)
            if scientific is not None:
                end = scientific.end()
                while j < len(significant) and significant[j].end <= end:
                    j += 1
                if significant[j - 1].end == end:
                    literal = source[first.start:end]
                    exponent = SCIENTIFIC_EXPONENT.fullmatch(scientific.group())
                    if (exponent is not None and len(first.value) <= 64
                            and (exponent.group(1) or "." in first.value)):
                        sign, digits = exponent.groups()
                        power = -int(digits) if sign in ("-", "−") else int(digits)
                        kind, value = Kind.SCIENTIFIC, first.value + "e" + str(power)
                    else:
                        kind, value = Kind.NUMERIC_INVALID, literal
                    merged.append(Token(kind, value, Form.SYMBOLIC, first.start, end, literal))
                    i = j
                    continue
                j = i + 1
        if first.kind is Kind.NUMBER and first.form is Form.SYMBOLIC:
            while (j + 1 < len(significant)
                   and significant[j].source_text in (",", ".")
                   and significant[j + 1].kind is Kind.NUMBER
                   and significant[j].start == significant[j - 1].end
                   and significant[j + 1].start == significant[j].end):
                j += 2
        if j > i + 1:
            end = significant[j - 1].end
            literal = source[first.start:end]
            kind, value = ((Kind.NUMBER, literal.replace(",", "")) if GROUPED.fullmatch(literal)
                           else (Kind.NUMERIC_INVALID, literal))
            scientific = SCIENTIFIC.match(source, end)
            if scientific is not None:
                end = scientific.end()
                while j < len(significant) and significant[j].end <= end:
                    j += 1
                literal = source[first.start:end]
                kind, value = Kind.NUMERIC_INVALID, literal
            merged.append(Token(kind, value, Form.SYMBOLIC, first.start, end, literal))
            i = j
            continue
        words = [numeric_word(first)]
        while j < len(significant):
            left, current = significant[j - 1], significant[j]
            word = numeric_word(current)
            if (word in HYPHENS and j + 1 < len(significant)
                    and left.end == current.start and current.end == significant[j + 1].start):
                following = numeric_word(significant[j + 1])
                if ((words[-1] in TENS and unit(following) not in (None, 0))
                        or following in FRACTIONS):
                    words.append(following)
                    j += 2
                    continue
            if not horizontal_gap(source, left, current):
                break
            if word == "and" and j + 1 < len(significant):
                next_token = significant[j + 1]
                following = numeric_word(next_token)
                if not horizontal_gap(source, current, next_token):
                    break
                if (following in FRACTIONS or (following == "a" and j + 2 < len(significant)
                        and horizontal_gap(source, next_token, significant[j + 2])
                        and numeric_word(significant[j + 2]) in FRACTIONS)):
                    words.append("and")
                    j += 1
                    if following == "a":
                        words.append("a")
                        j += 1
                    continue
                if (any(w == "hundred" or w in SCALES for w in words)
                        and next_token.kind is Kind.NUMBER):
                    words.append("and")
                    j += 1
                    continue
                if (next_token.kind is Kind.NUMBER and j + 2 < len(significant)
                        and horizontal_gap(source, next_token, significant[j + 2])
                        and (numeric_word(significant[j + 2]) in FRACTIONS
                             or (significant[j + 2].kind is Kind.OPERATOR
                                 and significant[j + 2].value == "/"))):
                    words.append("and")
                    j += 1
                    continue
                break
            if not numeric_part(current):
                break
            words.append(word)
            j += 1
        if j == i + 1 and first.kind is Kind.NUMBER:
            merged.append(first)
            i = j
            continue
        end = significant[j - 1].end
        literal = source[first.start:end]
        try:
            kind, value = normalized_value(words)
        except ValueError:
            kind, value = Kind.NUMERIC_INVALID, literal
        merged.append(Token(kind, value, Form.SPOKEN, first.start, end, literal))
        i = j
    result = []
    cursor = 0
    normalized = normalize_calculus_tokens(source, merged)
    normalized = expand_compact_products(source, normalized)
    normalized = normalize_function_tokens(source, normalized)
    normalized = normalize_log_tokens(source, normalized)
    normalized = normalize_named_functions(source, normalized)
    normalized = normalize_inverse_continuation(source, normalized)
    normalized = normalize_radical_chain_tokens(source, normalized)
    normalized = normalize_power_value_relations(source, normalized)
    normalized = normalize_numeric_restatements(source, normalized)
    for token in normalize_explicit_negation(source, normalized):
        if token.start > cursor:
            result.append(Token(Kind.WHITESPACE, source[cursor:token.start], Form.RAW,
                                cursor, token.start, source[cursor:token.start]))
        result.append(token)
        cursor = token.end
    if cursor < len(source):
        result.append(Token(Kind.WHITESPACE, source[cursor:], Form.RAW, cursor, len(source), source[cursor:]))
    return tuple(result)


MEAN_PREFIX = re.compile(r"\b(?:arithmetic[ \t]+mean[ \t]+of|average(?:[ \t]+of)?)[ \t]+", re.IGNORECASE | re.ASCII)
MEAN_RESULT = re.compile(r"(?:,[ \t]+and[ \t]+you[ \t]+get|,[ \t]+which[ \t]+is(?:[ \t]+also)?|[ \t]+equals)[ \t]+", re.IGNORECASE | re.ASCII)
MEAN_END = re.compile(r"[!?;…\r\n]|\.(?![0-9])")
MAX_MEAN_CHARS = 512
MAX_MEAN_OPERANDS = 8


def mean_tokens(source, start, end):
    tokens = tuple(t for t in tokenize_explicit(source[start:end]) if t.kind is not Kind.WHITESPACE)
    return tuple(Token(t.kind, t.value, t.form, t.start + start, t.end + start,
                       t.source_text) for t in tokens)


def mean_scalar(tokens, index):
    if index >= len(tokens):
        return None
    sign = None
    if tokens[index].kind is Kind.OPERATOR and tokens[index].value in ("+", "-"):
        sign = tokens[index]
        index += 1
    if index >= len(tokens):
        return None
    number = tokens[index]
    if number.kind is Kind.FRACTION:
        value = Fraction(number.value)
    else:
        value = restatement_value(number)
    if value is None:
        return None
    if sign is not None and sign.value == "-":
        value = -value
    return (sign, number, value), index + 1


def mean_parts(source):
    if len(source) > MAX_MEAN_CHARS:
        return None
    prefix = MEAN_PREFIX.match(source)
    if prefix is None:
        return None
    marker = MEAN_RESULT.search(source, prefix.end())
    if marker is None:
        return None
    tokens = mean_tokens(source, prefix.end(), marker.start())
    operands = []
    index = 0
    while True:
        part = mean_scalar(tokens, index)
        if part is None:
            return None
        scalar, index = part
        operands.append(scalar)
        if len(operands) >= MAX_MEAN_OPERANDS or index >= len(tokens):
            return None
        separator = tokens[index].source_text.lower()
        index += 1
        if separator == "," and index < len(tokens) and tokens[index].source_text.lower() == "and":
            separator = "and"
            index += 1
        if separator == "and":
            last = mean_scalar(tokens, index)
            if last is None or last[1] != len(tokens):
                return None
            operands.append(last[0])
            break
        if separator != ",":
            return None
    answer = mean_tokens(source, marker.end(), len(source))
    result = mean_scalar(answer, 0)
    if result is None or result[1] != len(answer):
        return tuple(operands), None
    return tuple(operands), result[0]


def mean_regions(source):
    for prefix in MEAN_PREFIX.finditer(source):
        limit = min(len(source), prefix.start() + MAX_MEAN_CHARS + 1)
        terminal = MEAN_END.search(source, prefix.end(), limit)
        if terminal is None and limit != len(source):
            continue
        end = terminal.start() if terminal is not None else limit
        end = prefix.start() + len(source[prefix.start():end].rstrip(" \t"))
        if end > prefix.end() and mean_parts(source[prefix.start():end]) is not None:
            yield prefix.start(), end
