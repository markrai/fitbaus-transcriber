"""Private versioned screen-chunk candidates, independent of narration contracts."""

from transcriber.narrator_synthesis import SynthesisError, canonical, seal
from .narrator_screen_chunks import POLICY, ranges_for, settings
from .narrator_timing import PIECE_SCHEMA, candidate_windows
from .narrator_timeline import MAX_TIMELINE_BYTES

SCHEMA = "fitbaus.narrator-source-window-candidate/v5"
GRANULARITY = "acoustic-screen-chunk"
MAX_PIECES = 100000


def refined_ranges(base, evidence, *, policy=POLICY):
    rows = base["piece_ranges"]
    if (not isinstance(rows, list) or not isinstance(evidence, list)
            or not 0 < len(rows) == len(evidence) <= MAX_PIECES):
        raise SynthesisError("Incomplete source chunk evidence")
    result = []
    for row, entry in zip(rows, evidence):
        result.extend(ranges_for(row, entry, policy=policy))
        if len(result) > MAX_PIECES:
            raise SynthesisError("Source chunk count exceeds limit")
    return result


def make_candidate(base, evidence, *, policy=POLICY):
    if (base.get("schema") != PIECE_SCHEMA or base.get("timing_granularity") != "accepted-piece"
            or base.get("publication_authorized") is not False or base.get("playback_qualified") is not False
            or seal({k: v for k, v in base.items() if k != "candidate_sha256"}, "candidate_sha256") != base):
        raise SynthesisError("Invalid base source chunk candidate")
    ranges = refined_ranges(base, evidence, policy=policy)
    result = seal({**{k: v for k, v in base.items() if k != "candidate_sha256"},
                   "schema": SCHEMA, "timing_granularity": GRANULARITY,
                   "base_candidate_sha256": base["candidate_sha256"],
                   "screen_chunk_refinement": {"policy": settings(policy), "pieces": evidence},
                   "windows": candidate_windows({}, base["timing"], ranges=ranges)}, "candidate_sha256")
    if len(canonical(result)) > MAX_TIMELINE_BYTES:
        raise SynthesisError("Screen chunk candidate exceeds size limit")
    return result


def candidate_policy(candidate):
    refinement = candidate["screen_chunk_refinement"]
    if (not isinstance(refinement, dict) or set(refinement) != {"policy", "pieces"}
            or not isinstance(refinement["policy"], dict)):
        raise SynthesisError("Unsupported source chunk policy")
    policy = refinement["policy"].get("policy")
    if canonical(refinement["policy"]) != canonical(settings(policy)):
        raise SynthesisError("Unsupported source chunk policy")
    return policy


def validate(candidate):
    policy = candidate_policy(candidate)
    refinement = candidate["screen_chunk_refinement"]
    base = {k: v for k, v in candidate.items() if k not in
            ("candidate_sha256", "base_candidate_sha256", "screen_chunk_refinement")}
    base.update(schema=PIECE_SCHEMA, timing_granularity="accepted-piece",
                windows=candidate_windows({}, candidate["timing"], ranges=candidate["piece_ranges"]))
    base = seal(base, "candidate_sha256")
    if candidate.get("base_candidate_sha256") != base["candidate_sha256"]:
        raise SynthesisError("Source chunk base candidate changed")
    if make_candidate(base, refinement["pieces"], policy=policy) != candidate:
        raise SynthesisError("Source chunk candidate differs from reproduced evidence")
    return refined_ranges(base, refinement["pieces"], policy=policy)


def provenance(candidate):
    refinement = candidate["screen_chunk_refinement"]
    return {"base_candidate_sha256": candidate["base_candidate_sha256"],
            "policy": refinement["policy"],
            "attempted_pieces": len(refinement["pieces"]),
            "accepted_boundaries": sum(len(row["cuts"]) for row in refinement["pieces"]),
            "timing_qualified": False}
