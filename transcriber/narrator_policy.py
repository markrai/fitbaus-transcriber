import copy
import math

from .narrator_qualification import QualificationError, canonical, sha
from .narrator_synthesis import SynthesisError


POLICY_SCHEMA = "fitbaus.narrator-generation-policy/v1"
LEGACY_ROUTE = "legacy-bf16-v1"
CONTENT_CLASSES = ("prose", "structured")
PRECISIONS = {"bf16": None, "q8": (8, 8), "b8d4": (8, 4)}
GENERATION_KEYS = {"temperature", "top_k", "top_p", "repetition_penalty", "max_tokens", "cfg_scale"}
COMPONENTS = {
    "presentation": {"pause-v1", "spoken-v1", "spoken-notes-v1", "spoken-v2", "spoken-notes-v2",
                     "spoken-v3", "spoken-notes-v3", "spoken-v4", "spoken-notes-v4"},
    "segmentation": {"sentence-cap-v1", "sentence-cap-v2"},
    "classification": {"structured-blocks-v1"},
    "seeds": {"derived-v1"},
    "decode": {"bounded-chunked-v1"},
    "verification": {"risk-v1", "risk-v2", "risk-v3"},
    "fallback": {"q8-then-review-v1", "review-only-v1"},
}
IMPLEMENTED = {"seeds": {"derived-v1"}, "decode": {"bounded-chunked-v1"}, 
               "presentation": {"pause-v1", "spoken-v1", "spoken-notes-v1", "spoken-v2", "spoken-notes-v2",
                                "spoken-v3", "spoken-notes-v3", "spoken-v4", "spoken-notes-v4"},
               "segmentation": {"sentence-cap-v1", "sentence-cap-v2"}, "classification": {"structured-blocks-v1"},
               "verification": {"risk-v1", "risk-v2", "risk-v3"}, "fallback": {"q8-then-review-v1", "review-only-v1"}}
MAX_ATTEMPTS = 4
SEED_STRIDE = 1000


def precision(name):
    bits = PRECISIONS[name]
    value = {"name": name, "scope": "transformer-linear-v1"}
    if bits is not None:
        value.update(backbone_bits=bits[0], depth_bits=bits[1], group_size=64, mode="affine")
    return value


def generation(temperature):
    return {"temperature": temperature, "top_k": 50, "top_p": 1.0, "repetition_penalty": 1.1,
            "max_tokens": 1500, "cfg_scale": 1.0}


def candidate(name, precision_name, fallback):
    return {
        "schema": POLICY_SCHEMA, "name": name, "revision": 1, "backend": "mlx",
        "voice": {"mode": "voice_clone", "reference": "b1"},
        "precision": precision(precision_name),
        "presentation": {"name": "pause-v1"},
        "segmentation": {"name": "sentence-cap-v1", "max_audio_s": 60, "letters_per_s": 10.0,
                         "structured_letters_per_s": 5.0, "structured_group": 3},
        "classification": {"name": "structured-blocks-v1"},
        "generation": {"prose": generation(0.9), "structured": generation(0.6)},
        "seeds": {"name": "derived-v1", "base": 7, "stride": SEED_STRIDE, "max_attempts": 3},
        "decode": {"name": "bounded-chunked-v1", "chunk_frames": 300, "left_context_frames": 25},
        "runtime": {"mlx_cache_limit_bytes": 1 << 30, "compile": False},
        "verification": {"name": "risk-v1", "engine": "mlx-whisper",
                         "model": "mlx-community/whisper-large-v3-turbo",
                         "prose": "structural", "structured": "strict", "max_run_words": 3,
                         "min_duration_ratio": 0.5, "max_duration_ratio": 2.5, "max_silence_s": 2.5},
        "fallback": fallback,
    }


EDGE_KEYS = ("opening_deletions", "closing_deletions", "inside_opening_edits", "context_s", "pad_s")
CONTENT_KEYS = ("context_s", "pad_s")
WORD_REVIEW_EDGE_KEYS = EDGE_KEYS + ("word_review_deletions",)
VERIFICATION_KEYS = ("engine", "model", "prose", "structured", "max_run_words", "min_duration_ratio",
                     "max_duration_ratio", "max_silence_s")


def boundary_aware(policy):
    """risk-v2: risk-v1 plus opening and closing word checks with contextual corroboration. Experimental."""
    policy = copy.deepcopy(policy)
    policy["revision"] = 2
    policy["verification"] = {**policy["verification"], "name": "risk-v2",
                              "edges": {"opening_deletions": 2, "closing_deletions": 2, "inside_opening_edits": 1,
                                        "context_s": 6.0, "pad_s": 1.0}}
    return policy


