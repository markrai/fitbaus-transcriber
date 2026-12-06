from dataclasses import dataclass
from enum import Enum
import re

from .tokenizer import GREEK, MAX_SOURCE_CHARS
from .spoken_numbers import mean_parts

AST_VERSION = "math-ast-v2"
MAX_NODES = 256
MAX_DEPTH = 32
MAX_NUMBER_CHARS = 64
SYMBOLS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
) | frozenset(GREEK) | frozenset(name.capitalize() for name in GREEK) | {"hbar", "infinity", "asterisk"}
NUMBER_PATTERN = re.compile(r"[0-9]+(?:\.[0-9]+)?")


class UnaryOp(str, Enum):
    PLUS = "+"
    MINUS = "-"
    PLUS_MINUS = "+/-"
    MINUS_PLUS = "-/+"


class BinaryOp(str, Enum):
    ADD = "+"
    SUBTRACT = "-"
    MULTIPLY = "*"
    DIVIDE = "/"
    DOT = "dot"
    PLUS_MINUS = "+/-"
    MINUS_PLUS = "-/+"


class Function(str, Enum):
    SIN = "sin"
    COS = "cos"
    TAN = "tan"
    LOG = "log"
    LN = "ln"
    EXP = "exp"
    SQRT = "sqrt"
    CBRT = "cbrt"
    ABS = "abs"
    DIFFERENTIAL = "differential"
    DIFFERENTIAL_QUANTITY = "d_quantity"
    DELTA_QUANTITY = "delta_quantity"
    UPPER_DELTA_QUANTITY = "Delta_quantity"
    ROOT_N = "root_n"
    ROOT_4 = "root_4"
    ROOT_5 = "root_5"
    ROOT_6 = "root_6"
    ROOT_7 = "root_7"
    ROOT_8 = "root_8"
    ROOT_9 = "root_9"
    ROOT_10 = "root_10"
    SIN2 = "sin2"
    SIN3 = "sin3"
    COS2 = "cos2"
    COS3 = "cos3"
    TAN2 = "tan2"
    TAN3 = "tan3"


class RelationOp(str, Enum):
    EQUAL = "="
    NOT_EQUAL = "!="
    LESS = "<"
    LESS_EQUAL = "<="
    GREATER = ">"
    GREATER_EQUAL = ">="
    PROPORTIONAL = "proportional"
    APPROXIMATE = "approx"
    IDENTICAL = "equiv"


class PostfixOp(str, Enum):
    PRIME = "prime"
    DOUBLE_PRIME = "double_prime"
    TRIPLE_PRIME = "triple_prime"
    DEGREES = "degrees"
    DOT = "dot"
    DOUBLE_DOT = "double_dot"


@dataclass(frozen=True, slots=True)
class Span:
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Expr:
    span: Span


@dataclass(frozen=True, slots=True)
class Number(Expr):
    value: str


@dataclass(frozen=True, slots=True)
class Scientific(Expr):
    mantissa: str
    exponent: int


@dataclass(frozen=True, slots=True)
class Fraction(Expr):
    numerator: int
    denominator: int


@dataclass(frozen=True, slots=True)
class Symbol(Expr):
    name: str


@dataclass(frozen=True, slots=True)
class Unary(Expr):
    op: UnaryOp
    operand: Expr


@dataclass(frozen=True, slots=True)
class Binary(Expr):
    op: BinaryOp
    left: Expr
    right: Expr


@dataclass(frozen=True, slots=True)
class Power(Expr):
    base: Expr
    exponent: Expr


@dataclass(frozen=True, slots=True)
class Subscript(Expr):
    base: Expr
    index: Expr


@dataclass(frozen=True, slots=True)
class Call(Expr):
    function: Function
    argument: Expr


@dataclass(frozen=True, slots=True)
class NamedCall(Expr):
    name: str
    argument: Expr


@dataclass(frozen=True, slots=True)
class BasedLog(Expr):
    base: Number
    argument: Expr


@dataclass(frozen=True, slots=True)
class Integral(Expr):
    integrand: Expr
    differential: Call | None


@dataclass(frozen=True, slots=True)
class Group(Expr):
    operand: Expr


