"""Per-attempt implementation provenance for versioned narration jobs.

Every new piece attempt records what produced it: the implementation (the code modules the worker actually
loaded, the commit when it can be read, the runtime and package set), the plan and planner, the generation
policy and presentation, the model, precision, sampling and seed route, the input text, the generated audio
and the verification policy, verifier and evidence. Records written before this existed carry no provenance;
nothing here reconstructs or invents it for them.
"""
import importlib.metadata
from pathlib import Path
import platform
import subprocess
import sys

from .narrator_qualification import canonical, is_digest, sha
from .narrator_synthesis import SynthesisError


SCHEMA = "fitbaus.narrator-attempt-provenance/v1"
PACKAGE = "transcriber"
COMMIT_STATES = ("clean", "modified", "unavailable")
MAX_MODULES = 256


def loaded_modules(package=PACKAGE, modules=None):
    """Digests of the package's source modules loaded in this process: the code that actually ran."""
    directory = Path(__file__).resolve().parent
    found = {}
    for name, module in sorted((modules if modules is not None else sys.modules).items()):
        path = getattr(module, "__file__", None)
        if not name.startswith(package + ".") or not path:
            continue
        path = Path(path).resolve()
        if path.suffix != ".py" or not path.is_relative_to(directory):
            continue
        found[path.relative_to(directory).as_posix()] = sha(path.read_bytes())
    if not found or len(found) > MAX_MODULES:
        raise SynthesisError("Narration implementation modules could not be identified")
    return found


def source_revision(root):
    """The checked-out commit, or an explicit unavailable state. Never guessed."""
    def git(*args):
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=10,
                              check=True).stdout.strip()
    try:
        commit = git("rev-parse", "--verify", "HEAD")
        modified = git("status", "--porcelain", "--untracked-files=no", "--", PACKAGE)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"commit": None, "commit_state": "unavailable"}
    if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        return {"commit": None, "commit_state": "unavailable"}
    return {"commit": commit, "commit_state": "modified" if modified else "clean"}


def packages_identity():
    packages = sorted((d.metadata.get("Name", ""), d.version) for d in importlib.metadata.distributions())
    return sha(canonical(packages))


def implementation(root, adapter_sha256, modules=None, revision=None):
    if not is_digest(adapter_sha256):
        raise SynthesisError("Implementation provenance needs the worker identity")
    return {"adapter_sha256": adapter_sha256, **(revision or source_revision(root)),
            "modules": loaded_modules(modules=modules),
            "runtime": {"python": platform.python_version(), "implementation": platform.python_implementation(),
                        "platform": platform.platform(), "machine": platform.machine()},
            "packages_sha256": packages_identity()}


def worker_context(implementation_value, model_sha256, verifier_identity):
    """What stays the same for every attempt of one worker process."""
    checked_implementation(implementation_value)
    if not is_digest(model_sha256) or not isinstance(verifier_identity, dict) or not verifier_identity:
        raise SynthesisError("Attempt provenance needs the model and verifier identities")
    return {"implementation": implementation_value, "model_sha256": model_sha256,
            "verifier": verifier_identity}


def attempt(context, job, plan, policy, segment, layout, piece, route, raw_audio, verification):
    from .narrator_jobs import layout_identity
    from .narrator_synthesis import audio_info

    if context is None:
        raise SynthesisError("New narration attempts must record their provenance")
    span = layout["pieces"][piece]
    info = audio_info(raw_audio)
    rules = policy["verification"]
    return {
        "schema": SCHEMA,
        "implementation": context["implementation"],
        "plan": {"plan_sha256": plan["plan_sha256"], "schema": plan["schema"], "planner": plan["policy"]},
        "reference_profile_sha256": job["reference_profile_sha256"],
        "policy": {"key": job["policy"], "sha256": job["policy_sha256"],
                   "presentation": policy["presentation"]["name"],
                   "segmentation": policy["segmentation"]["name"],
                   "classification": policy["classification"]["name"]},
        "synthesis": {"model_sha256": context["model_sha256"], "voice": policy["voice"],
                      "precision": route["precision"], "generation": route["generation"],
                      "content_class": route["content_class"], "route": route["route"],
                      "attempt": route["attempt"], "seed": route["seed"], "decode": policy["decode"],
                      "runtime": policy["runtime"]},
        "input": {"segment_index": segment["index"], "segment_text_sha256": segment["text_sha256"],
                  "piece": piece, "start": span["start"], "end": span["end"],
                  "source_sha256": sha(segment["text"][span["start"]:span["end"]].encode("utf-8")),
                  "spoken_sha256": span["spoken_sha256"], "layout_sha256": layout_identity(layout),
                  "layout_level": layout["level"]},
        "audio": {"audio_sha256": info["audio_sha256"], "frames": info["frames"],
                  "sample_rate": info["sample_rate"]},
        "verification": {"name": rules["name"], "policy_sha256": sha(canonical(rules)),
                         "verifier": context["verifier"],
                         "transcript_sha256": sha(verification["transcript"].encode("utf-8")),
                         "reasons": verification["reasons"], "passed": verification["passed"]},
    }