def sentence_layout(policy):
    """sentence-cap-v2: split over-long segments into pieces at sentence boundaries found by planner v2's
    detector, so an abbreviation, initial or date is never taken for a sentence end. Experimental."""
    policy = copy.deepcopy(policy)
    policy["revision"] = 3
    policy["segmentation"] = {**policy["segmentation"], "name": "sentence-cap-v2"}
    return policy


def word_review(policy):
    """Missing-word evidence below the rejection floor goes to human review: a single word missing at an
    opening or closing in both readings is neither accepted nor regenerated. Two or more missing words in
    both readings are still rejected and regenerated. Experimental."""
    policy = copy.deepcopy(policy)
    policy["revision"] = 4
    policy["verification"] = {**policy["verification"],
                              "edges": {**policy["verification"]["edges"], "word_review_deletions": 1}}
    return policy


REVIEW_ONLY = {"name": "review-only-v1"}
REGISTRY = {
    "mlx-b8d4-pause-v1-r1": candidate("mlx-b8d4-pause-v1", "b8d4", {
        "name": "q8-then-review-v1", "precision": precision("q8"), "classes": ["prose"]}),
    "mlx-q8-pause-v1-r1": candidate("mlx-q8-pause-v1", "q8", REVIEW_ONLY),
    "mlx-bf16-pause-v1-r1": candidate("mlx-bf16-pause-v1", "bf16", REVIEW_ONLY),
}
REGISTRY["mlx-b8d4-pause-v1-r2"] = boundary_aware(REGISTRY["mlx-b8d4-pause-v1-r1"])
REGISTRY["mlx-b8d4-pause-v1-r3"] = sentence_layout(REGISTRY["mlx-b8d4-pause-v1-r2"])
REGISTRY["mlx-b8d4-pause-v1-r4"] = word_review(REGISTRY["mlx-b8d4-pause-v1-r3"])
REGISTRY["mlx-b8d4-spoken-v1-r1"] = {**copy.deepcopy(REGISTRY["mlx-b8d4-pause-v1-r4"]),
                                     "name": "mlx-b8d4-spoken-v1", "revision": 1,
                                     "presentation": {"name": "spoken-v1"}}
REGISTRY["mlx-b8d4-spoken-notes-v1-r1"] = {**copy.deepcopy(REGISTRY["mlx-b8d4-spoken-v1-r1"]),
                                           "name": "mlx-b8d4-spoken-notes-v1",
                                           "presentation": {"name": "spoken-notes-v1"}}


def speaking(key, name):
    """A registered policy with another presentation, as the first revision of its own name."""
    return {**copy.deepcopy(REGISTRY[key]), "name": "mlx-b8d4-" + name, "revision": 1, "presentation": {"name": name}}


REGISTRY["mlx-b8d4-spoken-v2-r1"] = speaking("mlx-b8d4-spoken-v1-r1", "spoken-v2")
REGISTRY["mlx-b8d4-spoken-notes-v2-r1"] = speaking("mlx-b8d4-spoken-notes-v1-r1", "spoken-notes-v2")


def content_checked(policy):
    """risk-v3: every difference between the spoken text and the transcript counts, wherever it is. A confirmed one
    rejects and one that cannot be settled goes to review. See narrator_content. Experimental."""
    policy = copy.deepcopy(policy)
    policy["revision"] += 1
    verification = {key: value for key, value in policy["verification"].items() if key != "edges"}
    policy["verification"] = {**verification, "name": "risk-v3",
                              "content": {key: policy["verification"]["edges"][key] for key in CONTENT_KEYS}}
    return policy


for _key in ("spoken-v1", "spoken-notes-v1", "spoken-v2", "spoken-notes-v2"):
    REGISTRY[f"mlx-b8d4-{_key}-r2"] = content_checked(REGISTRY[f"mlx-b8d4-{_key}-r1"])

BREEZE_POSITIONS = 2048


def quality_first(presentation):
    """BF16 for every attempt, the official sampling for both content classes, and the official limit on prompt plus
    output. risk-v3 is allowed for this trial only: it did not qualify in Phases 5D.3 and 5D.6. Experimental."""
    policy = candidate("mlx-bf16-" + presentation, "bf16", copy.deepcopy(REVIEW_ONLY))
    verified = REGISTRY["mlx-b8d4-spoken-v2-r2"]
    policy.update(presentation={"name": presentation}, segmentation=copy.deepcopy(verified["segmentation"]),
                  verification=copy.deepcopy(verified["verification"]),
                  generation={key: generation(0.9) for key in CONTENT_CLASSES})
    policy["runtime"]["max_positions"] = BREEZE_POSITIONS
    return policy


for _key in ("spoken-v3", "spoken-notes-v3", "spoken-v4", "spoken-notes-v4"):
    REGISTRY[f"mlx-bf16-{_key}-r1"] = quality_first(_key)


def exact(value, keys, label):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise SynthesisError("Invalid narrator policy " + label)
    return value


