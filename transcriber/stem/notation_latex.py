from .latex_validation import validate_latex
from .expression import (
    ArithmeticMean, BasedLog, Binary, BinaryOp, Call, Factorial, Fraction, Function, Group, Integral, NamedCall, Number, Power, Scientific,
    Postfix, PostfixOp, Relation, RelationOp, Subscript, Symbol, Tree, Unary, UnaryOp, validate,
)
from .tokenizer import GREEK
from .spoken_numbers import TRIG_FUNCTIONS, CALCULUS_QUANTITIES

LATEX_VERSION = "explicit-ast-latex-v13"

LOWER_GREEK = {name: "\\" + name for name in GREEK if name != "omicron"}
LOWER_GREEK["omicron"] = "o"
UPPER_GREEK = {
    "Alpha": r"\mathrm{A}", "Beta": r"\mathrm{B}", "Gamma": r"\Gamma",
    "Delta": r"\Delta", "Epsilon": r"\mathrm{E}", "Zeta": r"\mathrm{Z}",
    "Eta": r"\mathrm{H}", "Theta": r"\Theta", "Iota": r"\mathrm{I}",
    "Kappa": r"\mathrm{K}", "Lambda": r"\Lambda", "Mu": r"\mathrm{M}",
    "Nu": r"\mathrm{N}", "Xi": r"\Xi", "Omicron": r"\mathrm{O}",
    "Pi": r"\Pi", "Rho": r"\mathrm{P}", "Sigma": r"\Sigma",
    "Tau": r"\mathrm{T}", "Upsilon": r"\Upsilon", "Phi": r"\Phi",
    "Chi": r"\mathrm{X}", "Psi": r"\Psi", "Omega": r"\Omega",
}
SYMBOL_TEX = {**LOWER_GREEK, **UPPER_GREEK, "hbar": r"\hbar", "infinity": r"\infty", "asterisk": r"\ast"}
UNARY_TEX = {
    UnaryOp.PLUS: "+", UnaryOp.MINUS: "-",
    UnaryOp.PLUS_MINUS: r"\pm", UnaryOp.MINUS_PLUS: r"\mp",
}
BINARY_TEX = {
    BinaryOp.ADD: "+", BinaryOp.SUBTRACT: "-", BinaryOp.MULTIPLY: r"\times",
    BinaryOp.DOT: r"\cdot", BinaryOp.PLUS_MINUS: r"\pm", BinaryOp.MINUS_PLUS: r"\mp",
}
RELATION_TEX = {
    RelationOp.EQUAL: "=", RelationOp.NOT_EQUAL: r"\neq",
    RelationOp.LESS: "<", RelationOp.LESS_EQUAL: r"\leq",
    RelationOp.GREATER: ">", RelationOp.GREATER_EQUAL: r"\geq",
    RelationOp.PROPORTIONAL: r"\propto",
    RelationOp.APPROXIMATE: r"\approx", RelationOp.IDENTICAL: r"\equiv",
}
FUNCTION_TEX = {
    Function.SIN: r"\sin", Function.COS: r"\cos", Function.TAN: r"\tan",
    Function.LOG: r"\log", Function.LN: r"\ln", Function.EXP: r"\exp",
}


def command_boundary(left, right):
    if left and right and right[0].isascii() and right[0].isalpha():
        tail = left.rsplit("\\", 1)
        if len(tail) == 2 and tail[1].isascii() and tail[1].isalpha():
            return left + " " + right
    return left + right


def delimited(text, opening="(", closing=")"):
    return r"\left" + opening + text + r"\right" + closing


def unwrap(node):
    return node.operand if type(node) is Group else node


def precedence(node):
    if type(node) is Relation:
        return 0
    if type(node) is Binary:
        return 1 if node.op in (
            BinaryOp.ADD, BinaryOp.SUBTRACT, BinaryOp.PLUS_MINUS, BinaryOp.MINUS_PLUS
        ) else 2
    if type(node) is Scientific:
        return 2
    if type(node) is Unary:
        return 3
    if type(node) is Power:
        return 4
    if type(node) in (Factorial, Postfix):
        return 5
    return 6