@dataclass(frozen=True, slots=True)
class Factorial(Expr):
    operand: Expr


@dataclass(frozen=True, slots=True)
class Postfix(Expr):
    op: PostfixOp
    operand: Expr


@dataclass(frozen=True, slots=True)
class ArithmeticMean(Expr):
    operands: tuple[Expr, ...]
    result: Expr


@dataclass(frozen=True, slots=True)
class Relation:
    span: Span
    operands: tuple[Expr, ...]
    operators: tuple[RelationOp, ...]


Expression = Number | Scientific | Fraction | Symbol | Unary | Binary | Power | Subscript | Call | NamedCall | BasedLog | Integral | Group | Factorial | Postfix
Tree = Expression | Relation | ArithmeticMean


@dataclass(frozen=True, slots=True)
class Validation:
    nodes: int
    depth: int


def parse_arithmetic_mean(source):
    parts = mean_parts(source)
    if parts is None:
        return None
    operands, result = parts
    if result is None or sum(row[2] for row in operands) != result[2] * len(operands):
        return None

    def scalar(row):
        sign, number, _ = row
        span = Span(number.start, number.end)
        if "/" in number.value:
            numerator, denominator = map(int, number.value.split("/"))
            node = Fraction(span, numerator, denominator)
        else:
            node = Number(span, number.value)
        if sign is not None:
            return Unary(Span(sign.start, number.end), UnaryOp(sign.value), node)
        return node

    return ArithmeticMean(Span(0, len(source)), tuple(map(scalar, operands)), scalar(result))


