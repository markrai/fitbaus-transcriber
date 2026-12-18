"""Versioned source-preserving refinement of verified narration candidates."""

from transcriber.narrator_synthesis import SynthesisError, canonical, is_digest, seal, SAMPLE_RATE, sha
from transcriber.narrator_planner import sentence_starts
from .narrator_timing import PIECE_SCHEMA, candidate_windows
from .narrator_timeline import MAX_TIMELINE_BYTES
from .narrator_pause_timing import settings, WINDOW_FRAMES, MIN_PAUSE_WINDOWS, SEARCH_FRAMES, MAX_ANCHOR_GAP

SCHEMA = "fitbaus.narrator-source-window-candidate/v4"
GRANULARITY = "pause-refined-piece"
MIN_CUE_FRAMES = 15 * SAMPLE_RATE
MAX_PIECES = 100000


def eligible(row):
    return (row["end_frame"] - row["start_frame"] > MIN_CUE_FRAMES
            and bool(sentence_starts(row["source_text"])))


def split_piece(row, cuts):
    text = row["source_text"]
    allowed = sentence_starts(text)
    source_offsets = [0]
    frame_offsets = [row["start_frame"]]
    previous_pause = row["untrimmed_start_frame"]
    previous_word = -1
    if not isinstance(cuts, list) or len(cuts) > len(allowed):
        raise SynthesisError("Invalid refined boundary inventory")
    for cut in cuts:
        if not isinstance(cut, dict) or set(cut) != {
                "source_offset", "cut_frame", "pause_start_frame", "pause_end_frame",
                "anchor_end_frame", "anchor_start_frame", "observed_word_index"}:
            raise SynthesisError("Invalid refined boundary evidence")
        if any(type(value) is not int for value in cut.values()):
            raise SynthesisError("Invalid refined boundary number")
        offset, frame = cut["source_offset"], cut["cut_frame"]
        a, b = cut["pause_start_frame"], cut["pause_end_frame"]
        left, right = cut["anchor_end_frame"], cut["anchor_start_frame"]
        origin = row["untrimmed_start_frame"]
        if (offset not in allowed or offset <= source_offsets[-1]
                or not frame_offsets[-1] < frame < row["end_frame"]
                or not origin < a < b < row["untrimmed_end_frame"]
                or a < previous_pause or (a - origin) % WINDOW_FRAMES or (b - origin) % WINDOW_FRAMES
                or b - a < MIN_PAUSE_WINDOWS * WINDOW_FRAMES or frame != (a + b) // 2
                or not origin <= left <= right <= row["untrimmed_end_frame"]
                or right - left > MAX_ANCHOR_GAP or abs(frame - (left + right) // 2) > SEARCH_FRAMES
                or cut["observed_word_index"] <= previous_word):
            raise SynthesisError("Refined cut disagrees with retained piece or frozen policy")
        source_offsets.append(offset)
        frame_offsets.append(frame)
        previous_pause, previous_word = b, cut["observed_word_index"]
    source_offsets.append(len(text))
    frame_offsets.append(row["end_frame"])
    result = []
    for i, (a, b) in enumerate(zip(source_offsets, source_offsets[1:])):
        part = text[a:b]
        if not part.strip():
            raise SynthesisError("Empty refined source span")
        result.append({"segment_index": row["segment_index"], "piece_index": row["piece_index"],
                       "source_text": part, "start_frame": frame_offsets[i], "end_frame": frame_offsets[i + 1]})
    return result


def refined_ranges(base, refinement):
    if (not isinstance(refinement, dict) or set(refinement) != {
            "policy", "model_sha256", "versions", "pieces"}
            or refinement["policy"] != settings() or not is_digest(refinement["model_sha256"])
            or not isinstance(refinement["versions"], dict)
            or refinement["versions"].get("faster-whisper") != "1.2.1"):
        raise SynthesisError("Invalid frozen refinement provenance")
    pieces = refinement["pieces"]
    ranges = base["piece_ranges"]
    if not isinstance(pieces, list) or len(pieces) > MAX_PIECES or len(ranges) > MAX_PIECES:
        raise SynthesisError("Refinement exceeds piece limit")
    expected = [row for row in ranges if eligible(row)]
    if len(pieces) != len(expected):
        raise SynthesisError("Incomplete eligible-piece refinement")
    by_key = {}
    for row, result in zip(expected, pieces):
        key = (row["segment_index"], row["piece_index"])
        if (not isinstance(result, dict) or set(result) != {
                "segment_index", "piece_index", "source_text_sha256", "probe_audio_sha256", "cuts"}
                or (result["segment_index"], result["piece_index"]) != key
                or result["source_text_sha256"] != row["source_text_sha256"]
                or not is_digest(result["probe_audio_sha256"]) or key in by_key):
            raise SynthesisError("Refinement piece identity mismatch")
        by_key[key] = result["cuts"]
    result = []
    for row in ranges:
        result.extend(split_piece(row, by_key.get((row["segment_index"], row["piece_index"]), [])))
    return result


def make_candidate(base, refinement):
    if (base.get("schema") != PIECE_SCHEMA or base.get("timing_granularity") != "accepted-piece"
            or seal({k: v for k, v in base.items() if k != "candidate_sha256"}, "candidate_sha256") != base):
        raise SynthesisError("Invalid base source candidate")
    ranges = refined_ranges(base, refinement)
    result = seal({**{k: v for k, v in base.items() if k != "candidate_sha256"},
                   "schema": SCHEMA, "timing_granularity": GRANULARITY,
                   "base_candidate_sha256": base["candidate_sha256"], "sentence_refinement": refinement,
                   "windows": candidate_windows({"segments": []}, base["timing"], ranges=ranges)},
                  "candidate_sha256")
    if len(canonical(result)) > MAX_TIMELINE_BYTES:
        raise SynthesisError("Refined source candidate exceeds size limit")
    return result


def validate_refined(candidate):
    base = {k: v for k, v in candidate.items() if k not in
            ("candidate_sha256", "base_candidate_sha256", "sentence_refinement")}
    base.update(schema=PIECE_SCHEMA, timing_granularity="accepted-piece",
                windows=candidate_windows({"segments": []}, candidate["timing"], ranges=candidate["piece_ranges"]))
    base = seal(base, "candidate_sha256")
    if candidate.get("base_candidate_sha256") != base["candidate_sha256"]:
        raise SynthesisError("Refined candidate base digest mismatch")
    if make_candidate(base, candidate["sentence_refinement"]) != candidate:
        raise SynthesisError("Refined windows do not reproduce the original source and frozen cuts")
    return refined_ranges(base, candidate["sentence_refinement"])


def provenance(candidate):
    refinement = candidate["sentence_refinement"]
    return {"base_candidate_sha256": candidate["base_candidate_sha256"],
            "policy": refinement["policy"], "model_sha256": refinement["model_sha256"],
            "versions": refinement["versions"], "attempted_pieces": len(refinement["pieces"]),
            "accepted_boundaries": sum(len(piece["cuts"]) for piece in refinement["pieces"])}
