import re

COMMANDS = frozenset({
    "frac", "sqrt", "pi", "alpha", "beta", "gamma", "delta", "lambda",
    "theta", "sigma", "mu", "rho", "omega", "Delta", "Sigma", "Omega",
    "hbar", "pm", "mp", "times", "cdot", "int", "sum", "lim", "infty",
    "to", "sin", "cos", "tan", "log", "ln", "partial", "leq", "geq",
    "neq", "approx", "propto", "left", "right", "prime",
    "Gamma", "Lambda", "Leftrightarrow", "Phi", "Pi", "Psi", "Rightarrow",
    "Theta", "Upsilon", "Xi", "arccos", "arcsin", "arctan", "ast",
    "cap", "cdots", "chi", "circ", "cong", "cosh", "cot",
    "csc", "cup", "det", "div", "emptyset", "epsilon", "equiv",
    "eta", "exists", "exp", "forall", "gcd", "gg", "in",
    "inf", "iota", "kappa", "land", "ldots", "leftarrow", "leftrightarrow",
    "ll", "lor", "mathbb", "mathbf", "mathcal", "mathfrak", "mathit",
    "mathrm", "mathsf", "mathtt", "max", "mid", "min", "nabla",
    "neg", "ni", "notin", "nu", "oint", "oplus", "otimes",
    "parallel", "perp", "phi", "prod", "psi", "sec", "sim",
    "simeq", "sinh", "subset", "subseteq", "sup", "supset", "supseteq",
    "tanh", "tau", "upsilon", "varepsilon", "varphi", "varrho", "varsigma",
    "vartheta", "xi", "zeta",
    "Longleftrightarrow", "Longrightarrow", "Pr", "Vert", "aleph", "arg", "bar",
    "because", "bigcap", "bigcup", "dagger", "ddot", "ddots", "deg",
    "dim", "dot", "downarrow", "ell", "geqslant", "hat", "hom",
    "iiint", "iint", "ker", "langle", "lbrace", "lbrack", "lceil",
    "leqslant", "lfloor", "lg", "limits", "mapsto", "mathbin", "mathclose",
    "mathinner", "mathop", "mathopen", "mathord", "mathpunct", "mathrel", "models",
    "nexists", "notin", "ominus", "operatorname", "overline", "prec", "preceq",
    "qquad", "quad", "rangle", "rbrace", "rbrack", "rceil", "rfloor",
    "setminus", "star", "subsetneq", "succ", "succeq", "text", "therefore",
    "top", "uparrow", "vdash", "vdots", "vec",
})


def validate_latex(text):
    if not isinstance(text, str) or not 1 <= len(text) <= 512:
        raise ValueError("Invalid LaTeX length")
    if not re.fullmatch(r"[A-Za-z0-9{}\[\]_^=+\-*/().,<>| !:;\\]+", text):
        raise ValueError("Unsupported LaTeX character")
    depth = 0
    for char in text:
        if char == "{":
            depth += 1
            if depth > 16:
                raise ValueError("LaTeX nesting limit")
        elif char == "}":
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced LaTeX braces")
    if depth:
        raise ValueError("Unbalanced LaTeX braces")
    for match in re.finditer(r"\\([A-Za-z]+|.)?", text):
        if match.group(1) not in COMMANDS and match.group(1) not in {",", ";", "!"}:
            raise ValueError("Unsupported LaTeX command")
    return text