def validate(tree: Tree, source: str) -> Validation:
    if not isinstance(source, str) or len(source) > MAX_SOURCE_CHARS:
        raise ValueError("Invalid expression source")
    if any(char == "\x00" or 0xD800 <= ord(char) <= 0xDFFF for char in source):
        raise ValueError("Invalid expression source character")

    count, deepest = 0, 0
    seen = set()

    def visit(node, depth, parent=None):
        nonlocal count, deepest
        count += 1
        if count > MAX_NODES or depth > MAX_DEPTH:
            raise ValueError("Expression complexity limit")
        deepest = max(deepest, depth)
        kind = type(node)
        if kind not in (Number, Scientific, Fraction, Symbol, Unary, Binary, Power, Subscript, Call, NamedCall, BasedLog, Integral, Group, Factorial, Postfix, Relation, ArithmeticMean):
            raise ValueError("Unsupported expression node")
        if id(node) in seen:
            raise ValueError("Expression must be a tree without shared nodes")
        seen.add(id(node))
        span = node.span
        if (type(span) is not Span or type(span.start) is not int or type(span.end) is not int
                or not 0 <= span.start < span.end <= len(source)
                or not source[span.start:span.end].strip()):
            raise ValueError("Invalid expression span")
        if parent is not None and not parent.span.start <= span.start < span.end <= parent.span.end:
            raise ValueError("Child span outside parent")

        children = ()
        if kind is Number:
            if (not isinstance(node.value, str) or len(node.value) > MAX_NUMBER_CHARS
                    or not NUMBER_PATTERN.fullmatch(node.value)):
                raise ValueError("Unsupported number")
        elif kind is Scientific:
            if (not isinstance(node.mantissa, str) or len(node.mantissa) > MAX_NUMBER_CHARS
                    or not NUMBER_PATTERN.fullmatch(node.mantissa)
                    or type(node.exponent) is not int or not -999 <= node.exponent <= 999):
                raise ValueError("Unsupported scientific literal")
        elif kind is Fraction:
            if (type(node.numerator) is not int or not 1 <= node.numerator <= 9999
                    or type(node.denominator) is not int
                    or node.denominator not in (*range(2, 11), 100, 1000)):
                raise ValueError("Unsupported spoken fraction")
        elif kind is Symbol:
            if not isinstance(node.name, str) or node.name not in SYMBOLS:
                raise ValueError("Unsupported symbol")
        elif kind is Unary:
            if type(node.op) is not UnaryOp:
                raise ValueError("Unsupported unary operator")
            children = (node.operand,)
        elif kind is Binary:
            if type(node.op) is not BinaryOp:
                raise ValueError("Unsupported binary operator")
            children = (node.left, node.right)
        elif kind is Power:
            children = (node.base, node.exponent)
        elif kind is Subscript:
            if type(node.base) is not Symbol or type(node.index) not in (Number, Symbol):
                raise ValueError("Unsupported subscript")
            if type(node.index) is Number and (
                    not isinstance(node.index.value, str) or not node.index.value.isascii()
                    or not node.index.value.isdigit()):
                raise ValueError("Subscript index must be an integer or symbol")
            children = (node.base, node.index)
        elif kind is Call:
            if type(node.function) is not Function:
                raise ValueError("Unsupported function")
            if node.function in (Function.DIFFERENTIAL_QUANTITY, Function.DELTA_QUANTITY,
                                 Function.UPPER_DELTA_QUANTITY):
                if (type(node.argument) is not Symbol or len(node.argument.name) != 1
                        or not node.argument.name.isascii() or not node.argument.name.isalpha()):
                    raise ValueError("Unsupported calculus quantity")
            children = (node.argument,)
        elif kind is NamedCall:
            if (type(node.name) is not str or len(node.name) != 1
                    or not node.name.isascii() or not node.name.isupper() or node.name in "AID"):
                raise ValueError("Unsupported named function")
            children = (node.argument,)
        elif kind is BasedLog:
            if (type(node.base) is not Number or not node.base.value.isascii()
                    or not node.base.value.isdigit() or len(node.base.value) > 4
                    or int(node.base.value) < 2):
                raise ValueError("Unsupported logarithm base")
            children = (node.base, node.argument)
        elif kind is Integral:
            if parent is not None and type(parent) is not Relation:
                raise ValueError("Integral must be a complete relation operand")
            if node.differential is None:
                if (type(node.integrand) is not Binary or node.integrand.op is not BinaryOp.DIVIDE
                        or type(node.integrand.left) is not Call
                        or node.integrand.left.function is not Function.DIFFERENTIAL_QUANTITY
                        or type(node.integrand.right) is not Symbol):
                    raise ValueError("Unsupported integral differential placement")
                children = (node.integrand,)
            else:
                if (type(node.differential) is not Call
                        or node.differential.function is not Function.DIFFERENTIAL_QUANTITY):
                    raise ValueError("Integral requires an explicit differential")
                children = (node.integrand, node.differential)
        elif kind is Postfix:
            if type(node.op) is not PostfixOp or (node.op is PostfixOp.DEGREES and type(node.operand) is not Number) or (node.op is not PostfixOp.DEGREES and type(node.operand) not in (Symbol, Subscript)):
                raise ValueError("Unsupported postfix operand")
            children = (node.operand,)
        elif kind in (Group, Factorial):
            children = (node.operand,)
        elif kind is ArithmeticMean:
            if parent is not None or node != parse_arithmetic_mean(source):
                raise ValueError("Invalid arithmetic mean recitation")
            children = (*node.operands, node.result)
        elif kind is Relation:
            if parent is not None:
                raise ValueError("Relation is allowed only at the root")
            if (type(node.operands) is not tuple or type(node.operators) is not tuple
                    or not 2 <= len(node.operands) <= MAX_NODES
                    or len(node.operators) != len(node.operands) - 1
                    or any(type(op) is not RelationOp for op in node.operators)):
                raise ValueError("Invalid relation chain")
            children = node.operands

        previous_end = span.start
        for child in children:
            visit(child, depth + 1, node)
            if child.span.start < previous_end:
                raise ValueError("Overlapping or unordered child spans")
            previous_end = child.span.end

        if kind in (Integral, BasedLog, ArithmeticMean):
            if not span.start < children[0].span.start or children[-1].span.end != span.end:
                raise ValueError("Invalid integral or logarithm span")
        elif kind is NamedCall:
            if (not span.start < children[0].span.start or children[0].span.end != span.end
                    or re.fullmatch(node.name + r"[ \t]+(?i:of)[ \t]*", source[span.start:children[0].span.start]) is None):
                raise ValueError("Invalid named function span")
        elif kind in (Unary, Call):
            if not span.start < children[0].span.start or children[0].span.end != span.end:
                raise ValueError("Invalid prefix span")
        elif kind is Group:
            operand_span = children[0].span
            prefix = source[span.start:operand_span.start].strip().lower()
            suffix = source[operand_span.end:span.end].strip().lower()
            ordinary = span.start < operand_span.start and operand_span.end < span.end
            spoken_quantity = (span.start < operand_span.start and operand_span.end == span.end
                               and re.fullmatch(r"(?:the\s+)?quantity(?:\s+of)?", prefix) is not None
                               and type(node.operand) is Binary
                               and node.operand.op in (BinaryOp.ADD, BinaryOp.SUBTRACT)
                               and (type(node.operand.left) in (Number, Fraction, Symbol)
                                     and type(node.operand.right) in (Number, Fraction, Symbol)
                                    or type(node.operand.left) is Power
                                     and type(node.operand.right) is Power
                                     and all(type(term.base) is Symbol and type(term.exponent) is Number
                                             and term.exponent.value in ("2", "3")
                                             for term in (node.operand.left, node.operand.right))))
            radical_product = (span.start < operand_span.start and operand_span.end == span.end
                               and re.fullmatch(r"(?:the\s+)?quantity(?:\s+of)?", prefix) is not None
                               and type(node.operand) is Binary
                               and node.operand.op is BinaryOp.MULTIPLY
                               and type(node.operand.left) is Number
                               and type(node.operand.right) is Call
                               and node.operand.right.function in (Function.SQRT, Function.CBRT)
                               and type(node.operand.right.argument) in (Number, Symbol)
                               and re.fullmatch(r"\s+times\s+", source[node.operand.left.span.end:
                                                                          node.operand.right.span.start],
                                                re.IGNORECASE) is not None)
            spoken_power = (span.start == operand_span.start and operand_span.end < span.end
                            and suffix == "power" and type(node.operand) in (Number, Fraction, Symbol, Binary))
            if not (ordinary or spoken_quantity or spoken_power or radical_product):
                raise ValueError("Invalid group span")
        elif kind in (Factorial, Postfix):
            if children[0].span.start != span.start or not children[0].span.end < span.end:
                raise ValueError("Invalid postfix span")
        elif children:
            if children[0].span.start != span.start or children[-1].span.end != span.end:
                raise ValueError("Invalid compound span")
            if kind is Relation or (kind is Binary and node.op is not BinaryOp.MULTIPLY):
                if any(left.span.end == right.span.start for left, right in zip(children, children[1:])):
                    raise ValueError("Missing operator span")

    visit(tree, 1)
    return Validation(count, deepest)


