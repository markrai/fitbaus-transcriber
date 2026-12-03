from pathlib import Path
import shutil
import subprocess

from epub_assets import MATH, SVG

import stem
from transcriber.stem.svg_validation import MAX_XML, VectorRejected, parse, serialize, svg


RENDERER = Path(__file__).resolve().parent / "delivery_renderer"
MAX_PNG = 1024 * 1024
TIMEOUT = 20
MATH_LEAVES = frozenset(("mi", "mn", "mo", "mtext", "ms"))
MATH_ARITY = {"mfrac": 2, "mroot": 2, "msub": 2, "msup": 2, "msubsup": 3,
              "munder": 2, "mover": 2, "munderover": 3}
MATH_GROUPS = frozenset(("math", "mrow", "msqrt", "mtable", "mtr", "mtd"))
VARIANTS = frozenset("normal bold italic bold-italic double-struck fraktur bold-fraktur script bold-script sans-serif bold-sans-serif sans-serif-italic sans-serif-bold-italic monospace".split())


class VectorUnavailable(RuntimeError):
    pass


def mathml(raw):
    root = parse(raw, MATH, "math")
    for node in list(root.iter()):
        if node.tag != MATH + "semantics":
            continue
        if (node.attrib or (node.text or "").strip() or len(node) < 2
                or node[0].tag in (MATH + "annotation", MATH + "annotation-xml")):
            raise VectorRejected("mathml_semantics")
        for annotation in list(node)[1:]:
            if (annotation.tag != MATH + "annotation" or len(annotation)
                    or set(annotation.attrib) != {"encoding"}
                    or annotation.get("encoding") not in ("application/x-tex", "text/plain")
                    or (annotation.tail or "").strip()):
                raise VectorRejected("mathml_annotation")
            node.remove(annotation)
        node.tag = MATH + "mrow"
    for node in root.iter():
        tag = node.tag.removeprefix(MATH)
        if tag not in MATH_GROUPS and tag not in MATH_LEAVES and tag not in MATH_ARITY:
            raise VectorRejected("mathml_element")
        if tag == "math" and node is not root:
            raise VectorRejected("mathml_nested_root")
        if (node.tail or "").strip():
            raise VectorRejected("mathml_mixed_text")
        if tag in MATH_LEAVES:
            if len(node) or len(node.text or "") > 512:
                raise VectorRejected("mathml_token")
        elif (node.text or "").strip() or (tag in MATH_ARITY and len(node) != MATH_ARITY[tag]):
            raise VectorRejected("mathml_structure")
        if tag in MATH_GROUPS and not len(node):
            raise VectorRejected("mathml_empty")
        if tag == "mtable" and any(child.tag != MATH + "mtr" for child in node):
            raise VectorRejected("mathml_table")
        if tag == "mtr" and any(child.tag != MATH + "mtd" for child in node):
            raise VectorRejected("mathml_table")
        for key, value in node.attrib.items():
            if key == "display" and node is root and value in ("block", "inline"):
                continue
            if key == "mathvariant" and tag in MATH_LEAVES and value in VARIANTS:
                continue
            if key in ("stretchy", "symmetric", "fence", "separator", "largeop", "movablelimits") and tag == "mo" and value in ("true", "false"):
                continue
            if key in ("accent", "accentunder") and tag in ("mover", "munder", "munderover") and value in ("true", "false"):
                continue
            raise VectorRejected("mathml_attribute")
    return serialize(root, MATH)


def run_worker(mode, payload):
    node = shutil.which("node")
    if not node:
        raise VectorUnavailable("Node.js 24 and delivery renderer dependencies are required")
    try:
        result = subprocess.run([node, "--max-old-space-size=384", str(RENDERER / "worker.mjs"), mode],
                                cwd=RENDERER, input=payload, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        raise VectorRejected("vector_timeout") from None
    if result.returncode == 2:
        raise VectorRejected("vector_render_failed")
    if result.returncode != 0:
        raise VectorUnavailable("Vector renderer failed; install the pinned delivery renderer dependencies")
    maximum = MAX_XML if mode == "mathml" else MAX_PNG
    if not 0 < len(result.stdout) <= maximum:
        raise VectorRejected("vector_output_size")
    return result.stdout


def render_vector(asset):
    if asset["media_type"] == "application/mathml+xml":
        source = mathml(asset["payload"])
        sanitized = svg(run_worker("mathml", source), generated=True)
    elif asset["media_type"] == "image/svg+xml":
        sanitized = svg(asset["payload"])
    else:
        raise VectorRejected("unsupported_vector")
    return run_worker("svg", sanitized)