def positive_int(value, label, upper):
    if type(value) is not int or not 1 <= value <= upper:
        raise SynthesisError("Invalid narrator policy " + label)
    return value


def finite(value, label, lower, upper):
    if type(value) not in (int, float) or not math.isfinite(value) or not lower <= value <= upper:
        raise SynthesisError("Invalid narrator policy " + label)
    return value


def component(policy, key, extra):
    value = exact(policy[key], {"name", *extra}, key)
    if value["name"] not in COMPONENTS[key]:
        raise SynthesisError("Unknown narrator policy " + key + ": " + str(value["name"]))
    return value


def checked_precision(value, label):
    name = value.get("name") if isinstance(value, dict) else None
    if name not in PRECISIONS or value != precision(name):
        raise SynthesisError("Invalid narrator policy " + label)
    return value


def checked_policy(policy):
    exact(policy, {"schema", "name", "revision", "backend", "voice", "precision", "presentation",
                   "segmentation", "classification", "generation", "seeds", "decode", "runtime",
                   "verification", "fallback"}, "fields")
    if policy["schema"] != POLICY_SCHEMA or policy["backend"] != "mlx":
        raise SynthesisError("Unsupported narrator policy schema or backend")
    name = policy["name"]
    if (not isinstance(name, str) or not 1 <= len(name) <= 64
            or not all(c.isascii() and (c.isalnum() or c in "-.") for c in name)):
        raise SynthesisError("Invalid narrator policy name")
    positive_int(policy["revision"], "revision", 10_000)
    if exact(policy["voice"], {"mode", "reference"}, "voice") != {"mode": "voice_clone", "reference": "b1"}:
        raise SynthesisError("Narrator policies must use the B1 voice clone")
    checked_precision(policy["precision"], "precision")
    presentation = component(policy, "presentation", ())
    segmentation = component(policy, "segmentation", ("max_audio_s", "letters_per_s", "structured_letters_per_s",
                                                       "structured_group"))
    finite(segmentation["max_audio_s"], "generation cap", 10, 120)
    finite(segmentation["letters_per_s"], "speaking rate", 2, 30)
    finite(segmentation["structured_letters_per_s"], "structured speaking rate", 2, 30)
    positive_int(segmentation["structured_group"], "entry group", 16)
    component(policy, "classification", ())
    classes = exact(policy["generation"], CONTENT_CLASSES, "content classes")
    for row in classes.values():
        exact(row, GENERATION_KEYS, "generation")
        finite(row["temperature"], "temperature", 0, 2)
        positive_int(row["top_k"], "top-k", 1000)
        finite(row["top_p"], "top-p", 0.01, 1)
        finite(row["repetition_penalty"], "repetition penalty", 1, 2)
        positive_int(row["max_tokens"], "token limit", 1500)
        finite(row["cfg_scale"], "guidance", 0, 10)
    seeds = component(policy, "seeds", ("base", "stride", "max_attempts"))
    if type(seeds["base"]) is not int or not 0 <= seeds["base"] < 2 ** 31:
        raise SynthesisError("Invalid narrator policy seed")
    positive_int(seeds["stride"], "seed stride", 1 << 20)
    positive_int(seeds["max_attempts"], "attempt bound", MAX_ATTEMPTS)
    decode = component(policy, "decode", ("chunk_frames", "left_context_frames"))
    positive_int(decode["chunk_frames"], "decode chunk", 4096)
    positive_int(decode["left_context_frames"], "decode context", decode["chunk_frames"] - 1)
    limited = isinstance(policy["runtime"], dict) and "max_positions" in policy["runtime"]
    runtime = exact(policy["runtime"], {"mlx_cache_limit_bytes", "compile", *(("max_positions",) if limited else ())},
                    "runtime")
    if limited:
        positive_int(runtime["max_positions"], "sequence limit", BREEZE_POSITIONS)
    if runtime["compile"] is not False:
        raise SynthesisError("Compiled generation is not qualified")
    positive_int(runtime["mlx_cache_limit_bytes"], "cache limit", 8 << 30)
    named = policy["verification"].get("name") if isinstance(policy["verification"], dict) else None
    verification = component(policy, "verification",
                             VERIFICATION_KEYS + {"risk-v2": ("edges",), "risk-v3": ("content",)}.get(named, ()))
    if presentation["name"] != "pause-v1" and (segmentation["name"] != "sentence-cap-v2" or named == "risk-v1"):
        raise SynthesisError("Spoken presentation requires sentence-cap-v2 and risk-v2 or risk-v3")
    if named == "risk-v3":
        if presentation["name"] == "pause-v1":
            raise SynthesisError("risk-v3 requires a spoken presentation")
        content = exact(verification["content"], CONTENT_KEYS, "content checks")
        finite(content["context_s"], "corroboration context", 0, 30)
        finite(content["pad_s"], "corroboration padding", 0.1, 5)
    if named == "risk-v2":
        edges = verification["edges"]
        if not isinstance(edges, dict) or set(edges) not in (set(EDGE_KEYS), set(WORD_REVIEW_EDGE_KEYS)):
            raise SynthesisError("Invalid narrator policy edge checks")
        for key in ("opening_deletions", "closing_deletions", "inside_opening_edits"):
            positive_int(edges[key], "edge threshold", 16)
        if "word_review_deletions" in edges:
            positive_int(edges["word_review_deletions"], "edge review threshold",
                         min(edges["opening_deletions"], edges["closing_deletions"]) - 1)
        finite(edges["context_s"], "corroboration context", 0, 30)
        finite(edges["pad_s"], "corroboration padding", 0.1, 5)
    if (verification["engine"] != "mlx-whisper" or not isinstance(verification["model"], str)
            or not verification["model"] or verification["prose"] != "structural"
            or verification["structured"] != "strict"):
        raise SynthesisError("Unsupported narrator verification policy")
    positive_int(verification["max_run_words"], "repetition run", 32)
    finite(verification["max_silence_s"], "silence limit", 0.5, 30)
    low = finite(verification["min_duration_ratio"], "duration floor", 0, 1)
    if finite(verification["max_duration_ratio"], "duration ceiling", 1.5, 10) <= low:
        raise SynthesisError("Invalid narrator policy duration guard")
    fallback = policy["fallback"]
    if isinstance(fallback, dict) and fallback.get("name") == "review-only-v1":
        exact(fallback, {"name"}, "fallback")
    else:
        fallback = component(policy, "fallback", ("precision", "classes"))
        checked_precision(fallback["precision"], "fallback precision")
        if (fallback["precision"] == policy["precision"] or not isinstance(fallback["classes"], list)
                or not fallback["classes"] or len(set(fallback["classes"])) != len(fallback["classes"])
                or not set(fallback["classes"]) <= set(CONTENT_CLASSES)):
            raise SynthesisError("Invalid narrator policy fallback")
    return policy


