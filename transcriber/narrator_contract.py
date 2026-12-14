"""Explicit synthesis runtime contract for new versioned narration jobs.

Versioned jobs made before this contract seal an adapter identity over whole source files, every installed
package and the full platform string. Any edit to one of those files, any package install and any OS update
stranded the job, even when the edit could not change a single sample. The contract binds only what can
change narration or its verdicts, and names it:

- synthesis: the code that renders, quantises, decodes, presents, lays out, routes seeds and joins audio,
  bound at file or symbol level, plus the model and the synthesis packages;
- verification: the verdict code, the edge checks and the verifier service, plus the verifier's identity;
- runtime: Python major.minor, operating system and major release, machine.

Planner and presentation identity are bound by the job's plan and policy hashes and by the presentation
code under synthesis. Everything else (workbench, review, storage, provenance, progress, orchestration
outside the bound symbols) is application code: changing it does not invalidate a job, and each attempt's
provenance records it.

Bound code is read with the ast module and hashed as its normalised syntax tree, without comments,
docstrings, formatting or line endings, so the contract never depends on importing changed code and
cosmetic edits do not count as behaviour changes. A bound symbol that cannot be found fails closed.
"""
import ast
import importlib.metadata
from pathlib import Path
import platform

from .narrator_qualification import canonical, is_digest, sha
from .narrator_synthesis import SynthesisError


SCHEMA = "fitbaus.narrator-synthesis-contract/v1"
WHOLE = "*"
SYNTHESIS = {
    "narrator_mlx.py": WHOLE,
    "narrator_mlx_quantize.py": WHOLE,
    "narrator_presentation.py": WHOLE,
    # sentence-cap-v2 piece layout uses planner v2's sentence detector.
    "narrator_planner.py": WHOLE,
    "narrator_mlx_runtime.py": ("QUALIFIED_CHUNKED_DECODE", "FIXED_OPTIONS", "decoder_of", "bound_decode",
                                "PolicyRenderer"),
    "narrator_policy.py": ("PRECISIONS", "SEED_STRIDE", "MAX_REGENERATION_ROUNDS", "precision", "generation",
                           "attempt_seed", "round_size", "route"),
    "narrator_segmentation.py": ("join_wavs",),
    "narrator_n5.py": ("PolicyRun",),
}
VERIFICATION = {
    "narrator_verifier.py": ("PROTOCOL", "SILENCE_DBFS", "WINDOW_S", "MAX_LEADING_SILENCE_S", "edit_runs",
                             "silences", "pcm", "edge_verdict", "verdict", "serve"),
    "narrator_edges.py": WHOLE,
    # risk-v2 judges unrecorded piece starts with planner v2's sentence detector.
    "narrator_planner.py": WHOLE,
    "narrator_lab_text.py": WHOLE,
    "narrator_fidelity.py": ("normalized_words", "align_words"),
}
SYNTHESIS_PACKAGES = ("mlx", "mlx-metal", "mlx-audio", "mlx-lm", "numpy", "transformers", "tokenizers",
                      "safetensors", "huggingface-hub", "soundfile", "scipy", "librosa", "einops")
VERIFIER_KEYS = ("protocol", "engine", "model", "model_sha256", "python", "packages", "decode", "options")
PARTS = ("synthesis", "verification", "runtime")


def without_docstrings(node):
    for item in ast.walk(node):
        body = getattr(item, "body", None)
        if (isinstance(item, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and body
                and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            item.body = body[1:] or [ast.Pass()]
    return node


def tree_digest(node):
    return sha(ast.dump(without_docstrings(node), annotate_fields=True, include_attributes=False).encode("utf-8"))


def symbols(text, names):
    """Normalised syntax-tree digests of top-level functions, classes and assignments, by name."""
    tree = ast.parse(text)
    found = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            keys = [node.name]
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            keys = [t.id for t in targets if isinstance(t, ast.Name)]
        else:
            continue
        for key in keys:
            if key in names:
                if key in found:
                    raise SynthesisError("Contract symbol is defined more than once: " + key)
                found[key] = tree_digest(node)
    missing = sorted(set(names) - set(found))
    if missing:
        raise SynthesisError("Contract symbols are missing: " + ", ".join(missing))
    return found


def bindings(table, directory):
    directory = Path(directory)
    result = {}
    for name, names in sorted(table.items()):
        text = (directory / name).read_bytes().decode("utf-8")
        result[name] = {WHOLE: tree_digest(ast.parse(text))} if names == WHOLE else symbols(text, names)
    return result


def installed_packages(names=SYNTHESIS_PACKAGES):
    versions = {}
    for name in names:
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    return versions


def current_runtime():
    release = platform.mac_ver()[0] or platform.release()
    return {"python": ".".join(platform.python_version_tuple()[:2]), "system": platform.system(),
            "release_major": release.split(".")[0], "machine": platform.machine()}


def contract(model_sha256, verifier_identity, *, source_dir=None, packages=None, runtime=None):
    if not is_digest(model_sha256):
        raise SynthesisError("The synthesis contract needs the model identity")
    if not isinstance(verifier_identity, dict) or not set(VERIFIER_KEYS) <= set(verifier_identity):
        raise SynthesisError("The synthesis contract needs the verifier identity")
    directory = Path(source_dir) if source_dir is not None else Path(__file__).resolve().parent
    return {"schema": SCHEMA,
            "synthesis": {"model_sha256": model_sha256, "bindings": bindings(SYNTHESIS, directory),
                          "packages": installed_packages() if packages is None else packages},
            "verification": {"bindings": bindings(VERIFICATION, directory),
                             "verifier": {key: verifier_identity[key] for key in VERIFIER_KEYS}},
            "runtime": current_runtime() if runtime is None else runtime}


def identity(value):
    checked(value)
    return sha(canonical(value))


def checked(value):
    if (not isinstance(value, dict) or set(value) != {"schema", *PARTS} or value["schema"] != SCHEMA
            or not isinstance(value["synthesis"], dict)
            or set(value["synthesis"]) != {"model_sha256", "bindings", "packages"}
            or not is_digest(value["synthesis"]["model_sha256"])
            or not isinstance(value["verification"], dict)
            or set(value["verification"]) != {"bindings", "verifier"}
            or not isinstance(value["runtime"], dict)
            or set(value["runtime"]) != {"python", "system", "release_major", "machine"}):
        raise SynthesisError("Synthesis contract is invalid")
    for part, table in (("synthesis", SYNTHESIS), ("verification", VERIFICATION)):
        bound = value[part]["bindings"]
        if not isinstance(bound, dict) or set(bound) != set(table) or any(
                not isinstance(bound[name], dict) or set(bound[name]) != ({WHOLE} if names == WHOLE else set(names))
                or not all(is_digest(v) for v in bound[name].values()) for name, names in table.items()):
            raise SynthesisError("Synthesis contract bindings are invalid")
    return value


def changes(saved, current):
    """Which contract parts differ: the basis for deciding what a change permits."""
    checked(saved)
    checked(current)
    return [part for part in PARTS if canonical(saved[part]) != canonical(current[part])]


def consequence(parts):
    """What a contract change permits. Anything not established as compatible fails closed."""
    if not parts:
        return "continue"
    if parts == ["verification"]:
        return "reverify"
    return "new-job"


MESSAGES = {
    "reverify": ("Only the verification code or verifier changed. Synthesis in this job is refused; its audio "
                 "is still valid and could be re-verified under the new verifier without regeneration."),
    "new-job": ("The synthesis code, model, synthesis packages or runtime changed. Continuing this job could "
                "mix incompatible audio; start a new job."),
}