def checked_implementation(value):
    keys = {"adapter_sha256", "commit", "commit_state", "modules", "runtime", "packages_sha256"}
    if (not isinstance(value, dict) or set(value) != keys or not is_digest(value["adapter_sha256"])
            or value["commit_state"] not in COMMIT_STATES
            or (value["commit"] is None) != (value["commit_state"] == "unavailable")
            or (value["commit"] is not None and (not isinstance(value["commit"], str) or len(value["commit"]) != 40))
            or not isinstance(value["modules"], dict) or not 1 <= len(value["modules"]) <= MAX_MODULES
            or not all(isinstance(k, str) and is_digest(v) for k, v in value["modules"].items())
            or not isinstance(value["runtime"], dict)
            or set(value["runtime"]) != {"python", "implementation", "platform", "machine"}
            or not is_digest(value["packages_sha256"])):
        raise SynthesisError("Attempt implementation provenance is invalid")
    return value


def checked(value, record, job):
    """Validate a saved provenance block against its own attempt record and job; fail closed."""
    keys = {"schema", "implementation", "plan", "reference_profile_sha256", "policy", "synthesis", "input",
            "audio", "verification"}
    if not isinstance(value, dict) or set(value) != keys or value["schema"] != SCHEMA:
        raise SynthesisError("Attempt provenance is invalid")
    checked_implementation(value["implementation"])
    plan, policy, synthesis = value["plan"], value["policy"], value["synthesis"]
    piece, audio, verification = value["input"], value["audio"], value["verification"]
    if (not isinstance(plan, dict) or plan.get("plan_sha256") != job["plan_sha256"]
            or value["reference_profile_sha256"] != job["reference_profile_sha256"]
            or not isinstance(policy, dict) or policy.get("key") != job["policy"]
            or policy.get("sha256") != job["policy_sha256"]
            or not isinstance(synthesis, dict) or not is_digest(synthesis.get("model_sha256"))
            or synthesis.get("route") != record["route"] or synthesis.get("attempt") != record["attempt"]
            or synthesis.get("seed") != record["seed"]
            or not isinstance(synthesis.get("precision"), dict)
            or synthesis["precision"].get("name") != record["precision"]
            or synthesis.get("content_class") != record["content_class"]
            or not isinstance(piece, dict)
            or any(piece.get(a) != record[b] for a, b in (
                ("segment_index", "segment_index"), ("segment_text_sha256", "text_sha256"), ("piece", "piece"),
                ("start", "start"), ("end", "end"), ("spoken_sha256", "spoken_sha256"),
                ("layout_sha256", "layout_sha256"), ("layout_level", "layout_level")))
            or not is_digest(piece.get("source_sha256"))
            or not isinstance(audio, dict) or audio.get("audio_sha256") != record["audio_sha256"]
            or audio.get("frames") != record["frames"]
            or not isinstance(verification, dict)
            or verification.get("name") != record["verification"].get("policy")
            or not is_digest(verification.get("policy_sha256"))
            or not isinstance(verification.get("verifier"), dict)
            or verification.get("transcript_sha256") != sha(
                str(record["verification"].get("transcript", "")).encode("utf-8"))
            or verification.get("reasons") != record["verification"]["reasons"]
            or verification.get("passed") != record["verification"]["passed"]):
        raise SynthesisError("Attempt provenance disagrees with its record")
    return value
