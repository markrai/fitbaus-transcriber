from contextlib import contextmanager

from .expression import (
    BasedLog, Binary, BinaryOp, Call, Factorial, Fraction, Function, Group, Integral, NamedCall, Number, Power, Scientific,
    Postfix, PostfixOp, Relation, RelationOp, Span, Subscript, Symbol, Tree, Unary, UnaryOp, validate,
)
from .tokenizer import Form, Kind, POSTFIX_MODIFIERS, tokenize
from .spoken_numbers import TRIG_FUNCTIONS, CALCULUS_QUANTITIES, latin_variable, radical_chain_rule

PARSER_VERSION = "restricted-math-v1"
MAX_PARSE_CHARS = 4096
MAX_PARSE_TOKENS = 256
MAX_NESTING = 24
ORDINAL_POWERS = {"second": "2", "third": "3", "fourth": "4", "fifth": "5",
                  "sixth": "6", "seventh": "7", "eighth": "8", "ninth": "9", "tenth": "10"}
EXPLICIT_ORDINALS = {"zeroth": "0", "0th": "0", "first": "1", **ORDINAL_POWERS,
                     "1st": "1", "2nd": "2", "3rd": "3",
                     **{str(n) + "th": str(n) for n in range(4, 11)}}
SYMBOLIC_ORDINALS = {"nth": "n", "mth": "m", "kth": "k"}
ADDITIVE = frozenset({"+", "-", "+/-", "-/+"})
MULTIPLICATIVE = frozenset({"*", "/", "dot"})


class ParseError(ValueError):
    pass


def span(left, right):
    return Span(left.span.start, right.span.end)


def token_span(token):
    return Span(token.start, token.end)


def calculus_quantity(node):
    return type(node) is Call and node.function.value in CALCULUS_QUANTITIES