def structural_key(tree: Tree, source: str) -> tuple:
    validate(tree, source)

    def key(node):
        kind = type(node)
        if kind is Number:
            return ("number", node.value)
        if kind is Scientific:
            exponent = ("number", str(abs(node.exponent)))
            if node.exponent < 0:
                exponent = ("unary", "-", exponent)
            return ("binary", "*", ("number", node.mantissa), ("power", ("number", "10"), exponent))
        if kind is Fraction:
            return ("binary", "/", ("number", str(node.numerator)), ("number", str(node.denominator)))
        if kind is Symbol:
            return ("symbol", node.name)
        if kind is Unary:
            return ("unary", node.op.value, key(node.operand))
        if kind is Binary:
            return ("binary", node.op.value, key(node.left), key(node.right))
        if kind is Power:
            return ("power", key(node.base), key(node.exponent))
        if kind is Subscript:
            return ("subscript", key(node.base), key(node.index))
        if kind is Call:
            return ("call", node.function.value, key(node.argument))
        if kind is NamedCall:
            return ("named_call", node.name, key(node.argument))
        if kind is BasedLog:
            return ("based_log", key(node.base), key(node.argument))
        if kind is Integral:
            return ("integral", key(node.integrand), None if node.differential is None else key(node.differential))
        if kind is Group:
            return key(node.operand)
        if kind is Factorial:
            return ("factorial", key(node.operand))
        if kind is Postfix:
            return ("postfix", node.op.value, key(node.operand))
        if kind is ArithmeticMean:
            return ("arithmetic_mean", tuple(key(operand) for operand in node.operands), key(node.result))
        return ("relation", tuple(op.value for op in node.operators),
                tuple(key(operand) for operand in node.operands))

    return key(tree)