def to_latex(tree: Tree, source: str) -> str:
    validate(tree, source)

    def child(node, minimum, equal=False):
        text = emit(node)
        level = precedence(node)
        return delimited(text) if level < minimum or (equal and level == minimum) else text

    def emit(node):
        kind = type(node)
        if kind is Number:
            return node.value
        if kind is Scientific:
            return node.mantissa + r"\times10^{" + str(node.exponent) + "}"
        if kind is Fraction:
            return r"\frac{" + str(node.numerator) + "}{" + str(node.denominator) + "}"
        if kind is Symbol:
            return SYMBOL_TEX.get(node.name, node.name)
        if kind is Group:
            opening = source[node.span.start:node.operand.span.start].strip().lower()
            if node.span.start == node.operand.span.start:
                return emit(node.operand)
            if opening in ("[", "open bracket"):
                return delimited(emit(node.operand), "[", "]")
            return delimited(emit(node.operand))
        if kind is Unary:
            return command_boundary(UNARY_TEX[node.op], child(node.operand, 3, equal=True))
        if kind is Binary:
            if node.op is BinaryOp.DIVIDE:
                return r"\frac{" + emit(unwrap(node.left)) + "}{" + emit(unwrap(node.right)) + "}"
            level = precedence(node)
            left = child(node.left, level)
            right = child(node.right, level, equal=True)
            if node.op is BinaryOp.MULTIPLY:
                gap = source[node.left.span.end:node.right.span.start]
                if (not gap.strip() or (type(node.right) is Call
                        and node.right.function.value in TRIG_FUNCTIONS and gap.strip() == ",")) and not right[0].isdigit():
                    return command_boundary(left, right)
            return command_boundary(left + BINARY_TEX[node.op], right)
        if kind is Power:
            base = child(node.base, 4, equal=True)
            if (type(node.base) in (Factorial, Fraction)
                    or (type(node.base) is Call and node.base.function.value in CALCULUS_QUANTITIES)):
                base = delimited(emit(node.base))
            return base + "^{" + emit(unwrap(node.exponent)) + "}"
        if kind is Subscript:
            return emit(node.base) + "_{" + emit(node.index) + "}"
        if kind is Factorial:
            return child(node.operand, 5, equal=True) + "!"
        if kind is Postfix:
            if node.op in (PostfixOp.DOT, PostfixOp.DOUBLE_DOT):
                return (r"\dot{" if node.op is PostfixOp.DOT else r"\ddot{") + emit(node.operand) + "}"
            suffix = {
                PostfixOp.PRIME: r"\prime", PostfixOp.DOUBLE_PRIME: r"\prime\prime",
                PostfixOp.TRIPLE_PRIME: r"\prime\prime\prime", PostfixOp.DEGREES: r"\circ",
            }[node.op]
            return child(node.operand, 5, equal=True) + "^{" + suffix + "}"
        if kind is NamedCall:
            return node.name + delimited(emit(unwrap(node.argument)))
        if kind is BasedLog:
            return r"\log_{" + emit(node.base) + "}" + delimited(emit(unwrap(node.argument)))
        if kind is Integral:
            body = emit(node.integrand)
            result = command_boundary(r"\int", body)
            if node.differential is not None:
                result += r"\," + emit(node.differential)
            return result
        if kind is Call:
            argument = emit(unwrap(node.argument))
            if node.function is Function.DIFFERENTIAL:
                return "d" + delimited(argument)
            if node.function is Function.DIFFERENTIAL_QUANTITY:
                return "d" + argument
            if node.function is Function.DELTA_QUANTITY:
                return r"\delta " + argument
            if node.function is Function.UPPER_DELTA_QUANTITY:
                return r"\Delta " + argument
            if node.function is Function.SQRT:
                return r"\sqrt{" + argument + "}"
            if node.function is Function.CBRT:
                return r"\sqrt[3]{" + argument + "}"
            if node.function is Function.ABS:
                return delimited(argument, "|", "|")
            if node.function.value.startswith("root_"):
                return r"\sqrt[" + node.function.value[5:] + "]{" + argument + "}"
            if node.function.value in ("sin2", "sin3", "cos2", "cos3", "tan2", "tan3"):
                return FUNCTION_TEX[Function(node.function.value[:-1])] + "^{" + node.function.value[-1] + "}" + delimited(argument)
            return FUNCTION_TEX[node.function] + delimited(argument)
        if kind is ArithmeticMean:
            numerator = emit(node.operands[0])
            for operand in node.operands[1:]:
                term = emit(operand)
                numerator += term if term.startswith(("+", "-")) else "+" + term
            return r"\frac{" + numerator + "}{" + str(len(node.operands)) + "}=" + emit(node.result)
        if kind is Relation:
            text = emit(node.operands[0])
            for op, operand in zip(node.operators, node.operands[1:]):
                text = command_boundary(text + RELATION_TEX[op], emit(operand))
            return text
        raise ValueError("Unsupported mathematical expression")

    return validate_latex(emit(tree))