class _Parser:
    def __init__(self, tokens, explicit_notation=False):
        self.tokens = tokens
        self.explicit_notation = explicit_notation
        self.position = 0
        self.nesting = 0

    @contextmanager
    def nested(self):
        if self.nesting >= MAX_NESTING:
            raise ParseError("nesting_limit")
        self.nesting += 1
        try:
            yield
        finally:
            self.nesting -= 1

    def peek(self):
        return self.tokens[self.position] if self.position < len(self.tokens) else None

    def is_token(self, kind, value=None):
        token = self.peek()
        return token is not None and token.kind == kind and (value is None or token.value == value)

    def take(self):
        token = self.peek()
        if token is None:
            raise ParseError("unexpected_end")
        self.position += 1
        return token

    def require(self, kind, value=None):
        if not self.is_token(kind, value):
            raise ParseError("expected_" + kind.value)
        return self.take()

    def word(self, value):
        token = self.peek()
        return token is not None and token.kind == Kind.WORD and token.value.lower() == value

    def boundary(self):
        return (self.peek() is None or self.is_token(Kind.RELATION)
                or self.is_token(Kind.GROUP, ")") or self.is_token(Kind.GROUP, "]")
                or self.is_token(Kind.SCOPE, "end_exponent")
                or (self.explicit_notation and self.is_token(Kind.SCOPE, "end_quantity")))

    def bounded_function_relation(self):
        tokens = self.tokens
        v = Kind.SYMBOL
        f = Kind.FUNCTION
        w = Kind.WORD
        p = Kind.POWER
        o = Kind.OPERATOR
        r = Kind.RELATION

        def matches(pattern):
            if len(tokens) != len(pattern):
                return False
            captures = {}
            for token, (kind, value) in zip(tokens, pattern):
                if token.kind is not kind:
                    return False
                if kind is v:
                    if not latin_variable(token) or captures.setdefault(value, token.value) != token.value:
                        return False
                elif token.value.lower() != value:
                    return False
                if kind is p and (token.form is not Form.SPOKEN or token.source_text.lower() not in
                                  ("to the power of", "raised to the power of")):
                    return False
                if kind is f and value == "exp" and token.source_text.lower().split()[-1] != "of":
                    return False
            return True

        def symbol(i):
            return Symbol(token_span(tokens[i]), tokens[i].value)

        def call(i, function, argument):
            return Call(Span(tokens[i].start, argument.span.end), function, argument)

        def binary(op, left, right):
            return Binary(span(left, right), op, left, right)

        def equality(left, right):
            self.position = len(tokens)
            return Relation(span(left, right), (left, right), (RelationOp.EQUAL,))

        if radical_chain_rule(tokens) and tokens[11].kind is Kind.SCOPE:
            radical = Function(tokens[2].value)
            left = call(0, Function.DIFFERENTIAL, call(1, Function.COS, call(2, radical, symbol(4))))
            sine = call(7, Function.SIN, call(8, radical, symbol(10)))
            signed = Unary(Span(tokens[6].start, sine.span.end), UnaryOp.MINUS, sine)
            factor = call(12, Function.DIFFERENTIAL, call(13, radical, symbol(15)))
            return equality(left, binary(BinaryOp.MULTIPLY, signed, factor))

        if matches(((f, "log"), (w, "of"), (v, "x"), (p, "^"), (v, "m"),
                    (r, "="), (v, "m"), (o, "*"), (f, "log"), (w, "of"), (v, "x"))):
            base, exponent = symbol(2), symbol(4)
            left = call(0, Function.LOG, Power(span(base, exponent), base, exponent))
            right = binary(BinaryOp.MULTIPLY, symbol(6), call(8, Function.LOG, symbol(10)))
            return equality(left, right)

        prefix = ((v, "x"), (p, "^"), (v, "m"), (r, "="), (f, "exp"),
                  (v, "m"), (o, "*"), (f, "log"))
        if matches(prefix + ((w, "of"), (v, "x"))) or matches(prefix + ((v, "x"),)):
            base, exponent = symbol(0), symbol(2)
            left = Power(span(base, exponent), base, exponent)
            argument = binary(BinaryOp.MULTIPLY, symbol(5), call(7, Function.LOG, symbol(len(tokens) - 1)))
            return equality(left, call(4, Function.EXP, argument))

        if matches(((f, "exp"), (v, "x"), (o, "+"), (v, "y"), (r, "="),
                    (f, "exp"), (v, "x"), (o, "*"), (f, "exp"), (v, "y"))):
            left = call(0, Function.EXP, binary(BinaryOp.ADD, symbol(1), symbol(3)))
            right = binary(BinaryOp.MULTIPLY, call(5, Function.EXP, symbol(6)),
                           call(8, Function.EXP, symbol(9)))
            return equality(left, right)
        return None

    def tree(self):
        if self.explicit_notation:
            scoped = self.bounded_function_relation()
            if scoped is not None:
                return scoped
        operands = [self.relation_operand()]
        operators = []
        while self.is_token(Kind.RELATION):
            operators.append(RelationOp(self.take().value))
            operands.append(self.relation_operand())
        if self.peek() is not None:
            raise ParseError("unconsumed_tokens")
        if not operators:
            return operands[0]
        return Relation(span(operands[0], operands[-1]), tuple(operands), tuple(operators))

    def relation_operand(self):
        if self.explicit_notation and self.is_token(Kind.FUNCTION, "integral"):
            return self.integral()
        return self.sum()

    def integral(self):
        marker = self.take()
        start = self.position
        while self.peek() is not None and not self.is_token(Kind.RELATION):
            self.take()
        tokens = self.tokens[start:self.position]
        if not tokens or any(t.kind is Kind.FUNCTION and t.value == "integral" for t in tokens):
            raise ParseError("incomplete_integral")
        if (len(tokens) == 4 and tokens[0].kind is Kind.FUNCTION and tokens[0].value == "d_quantity"
                and latin_variable(tokens[1]) and tokens[2].kind is Kind.OPERATOR and tokens[2].value == "/"
                and latin_variable(tokens[3])):
            body = _Parser(tokens, explicit_notation=True).tree()
            return Integral(Span(marker.start, body.span.end), body, None)
        if (len(tokens) < 3 or tokens[-2].kind is not Kind.FUNCTION
                or tokens[-2].value != "d_quantity" or not latin_variable(tokens[-1])):
            raise ParseError("integral_requires_trailing_differential")
        differential = _Parser(tokens[-2:], explicit_notation=True).tree()
        body_tokens = tokens[:-2]
        if body_tokens and body_tokens[-1].kind is Kind.PUNCTUATION and body_tokens[-1].value == ",":
            body_tokens = body_tokens[:-1]
        if not body_tokens or any(t.kind is Kind.FUNCTION and t.value in CALCULUS_QUANTITIES
                                  for t in body_tokens):
            raise ParseError("ambiguous_integral_differential")
        if (len(body_tokens) >= 4 and body_tokens[0].kind is Kind.FUNCTION
                and body_tokens[0].value == "sqrt" and body_tokens[1].kind is Kind.WORD
                and body_tokens[1].value.lower() == "of" and body_tokens[2].kind is Kind.SCOPE
                and body_tokens[2].value == "quantity"
                and not any(t.kind is Kind.SCOPE and t.value == "end_quantity" for t in body_tokens)):
            argument = _Parser(body_tokens[3:], explicit_notation=True).tree()
            body = Call(Span(body_tokens[0].start, argument.span.end), Function.SQRT, argument)
        else:
            body = _Parser(body_tokens, explicit_notation=True).tree()
        return Integral(Span(marker.start, differential.span.end), body, differential)

    def sum(self):
        left, division = self.product()
        while self.is_token(Kind.OPERATOR) and self.peek().value in ADDITIVE:
            op = self.take()
            right, right_division = self.product()
            if division or right_division:
                raise ParseError("ambiguous_spoken_fraction")
            left = Binary(span(left, right), BinaryOp(op.value), left, right)
        return left

    def trig_quotient_separator(self):
        token = self.peek()
        if (not self.explicit_notation or token is None or token.kind is not Kind.OPERATOR
                or token.value != "/" or token.source_text.lower().split() != ["divided", "by"]
                or self.position + 1 >= len(self.tokens)):
            return False
        following = self.tokens[self.position + 1]
        return following.kind is Kind.FUNCTION and following.value in TRIG_FUNCTIONS

    def product(self):
        left = self.unary()
        count = 0
        spoken_division = False
        while True:
            token = self.peek()
            implicit = (type(left) is Number and token is not None
                        and token.start == left.span.end
                        and token.form is Form.SYMBOLIC
                        and (token.kind == Kind.SYMBOL
                             or (token.kind == Kind.GROUP and token.value == "(")))
            if self.explicit_notation and token is not None and token.kind is Kind.SYMBOL:
                juxtaposed = (type(left) in (Number, Fraction, Symbol, Power, Subscript)
                              or calculus_quantity(left)
                              or (type(left) is Binary and left.op is BinaryOp.MULTIPLY))
                implicit = implicit or juxtaposed
            if self.explicit_notation and token is not None:
                coefficient = (type(left) in (Number, Fraction, Symbol, Power, Subscript)
                               or calculus_quantity(left)
                               or (type(left) is Binary and left.op is BinaryOp.MULTIPLY))
                if coefficient and token.kind is Kind.FUNCTION and token.value in (TRIG_FUNCTIONS | CALCULUS_QUANTITIES):
                    implicit = True
                elif coefficient and self.is_token(Kind.SCOPE, "trig_product_separator"):
                    self.take()
                    token = self.peek()
                    if token is None or token.kind is not Kind.FUNCTION or token.value not in TRIG_FUNCTIONS:
                        raise ParseError("expected_trigonometric_factor")
                    implicit = True
            if implicit:
                op = BinaryOp.MULTIPLY
                current_division = False
            elif self.is_token(Kind.OPERATOR) and token.value in MULTIPLICATIVE:
                op = BinaryOp(self.take().value)
                current_division = op is BinaryOp.DIVIDE and token.form is Form.SPOKEN
            else:
                break
            if spoken_division or (current_division and count):
                raise ParseError("ambiguous_spoken_fraction")
            trig_quotient = (current_division and not count and type(left) is Call
                             and left.function.value in TRIG_FUNCTIONS
                             and type(left.argument) is Symbol
                             and token.source_text.lower().split() == ["divided", "by"])
            right = self.unary()
            trig_quotient = (trig_quotient and type(right) is Call
                             and right.function.value in TRIG_FUNCTIONS
                             and type(right.argument) is Symbol and self.boundary())
            if (current_division and type(right) not in (Number, Symbol, Group, Subscript)
                    and not (self.explicit_notation and calculus_quantity(right))
                    and not trig_quotient):
                raise ParseError("ambiguous_spoken_denominator")
            left = Binary(span(left, right), op, left, right)
            count += 1
            spoken_division = current_division
        return left, spoken_division

    def unary(self):
        if self.is_token(Kind.OPERATOR) and self.peek().value in ADDITIVE:
            token = self.take()
            with self.nested():
                operand = self.unary()
            if token.form is Form.SPOKEN and type(operand) in (Power, Factorial):
                raise ParseError("ambiguous_spoken_sign")
            return Unary(Span(token.start, operand.span.end), UnaryOp(token.value), operand)
        return self.power()

    def power(self):
        base_position = self.position
        base = self.atom()
        if type(base) is Scientific and (self.is_token(Kind.POWER) or self.is_token(Kind.POWER_HINT)
                or self.is_token(Kind.EXPONENT) or self.word("factorial") or self.is_token(Kind.PUNCTUATION, "!")):
            raise ParseError("scientific_literal_requires_grouping")
        if self.is_token(Kind.SUBSCRIPT) or self.is_token(Kind.SCOPE, "subscript"):
            if type(base) is not Symbol:
                raise ParseError("unsupported_subscript_base")
            marker = self.take()
            if marker.kind == Kind.SUBSCRIPT:
                index = Number(token_span(marker), marker.value)
            else:
                index = self.scalar()
            base = Subscript(span(base, index), base, index)
        if (self.explicit_notation and self.is_token(Kind.MODIFIER)
                and self.peek().value in POSTFIX_MODIFIERS):
            marker = self.take()
            op = PostfixOp(marker.value)
            if (op is PostfixOp.DEGREES and type(base) is not Number
                    or op is not PostfixOp.DEGREES and type(base) not in (Symbol, Subscript)):
                raise ParseError("unsupported_postfix_operand")
            return Postfix(Span(base.span.start, marker.end), op, base)
        if self.word("factorial") or self.is_token(Kind.PUNCTUATION, "!"):
            marker = self.take()
            if marker.value == "!" and marker.start != base.span.end:
                raise ParseError("ambiguous_factorial_punctuation")
            base = Factorial(Span(base.span.start, marker.end), base)
        if self.is_token(Kind.EXPONENT):
            exponent = self.take()
            return Power(Span(base.span.start, exponent.end), base,
                         Number(token_span(exponent), exponent.value))
        if self.is_token(Kind.POWER) or self.is_token(Kind.POWER_HINT):
            marker = self.take()
            coefficient = (base_position >= 2
                           and self.tokens[base_position - 2].kind is Kind.NUMBER
                           and self.tokens[base_position - 1].kind is Kind.OPERATOR
                           and self.tokens[base_position - 1].value == "*")
            ten_product = (self.explicit_notation and type(base) is Number and base.value == "10"
                           and coefficient and marker.kind is Kind.POWER_HINT)
            with self.nested():
                exponent = self.exponent(marker, ten_product=ten_product)
            return Power(span(base, exponent), base, exponent)
        return base

    def exponent(self, marker, *, ten_product=False):
        if marker.form is Form.SYMBOLIC:
            return self.unary()
        if self.is_token(Kind.GROUP, "(") or self.is_token(Kind.GROUP, "["):
            return self.group()
        if self.is_token(Kind.SCOPE, "quantity"):
            opening = self.take()
            operand = self.sum()
            ending = self.require(Kind.SCOPE, "end_exponent")
            return Group(Span(opening.start, ending.end), operand)
        if self.explicit_notation:
            return self.spoken_exponent(ten_product=ten_product)
        token = self.peek()
        if (token is not None and token.kind == Kind.WORD
                and token.value.lower() in ORDINAL_POWERS):
            ordinal = self.take()
            if not self.word("power"):
                raise ParseError("ambiguous_ordinal_power")
            ending = self.take()
            return Number(Span(ordinal.start, ending.end), ORDINAL_POWERS[ordinal.value.lower()])
        if (self.explicit_notation and self.is_token(Kind.OPERATOR)
                and self.peek().value in ("+", "-")):
            sign = self.take()
            operand = self.scalar()
            exponent = Unary(Span(sign.start, operand.span.end), UnaryOp(sign.value), operand)
        else:
            exponent = self.scalar()
        if not self.boundary():
            raise ParseError("ambiguous_spoken_exponent")
        return exponent

    def spoken_exponent(self, *, ten_product=False):
        sign = None
        if self.is_token(Kind.OPERATOR) and self.peek().value in ("+", "-"):
            sign = self.take()
        token = self.peek()
        ordinal = token is not None and token.kind is Kind.WORD and token.value.lower() in EXPLICIT_ORDINALS
        symbolic_ordinal = token is not None and token.kind is Kind.WORD and token.value.lower() in SYMBOLIC_ORDINALS
        if ordinal or symbolic_ordinal:
            token = self.take()
            value = (EXPLICIT_ORDINALS if ordinal else SYMBOLIC_ORDINALS)[token.value.lower()]
            exponent = Number(token_span(token), value) if ordinal else Symbol(token_span(token), value)
        else:
            exponent = self.scalar()
        divided = False
        if self.is_token(Kind.OPERATOR, "/") and type(exponent) in (Number, Symbol):
            self.take()
            denominator = self.scalar()
            if type(denominator) not in (Number, Symbol):
                raise ParseError("ambiguous_fractional_exponent")
            exponent = Binary(span(exponent, denominator), BinaryOp.DIVIDE, exponent, denominator)
            divided = True
        if self.word("power"):
            ending = self.take()
            exponent = Group(Span(exponent.span.start, ending.end), exponent)
        elif divided or (symbolic_ordinal or ordinal and sign is None and not ten_product) or not self.boundary():
            raise ParseError("ambiguous_spoken_exponent")
        if sign is not None:
            exponent = Unary(Span(sign.start, exponent.span.end), UnaryOp(sign.value), exponent)
        return exponent

    def quantity_term(self):
        base = self.scalar()
        if (type(base) is Symbol and self.is_token(Kind.EXPONENT)
                and self.peek().value in ("2", "3")):
            exponent = self.take()
            return Power(Span(base.span.start, exponent.end), base, Number(token_span(exponent), exponent.value))
        return base

    def quantity_product_boundary(self):
        return (self.is_token(Kind.OPERATOR, "*") and self.peek().form is Form.SPOKEN
                and self.position + 1 < len(self.tokens)
                and self.tokens[self.position + 1].kind is Kind.SCOPE
                and self.tokens[self.position + 1].value == "quantity")

    def quantity(self):
        opening = self.require(Kind.SCOPE, "quantity")
        start = self.position
        with self.nested():
            left = self.quantity_term()
            if (type(left) is Number and self.is_token(Kind.OPERATOR, "*")
                    and self.peek().form is Form.SPOKEN
                    and self.position + 1 < len(self.tokens)
                    and self.tokens[self.position + 1].kind is Kind.FUNCTION
                    and self.tokens[self.position + 1].value in ("sqrt", "cbrt")):
                self.take()
                right = self.atom()
                if (type(right) is Call and type(right.argument) in (Number, Symbol)
                        and self.boundary()):
                    operand = Binary(span(left, right), BinaryOp.MULTIPLY, left, right)
                    end = self.take().end if self.is_token(Kind.SCOPE, "end_quantity") else operand.span.end
                    return Group(Span(opening.start, end), operand)
                self.position = start
                left = self.quantity_term()
            if self.is_token(Kind.OPERATOR) and self.peek().value in ("+", "-") and self.peek().form is Form.SPOKEN:
                op = self.take()
                right = self.quantity_term() if type(left) is Power else self.scalar()
                operand = Binary(span(left, right), BinaryOp(op.value), left, right)
                paired_powers = type(left) is Power and type(right) is Power
                plain = type(left) in (Number, Fraction, Symbol) and type(right) in (Number, Fraction, Symbol)
                if (paired_powers or plain) and (self.boundary() or self.quantity_product_boundary()
                                               or (plain and self.is_token(Kind.EXPONENT))):
                    if not self.is_token(Kind.SCOPE, "end_quantity"):
                        return Group(Span(opening.start, operand.span.end), operand)
            self.position = start
            operand = self.sum()
            ending = self.require(Kind.SCOPE, "end_quantity")
        return Group(Span(opening.start, ending.end), operand)

    def scalar(self):
        token = self.take()
        if token.kind == Kind.NUMBER:
            return Number(token_span(token), token.value)
        if self.explicit_notation and token.kind is Kind.SCIENTIFIC:
            mantissa, exponent = token.value.split("e")
            return Scientific(token_span(token), mantissa, int(exponent))
        if self.explicit_notation and token.kind is Kind.FRACTION:
            numerator, denominator = token.value.split("/")
            return Fraction(token_span(token), int(numerator), int(denominator))
        if token.kind == Kind.SYMBOL:
            return Symbol(token_span(token), token.value)
        if token.kind == Kind.MODIFIER and token.value in ("uppercase", "lowercase"):
            name = self.require(Kind.SYMBOL)
            if name.value in ("hbar", "infinity", "asterisk"):
                raise ParseError("unsupported_case_modifier")
            value = name.value.capitalize() if token.value == "uppercase" else name.value.lower()
            return Symbol(Span(token.start, name.end), value)
        raise ParseError("expected_scalar")

    def group(self):
        opening = self.require(Kind.GROUP)
        if opening.value not in ("(", "["):
            raise ParseError("unexpected_closing_group")
        with self.nested():
            operand = self.sum()
        closing = self.require(Kind.GROUP, ")" if opening.value == "(" else "]")
        return Group(Span(opening.start, closing.end), operand)

    def differential(self, token):
        with self.nested():
            if self.is_token(Kind.GROUP, "(") or self.is_token(Kind.GROUP, "["):
                argument = self.group()
            elif self.is_token(Kind.SCOPE, "quantity"):
                argument = self.quantity()
            else:
                argument, division = self.product()
                if division or not self.boundary():
                    raise ParseError("ambiguous_differential_argument")
                if (type(argument) in (Symbol, Number, Fraction)
                        and token.source_text.split()[0] == "d"
                        and not self.is_token(Kind.RELATION)):
                    raise ParseError("ambiguous_differential_symbol")
        return Call(Span(token.start, argument.span.end), Function.DIFFERENTIAL, argument)

    def explicit_log_start(self, index):
        if index >= len(self.tokens):
            return False
        token = self.tokens[index]
        if token.kind is not Kind.FUNCTION or token.value not in ("log", "ln", "exp", "log_base"):
            return False
        if token.value == "log_base" or token.source_text.lower().split()[-1] == "of":
            return True
        return (index + 1 < len(self.tokens)
                and (self.tokens[index + 1].kind is Kind.WORD and self.tokens[index + 1].value.lower() == "of"
                     or self.tokens[index + 1].kind is Kind.GROUP and self.tokens[index + 1].value in ("(", "[")))

    def log_boundary(self):
        return (self.boundary() or (self.is_token(Kind.OPERATOR)
                and self.peek().value in ("+", "-") and self.explicit_log_start(self.position + 1)))

    def log_argument(self, token, *, based=False):
        with self.nested():
            if self.is_token(Kind.GROUP, "(") or self.is_token(Kind.GROUP, "["):
                return self.group()
            if self.is_token(Kind.FUNCTION) and self.explicit_log_start(self.position):
                argument = self.atom()
            elif self.is_token(Kind.OPERATOR) and self.peek().value in ("+", "-"):
                sign = self.take()
                operand = self.scalar()
                argument = Unary(Span(sign.start, operand.span.end), UnaryOp(sign.value), operand)
            else:
                argument = self.scalar()
                if (token.value in ("log", "ln") and type(argument) is Symbol
                        and self.is_token(Kind.SYMBOL) and len(argument.name) == 1
                        and latin_variable(self.peek()) and self.peek().start == argument.span.end):
                    right = self.scalar()
                    argument = Binary(span(argument, right), BinaryOp.MULTIPLY, argument, right)
                elif based and type(argument) is Number and self.is_token(Kind.OPERATOR, "/"):
                    self.take()
                    denominator = self.scalar()
                    if type(denominator) is not Number or not self.boundary():
                        raise ParseError("ambiguous_log_fraction")
                    argument = Binary(span(argument, denominator), BinaryOp.DIVIDE, argument, denominator)
            if not self.log_boundary():
                raise ParseError("ambiguous_log_argument")
            return argument

    def based_log(self, token):
        base = self.scalar()
        if (type(base) is not Number or not base.value.isascii() or not base.value.isdigit()
                or len(base.value) > 4 or int(base.value) < 2):
            raise ParseError("unsupported_log_base")
        self.require(Kind.SCOPE, "log_argument")
        argument = self.log_argument(token, based=True)
        return BasedLog(Span(token.start, argument.span.end), base, argument)

    def atom(self):
        if self.explicit_notation and self.is_token(Kind.SCOPE, "quantity"):
            return self.quantity()
        if self.is_token(Kind.GROUP, "(") or self.is_token(Kind.GROUP, "["):
            return self.group()
        if self.is_token(Kind.FUNCTION):
            token = self.take()
            if self.explicit_notation and token.value.startswith("named:"):
                name = token.value[6:]
                argument = self.scalar()
                if (type(argument) is Symbol and self.is_token(Kind.SYMBOL)
                        and latin_variable(self.peek()) and self.peek().start == argument.span.end):
                    right = self.scalar()
                    argument = Binary(span(argument, right), BinaryOp.MULTIPLY, argument, right)
                if not (self.boundary() or (self.is_token(Kind.OPERATOR)
                        and self.peek().value in ("+", "*") and self.position + 1 < len(self.tokens)
                        and self.tokens[self.position + 1].kind is Kind.FUNCTION
                        and self.tokens[self.position + 1].value == token.value)):
                    raise ParseError("ambiguous_named_function_argument")
                return NamedCall(Span(token.start, argument.span.end), name, argument)
            if token.value == "integral":
                raise ParseError("integral_requires_complete_operand")
            if self.explicit_notation and token.value in CALCULUS_QUANTITIES:
                variable = self.require(Kind.SYMBOL)
                if not latin_variable(variable):
                    raise ParseError("expected_calculus_variable")
                argument = Symbol(token_span(variable), variable.value)
                return Call(Span(token.start, variable.end), Function(token.value), argument)
            if self.explicit_notation and token.value == "differential":
                return self.differential(token)
            if self.explicit_notation and token.value == "log_base":
                return self.based_log(token)
            if (self.explicit_notation and token.value in ("log", "ln", "exp")
                    and self.explicit_log_start(self.position - 1)):
                if self.word("of"):
                    self.take()
                argument = self.log_argument(token)
                return Call(Span(token.start, argument.span.end), Function(token.value), argument)
            if self.explicit_notation and token.value in TRIG_FUNCTIONS:
                if self.is_token(Kind.SCOPE, "trig_argument_separator"):
                    self.take()
                    if not self.is_token(Kind.MODIFIER):
                        raise ParseError("expected_explicit_angle_symbol")
            explicit_of = self.word("of")
            if explicit_of:
                self.take()
            if self.is_token(Kind.GROUP, "(") or self.is_token(Kind.GROUP, "["):
                argument = self.group()
            elif (self.explicit_notation and token.value in TRIG_FUNCTIONS
                  and self.is_token(Kind.FUNCTION)
                  and (self.peek().value in ("sqrt", "cbrt") or self.peek().value.startswith("root_"))
                  and self.position + 1 < len(self.tokens)
                  and self.tokens[self.position + 1].kind is Kind.WORD
                  and self.tokens[self.position + 1].value.lower() == "of"):
                with self.nested():
                    argument = self.atom()
                if not self.boundary():
                    raise ParseError("ambiguous_nested_function_argument")
            else:
                if self.is_token(Kind.OPERATOR) and self.peek().value in ("+", "-"):
                    sign = self.take()
                    operand = self.scalar()
                    argument = Unary(Span(sign.start, operand.span.end), UnaryOp(sign.value), operand)
                else:
                    argument = self.scalar()
                if (self.explicit_notation and explicit_of
                        and token.value.startswith("root_") and type(argument) in (Number, Symbol)
                        and self.is_token(Kind.EXPONENT)):
                    exponent = self.take()
                    argument = Power(Span(argument.span.start, exponent.end), argument,
                                     Number(token_span(exponent), exponent.value))
                if (self.explicit_notation and token.value in TRIG_FUNCTIONS
                        and self.is_token(Kind.MODIFIER, "degrees")):
                    marker = self.take()
                    if type(argument) is Number:
                        argument = Postfix(Span(argument.span.start, marker.end), PostfixOp.DEGREES, argument)
                    elif type(argument) is Unary and type(argument.operand) is Number:
                        degrees = Postfix(Span(argument.operand.span.start, marker.end),
                                          PostfixOp.DEGREES, argument.operand)
                        argument = Unary(Span(argument.span.start, marker.end), argument.op, degrees)
                    else:
                        raise ParseError("ambiguous_angular_argument")
                if not (self.boundary() or (token.value in TRIG_FUNCTIONS
                        and type(argument) is Symbol and self.trig_quotient_separator())):
                    raise ParseError("ambiguous_function_argument")
            return Call(Span(token.start, argument.span.end), Function(token.value), argument)
        return self.scalar()


def parse_expression(source: str) -> Tree:
    if not isinstance(source, str) or len(source) > MAX_PARSE_CHARS:
        raise ParseError("source_limit")
    try:
        tokens = tokenize(source)
    except ValueError as error:
        raise ParseError("invalid_source") from error
    return parse_tokens(source, tokens)


def parse_tokens(source: str, tokens, *, explicit_notation=False) -> Tree:
    if not isinstance(source, str) or len(source) > MAX_PARSE_CHARS:
        raise ParseError("source_limit")
    if any(token.kind == Kind.WHITESPACE and any(char not in " \t" for char in token.source_text)
           for token in tokens):
        raise ParseError("unsupported_whitespace")
    significant = tuple(token for token in tokens if token.kind != Kind.WHITESPACE)
    if not significant or len(significant) > MAX_PARSE_TOKENS:
        raise ParseError("token_count")
    try:
        tree = _Parser(significant, explicit_notation=explicit_notation).tree()
        if tree.span != Span(significant[0].start, significant[-1].end):
            raise ParseError("incomplete_source_span")
        validate(tree, source)
    except ParseError:
        raise
    except ValueError as error:
        raise ParseError("invalid_structure") from error
    return tree