def policy_identity(policy):
    try:
        return sha(canonical(checked_policy(policy)))
    except QualificationError:
        raise SynthesisError("Narrator policy is not canonical JSON") from None


def policy_key(policy):
    return f'{policy["name"]}-r{policy["revision"]}'


def registered(key):
    if key not in REGISTRY:
        raise SynthesisError("Unknown narrator policy: " + str(key))
    policy = copy.deepcopy(REGISTRY[key])
    if policy_key(checked_policy(policy)) != key:
        raise SynthesisError("Narrator policy registry key mismatch")
    return policy


def missing_components(policy, implemented=None):
    implemented = IMPLEMENTED if implemented is None else implemented
    checked_policy(policy)
    return sorted(f"{key}:{policy[key]['name']}" for key in COMPONENTS
                  if policy[key]["name"] not in implemented.get(key, ()))


def require_runnable(policy, implemented=None):
    missing = missing_components(policy, implemented)
    if missing:
        raise SynthesisError(f"Narrator policy {policy_key(policy)} needs components this build "
                             "does not provide: " + ", ".join(missing))
    return policy


def attempt_seed(policy, attempt):
    seeds = policy["seeds"]
    if type(attempt) is not int or not 0 <= attempt < seeds["max_attempts"]:
        raise SynthesisError("Attempt outside the policy retry bound")
    return (seeds["base"] + attempt * seeds["stride"]) % 2 ** 31


MAX_REGENERATION_ROUNDS = 3


def round_size(policy, content_class):
    if content_class not in CONTENT_CLASSES:
        raise SynthesisError("Unknown content class")
    fallback = policy["fallback"]
    fallback_classes = fallback.get("classes", []) if fallback["name"] != "review-only-v1" else []
    return policy["seeds"]["max_attempts"] * (2 if content_class in fallback_classes else 1)


def route(policy, content_class, attempt, rounds=0):
    size = round_size(policy, content_class)
    if type(rounds) is not int or not 0 <= rounds <= MAX_REGENERATION_ROUNDS:
        raise SynthesisError("Invalid regeneration round count")
    if type(attempt) is not int or not 0 <= attempt < size * (rounds + 1):
        return None
    bound = policy["seeds"]["max_attempts"]
    fallback = policy["fallback"]
    current, position = divmod(attempt, size)
    primary = position < bound
    seeds = policy["seeds"]
    seed = (seeds["base"] + (position % bound + current * bound) * seeds["stride"]) % 2 ** 31
    return {"attempt": attempt, "route": "primary" if primary else "fallback",
            "precision": policy["precision"] if primary else fallback["precision"],
            "seed": seed, "generation": policy["generation"][content_class], "content_class": content_class}
