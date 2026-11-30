import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import threading
import xml.etree.ElementTree as ET

from .raster import normalize_raster
from .svg_validation import VectorRejected, svg
from .latex_validation import validate_latex

RENDERER = Path(__file__).resolve().parent / "delivery_renderer"
RENDER_POLICY = "explicit-notation-transparent-f5f5f5/v1"
FOREGROUND = "#f5f5f5"
BATCH = 16
TIMEOUT = 60
MAX_RESPONSE = 32 * 1024 * 1024
_RENDER_LOCK = threading.Lock()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def renderer_identity():
    lock = RENDERER / "package-lock.json"
    if not lock.is_file() or not shutil.which("node"):
        raise RuntimeError("Install the delivery renderer dependencies using Node.js 24 first")
    return {"policy": RENDER_POLICY, "lock_sha256": sha(lock.read_bytes()),
            "worker_sha256": sha((RENDERER / "notation-worker.mjs").read_bytes())}


def batch(mode, requests):
    if not requests:
        return {}
    if len(requests) > BATCH:
        raise ValueError("Notation render batch exceeds limit")
    try:
        result = subprocess.run(
            ["node", "--max-old-space-size=384", str(RENDERER / "notation-worker.mjs"), mode],
            input=json.dumps(requests, ensure_ascii=True).encode("ascii"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=RENDERER,
            timeout=TIMEOUT, check=True,
        )
    except subprocess.TimeoutExpired:
        return {row["id"]: {"error": "renderer_timeout"} for row in requests}
    except (OSError, subprocess.CalledProcessError):
        raise RuntimeError("Notation renderer unavailable; check Node.js and installed delivery dependencies") from None
    if len(result.stdout) > MAX_RESPONSE:
        raise RuntimeError("Notation renderer output exceeds limit")
    try:
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        expected = {row["id"] for row in requests}
        if len(rows) != len(expected) or {row["id"] for row in rows} != expected:
            raise ValueError()
        if any(set(row) not in ({"id", "value"}, {"id", "error"})
               or not isinstance(row.get("value", row.get("error")), str) for row in rows):
            raise ValueError()
    except (ValueError, KeyError, TypeError, AttributeError):
        raise RuntimeError("Invalid notation renderer response") from None
    return {row["id"]: row for row in rows}


def transparent_svg(raw):
    clean = svg(raw, generated=True)
    root = ET.fromstring(clean)
    for node in root.iter():
        for attribute in ("fill", "stroke"):
            if attribute in node.attrib and node.get(attribute) != "none":
                node.set(attribute, FOREGROUND)
    root.set("fill", FOREGROUND)
    return ET.tostring(root, encoding="unicode")


def render_batch(formulas):
    if not _RENDER_LOCK.acquire(blocking=False):
        raise RuntimeError("Notation renderer busy")
    try:
        return _render_batch(formulas)
    finally:
        _RENDER_LOCK.release()


def _render_batch(formulas):
    if (not isinstance(formulas, (list, tuple)) or len(formulas) > BATCH
            or any(not isinstance(tex, str) for tex in formulas)
            or len(set(formulas)) != len(formulas)):
        raise ValueError("Invalid notation formula batch")
    validated = [validate_latex(tex) for tex in formulas]
    requests = [{"id": sha(tex.encode("ascii")), "value": tex} for tex in validated]
    by_id = {row["id"]: row["value"] for row in requests}
    outcomes, safe = {}, []
    for key, row in batch("tex", requests).items():
        tex = by_id[key]
        if "error" in row:
            outcomes[tex] = (None, "tex_render_failed")
            continue
        try:
            value = transparent_svg(row["value"].encode("utf-8"))
        except VectorRejected as error:
            outcomes[tex] = (None, str(error))
            continue
        except (ValueError, ET.ParseError, OverflowError):
            outcomes[tex] = (None, "svg_rejected")
            continue
        safe.append({"id": key, "value": value})
    for key, row in batch("png", safe).items():
        tex = by_id[key]
        if "error" in row:
            outcomes[tex] = (None, "png_render_failed")
            continue
        try:
            raw = base64.b64decode(row["value"], validate=True)
        except ValueError:
            outcomes[tex] = (None, "png_rejected")
            continue
        if not 0 < len(raw) <= 1024 * 1024:
            outcomes[tex] = (None, "png_rejected")
            continue
        outcomes[tex] = normalize_raster({"media_type": "image/png", "payload": raw})
    return outcomes
