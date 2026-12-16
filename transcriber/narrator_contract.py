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

The v4 contract covers risk-v3 jobs: it adds the modules that judge a piece word by word. The v5 contract does the
same for risk-v4. Serial jobs under earlier policies still use v2, and exclusive batch jobs use v3.

The v2 contract expands the original v1 dependency manifest and binds import statements in symbol-bound
modules. V1 remains readable with its original manifest, but new workers do not continue v1 contracts.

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


SCHEMA_V1 = "fitbaus.narrator-synthesis-contract/v1"
SCHEMA = "fitbaus.narrator-synthesis-contract/v2"
BATCH_SCHEMA = "fitbaus.narrator-synthesis-contract/v3"
CONTENT_SCHEMA = "fitbaus.narrator-synthesis-contract/v4"
CONTENT_SCHEMA_V5 = "fitbaus.narrator-synthesis-contract/v5"
SCHEMAS = (SCHEMA_V1, SCHEMA, BATCH_SCHEMA, CONTENT_SCHEMA, CONTENT_SCHEMA_V5)
# Contracts that this version seals for new serial jobs.
SERIAL_SCHEMAS = (SCHEMA, CONTENT_SCHEMA, CONTENT_SCHEMA_V5)
# The contract that covers each word-by-word verification. Every other policy uses v2, or v3 in batches.
CONTENT_SCHEMAS = {"risk-v3": CONTENT_SCHEMA, "risk-v4": CONTENT_SCHEMA_V5}
WHOLE = "*"
IMPORTS = "@imports"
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
SYNTHESIS_V2 = {
    **SYNTHESIS,
    "narrator_policy.py": (*SYNTHESIS["narrator_policy.py"], "CONTENT_CLASSES", "MAX_ATTEMPTS",
                           "POLICY_SCHEMA", "GENERATION_KEYS", "COMPONENTS", "EDGE_KEYS",
                           "WORD_REVIEW_EDGE_KEYS", "VERIFICATION_KEYS", "exact", "positive_int",
                           "finite", "component", "checked_precision", "checked_policy",
                           "policy_identity", "policy_key"),
    "narrator_segmentation.py": (*SYNTHESIS["narrator_segmentation.py"], "MAX_PIECES", "MAX_JOIN_FRAMES"),
    "narrator_synthesis.py": ("MAX_SEGMENT_CHARS", "MAX_AUDIO_BYTES", "SAMPLE_RATE", "audio_info",
                              "bounded_audio"),
    "narrator_breeze.py": ("MAX_MODEL_FILES", "MAX_MODEL_BYTES", "model_identity"),
    "narrator_reference.py": WHOLE,
    "narrator_qualification.py": ("DIGEST", "canonical", "sha", "is_digest"),
    "narrator_n5.py": ("PolicyRun", "run_policy_job", "policy_run", "MAX_BATCH"),
    "narrator_jobs.py": ("MAX_PIECES", "MAX_ATTEMPT_FILES", "MAX_LAYOUT_LEVEL", "OUTCOMES", "DECISIONS",
                         "ATTEMPT_SCHEMA", "ATTEMPT_SCHEMA_V2", "ATTEMPT_KEYS", "CHECKPOINT_SCHEMA_V2",
                         "REVIEW_SCHEMA", "stem", "layout_identity", "checked_layout", "attempt_record",
                         "checked_provenance", "read_attempt", "piece_attempts", "checked_review",
                         "chosen_row", "commit_marker", "commit_segment", "mark_review", "verified_v2",
                         "verified_segment", "layout_level", "archived_review", "regeneration_rounds",
                         "review_request", "job_state"),
}
VERIFICATION_V2 = {
    **VERIFICATION,
    "narrator_verifier.py": (*VERIFICATION["narrator_verifier.py"], "VERIFIER_PACKAGES",
                             "model_directory", "directory_digest", "VerifierClient"),
}
SYNTHESIS_V3 = {
    **SYNTHESIS_V2,
    "narrator_batch.py": WHOLE,
    "narrator_staging.py": WHOLE,
    "narrator_provenance.py": WHOLE,
    "narrator_source.py": WHOLE,
    "narrator_notes.py": WHOLE,
    "narrator_synthesis.py": WHOLE,
    "narrator_jobs.py": WHOLE,
    "narrator_n5.py": (*SYNTHESIS_V2["narrator_n5.py"], "job_identity"),
}
# risk-v3 jobs. The v2 tables stay as they are, so saved v2 contracts remain readable.
SYNTHESIS_V4 = {
    **SYNTHESIS_V2,
    "narrator_jobs.py": (*SYNTHESIS_V2["narrator_jobs.py"], "spoken_presentation"),
    "narrator_n5.py": (*SYNTHESIS_V2["narrator_n5.py"], "contract_schema", "job_identity"),
    "narrator_policy.py": (*SYNTHESIS_V2["narrator_policy.py"], "CONTENT_KEYS"),
}
VERIFICATION_V4 = {
    **VERIFICATION_V2,
    "narrator_verifier.py": (*VERIFICATION_V2["narrator_verifier.py"], "content_result"),
    "narrator_content.py": WHOLE,
    "narrator_equivalence.py": WHOLE,
    "narrator_lexicon.py": WHOLE,
}
# risk-v4 jobs: the same synthesis, with the corrected confirmation and equivalence bound as well.
VERIFICATION_V5 = {
    **VERIFICATION_V4,
    "narrator_content_v4.py": WHOLE,
    "narrator_equivalence_v3.py": WHOLE,
    "narrator_homophones.py": WHOLE,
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


def bindings(table, directory, *, include_imports=False):
    directory = Path(directory)
    result = {}
    for name, names in sorted(table.items()):
        text = (directory / name).read_bytes().decode("utf-8")
        result[name] = {WHOLE: tree_digest(ast.parse(text))} if names == WHOLE else symbols(text, names)
        if include_imports and names != WHOLE:
            imports = [node for node in ast.parse(text).body if isinstance(node, (ast.Import, ast.ImportFrom))]
            result[name][IMPORTS] = tree_digest(ast.Module(body=imports, type_ignores=[]))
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


def tables(schema):
    if schema == SCHEMA_V1:
        return SYNTHESIS, VERIFICATION
    if schema == SCHEMA:
        return SYNTHESIS_V2, VERIFICATION_V2
    if schema == BATCH_SCHEMA:
        return SYNTHESIS_V3, VERIFICATION_V2
    if schema == CONTENT_SCHEMA:
        return SYNTHESIS_V4, VERIFICATION_V4
    if schema == CONTENT_SCHEMA_V5:
        return SYNTHESIS_V4, VERIFICATION_V5
    raise SynthesisError("Unsupported synthesis contract schema")


def contract(model_sha256, verifier_identity, *, source_dir=None, packages=None, runtime=None, schema=SCHEMA):
    if not is_digest(model_sha256):
        raise SynthesisError("The synthesis contract needs the model identity")
    if not isinstance(verifier_identity, dict) or not set(VERIFIER_KEYS) <= set(verifier_identity):
        raise SynthesisError("The synthesis contract needs the verifier identity")
    directory = Path(source_dir) if source_dir is not None else Path(__file__).resolve().parent
    synthesis, verification = tables(schema)
    include_imports = schema != SCHEMA_V1
    return {"schema": schema,
            "synthesis": {"model_sha256": model_sha256, "bindings": bindings(synthesis, directory, include_imports=include_imports),
                          "packages": installed_packages() if packages is None else packages},
            "verification": {"bindings": bindings(verification, directory, include_imports=include_imports),
                             "verifier": {key: verifier_identity[key] for key in VERIFIER_KEYS}},
            "runtime": current_runtime() if runtime is None else runtime}


def identity(value):
    checked(value)
    return sha(canonical(value))


def checked(value):
    if (not isinstance(value, dict) or set(value) != {"schema", *PARTS} or value["schema"] not in SCHEMAS
            or not isinstance(value["synthesis"], dict)
            or set(value["synthesis"]) != {"model_sha256", "bindings", "packages"}
            or not is_digest(value["synthesis"]["model_sha256"])
            or not isinstance(value["verification"], dict)
            or set(value["verification"]) != {"bindings", "verifier"}
            or not isinstance(value["runtime"], dict)
            or set(value["runtime"]) != {"python", "system", "release_major", "machine"}):
        raise SynthesisError("Synthesis contract is invalid")
    for part, table in zip(("synthesis", "verification"), tables(value["schema"])):
        bound = value[part]["bindings"]
        if not isinstance(bound, dict) or set(bound) != set(table) or any(
                not isinstance(bound[name], dict) or set(bound[name]) != ({WHOLE} if names == WHOLE else
                                                                        set(names) | ({IMPORTS} if value["schema"] != SCHEMA_V1 else set()))
                or not all(is_digest(v) for v in bound[name].values()) for name, names in table.items()):
            raise SynthesisError("Synthesis contract bindings are invalid")
    return value


def changes(saved, current):
    """Which contract parts differ: the basis for deciding what a change permits."""
    checked(saved)
    checked(current)
    if saved["schema"] != current["schema"]:
        return ["contract-schema"]
    return [part for part in PARTS if canonical(saved[part]) != canonical(current[part])]


def consequence(parts):
    """What a contract change permits. Anything not established as compatible fails closed."""
    if not parts:
        return "continue"
    if parts == ["contract-schema"]:
        return "schema"
    if parts == ["verification"]:
        return "reverify"
    return "new-job"


MESSAGES = {
    "reverify": ("Only the verification code or verifier changed. Synthesis in this job is refused; its audio "
                 "is still valid and could be re-verified under the new verifier without regeneration."),
    "new-job": ("The synthesis code, model, synthesis packages or runtime changed. Continuing this job could "
                "mix incompatible audio; start a new job."),
    "schema": ("The saved contract does not cover all dependencies in this version. Resume using the original "
               "qualified checkout and environment, or create a separate new job after preserving the existing audio."),
}
