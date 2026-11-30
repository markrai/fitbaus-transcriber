import base64
import hashlib
import io
import json
import shutil
import subprocess

from ..png import png_dimensions
from .notation_render import render_batch, renderer_identity


def qualify():
    from PIL import Image

    node = shutil.which("node")
    if not node or not subprocess.check_output([node, "--version"], text=True, timeout=10).startswith("v24."):
        raise RuntimeError("Node.js 24 required")
    formulas = (r"\sqrt{5}", "E=mc^{2}", "x^{2}=1", "x^{2}=1+2+3+4", r"\frac{1}{2}")
    identity = renderer_identity()
    outcomes = render_batch(formulas)
    hashes = set()
    widths = {}
    for formula in formulas:
        output, reason = outcomes[formula]
        if output is None or reason is not None:
            raise RuntimeError("Notation smoke renderer rejected a supported expression")
        raw = base64.b64decode(output["payload_base64"], validate=True)
        key = hashlib.sha256(raw).hexdigest()
        if key != output["png_sha256"] or key in hashes or len(raw) != output["size"]:
            raise RuntimeError("Notation smoke PNG identity mismatch")
        hashes.add(key)
        width, height = png_dimensions(raw)
        if (width, height) != (output["width"], output["height"]):
            raise RuntimeError("Notation smoke PNG dimensions mismatch")
        widths[formula] = width
        with Image.open(io.BytesIO(raw)) as image:
            if image.mode != "RGBA":
                raise RuntimeError("Expected transparent RGBA")
            pixels = image.get_flattened_data()
            if not any(a == 0 for _, _, _, a in pixels):
                raise RuntimeError("Expected transparent background")
            if not any((r, g, b, a) == (245, 245, 245, 255) for r, g, b, a in pixels):
                raise RuntimeError("Expected visible off-white mathematical glyphs")
    if widths["x^{2}=1+2+3+4"] <= widths["x^{2}=1"] or renderer_identity() != identity:
        raise RuntimeError("Incomplete notation or changing renderer identity")
    if render_batch(formulas) != outcomes:
        raise RuntimeError("Non-repeatable notation renderer output")
    return {"state": "passed", "formula_count": len(formulas), "renderer": identity}


if __name__ == "__main__":
    print(json.dumps(qualify(), sort_keys=True))
