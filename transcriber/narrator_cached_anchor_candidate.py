"""Revision-bound reuse of retained speech segments for private source chunk candidates."""

from bisect import bisect_left
import re
import unicodedata

from .contract import AudioIdentity, Cue, TranscriptWindow, MAX_WINDOW_MS
from .narrator_synthesis import SAMPLE_RATE, SynthesisError, canonical, seal, sha
from .workbench import narrator_screen_candidate as screen
from .workbench.narrator_screen_chunks import (
    boundaries, cuts_for, estimates, MIN_CUE_FRAMES, AMBIGUITY_FRAMES, POLICY as ACOUSTIC_POLICY,
)
from .workbench.narrator_timing import PIECE_SCHEMA, candidate_windows, milliseconds
from .workbench.narrator_timeline import MAX_TIMELINE_BYTES

SCHEMA = "fitbaus.narrator-source-window-candidate/v6"
GRANULARITY = "speech-anchored-screen-chunk"
POLICY = "cached-segment-pause-candidate-v1"
MAX_WINDOWS = 1200
MAX_ANCHOR_CUES = 100000
ANCHOR_RADIUS = SAMPLE_RATE * 65 // 100
MAX_DISAGREEMENT = SAMPLE_RATE
MAX_SHIFT = SAMPLE_RATE * 3
MIN_WORDS = 3


def settings(acoustic_policy=ACOUSTIC_POLICY):
    return {"policy": POLICY, "acoustic_policy": screen.settings(acoustic_policy),
            "anchor_radius_frames": ANCHOR_RADIUS, "max_disagreement_frames": MAX_DISAGREEMENT,
            "max_shift_frames": MAX_SHIFT, "minimum_exact_words": MIN_WORDS}


def words(text):
    text = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    return re.findall(r"[^\W_]+(?:'[^\W_]+)*", text, flags=re.UNICODE)


def checked_inventory(evidence, manifest):
    if (not isinstance(evidence, dict) or set(evidence) != {"manifest", "profile", "windows"}
            or evidence["manifest"] != manifest):
        raise SynthesisError("Cached speech evidence belongs to a different audio revision")
    identity = AudioIdentity(manifest["source_id"], manifest["item_id"], manifest["audio_revision"])
    duration = manifest["duration_ms"]
    profile = evidence["profile"]
    if not isinstance(profile, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", profile):
        raise SynthesisError("Invalid cached speech profile")
    windows = evidence["windows"]
    if not isinstance(windows, list) or len(windows) > MAX_WINDOWS:
        raise SynthesisError("Cached speech window limit")
    previous = 0
    cues = []
    for entry in windows:
        if not isinstance(entry, dict) or set(entry) != {"job_id", "result"}:
            raise SynthesisError("Invalid cached speech window")
        value = entry["result"]
        start, end = value["coverage"]["start_ms"], value["coverage"]["end_ms"]
        if (type(start) is not int or type(end) is not int or start < previous
                or start % MAX_WINDOW_MS or end != min(start + MAX_WINDOW_MS, duration) or end <= start):
            raise SynthesisError("Invalid cached speech coverage")
        expected_id = sha(canonical(["fitbaus-job-v1", identity.source_id, identity.item_id,
                                      identity.audio_revision, start, end, profile]))
        if expected_id != entry["job_id"]:
            raise SynthesisError("Cached speech job identity mismatch")
        window = TranscriptWindow(identity, start, end, tuple(
            Cue(c["start_ms"], c["end_ms"], c["text"]) for c in value["cues"]))
        if window.to_json() != value:
            raise SynthesisError("Cached speech window differs from contract")
        for cue in window.cues:
            cues.append((cue.start_ms * 24, cue.end_ms * 24, cue.text))
            if len(cues) > MAX_ANCHOR_CUES:
                raise SynthesisError("Cached speech cue limit")
        previous = end
    return cues


def unique_span(tokens, observed):
    if len(observed) < MIN_WORDS or len(observed) > len(tokens):
        return None
    hits = [i for i in range(len(tokens) - len(observed) + 1)
            if tokens[i:i + len(observed)] == observed]
    return hits[0] if len(hits) == 1 else None


def anchored_cuts(row, acoustic, cues, *, policy=ACOUSTIC_POLICY):
    text = row["source_text"]
    offsets = boundaries(text, policy=policy)
    predicted = dict(zip(offsets, estimates(row, offsets)))
    baseline = {c["source_offset"]: c for c in cuts_for(row, acoustic["pauses"], policy=policy)}
    if not offsets or not cues:
        return list(baseline.values())
    tokens = words(text)
    positions = {offset: len(words(text[:offset])) for offset in offsets}
    anchors = {offset: [] for offset in offsets}
    start, end = row["start_frame"], row["end_frame"]
    for a, b, heard in cues:
        if not row["untrimmed_start_frame"] <= a < b <= row["untrimmed_end_frame"]:
            continue
        observed = words(heard)
        match = unique_span(tokens, observed)
        if match is None:
            continue
        for offset, position in positions.items():
            if position == match and abs(a - predicted[offset]) <= MAX_SHIFT:
                anchors[offset].append(a)
            if position == match + len(observed) and abs(b - predicted[offset]) <= MAX_SHIFT:
                anchors[offset].append(b)
    result = []
    for offset in offsets:
        times = sorted(anchors[offset])
        if not times:
            if offset in baseline:
                result.append(baseline[offset])
            continue
        if times[-1] - times[0] > MAX_DISAGREEMENT:
            continue
        center = (times[0] + times[-1]) // 2
        choices = sorted((abs((a + b) // 2 - center), i, (a + b) // 2)
                         for i, (a, b) in enumerate(acoustic["pauses"])
                         if start + MIN_CUE_FRAMES <= (a + b) // 2 <= end - MIN_CUE_FRAMES
                         and all(a - ANCHOR_RADIUS <= t <= b + ANCHOR_RADIUS for t in times))
        if not choices or (len(choices) > 1 and choices[1][0] - choices[0][0] < AMBIGUITY_FRAMES):
            continue
        _, index, frame = choices[0]
        result.append({"source_offset": offset, "cut_frame": frame, "pause_index": index})
    split_offsets = [0, *(c["source_offset"] for c in result), len(text)]
    if (any(b - a < MIN_CUE_FRAMES for a, b in zip(
            [start, *(c["cut_frame"] for c in result)], [*(c["cut_frame"] for c in result), end]))
            or any(not text[a:b].strip() for a, b in zip(split_offsets, split_offsets[1:]))):
        return list(baseline.values())
    return result


def ranges_for(row, cuts):
    offsets = [0, *(c["source_offset"] for c in cuts), len(row["source_text"])]
    times = [row["start_frame"], *(c["cut_frame"] for c in cuts), row["end_frame"]]
    result = []
    for i, (a, b) in enumerate(zip(offsets, offsets[1:])):
        text = row["source_text"][a:b]
        if not text.strip() or times[i] >= times[i + 1]:
            raise SynthesisError("Invalid anchored source chunk")
        result.append({"segment_index": row["segment_index"], "piece_index": row["piece_index"],
                       "source_text": text, "start_frame": times[i], "end_frame": times[i + 1]})
    return result


def refined_ranges(acoustic, evidence, manifest):
    screen.validate(acoustic)
    policy = screen.candidate_policy(acoustic)
    cues = checked_inventory(evidence, manifest)
    starts = [c[0] for c in cues]
    result, changes = [], 0
    for row, measured in zip(acoustic["piece_ranges"], acoustic["screen_chunk_refinement"]["pieces"]):
        low = bisect_left(starts, row["untrimmed_start_frame"])
        high = bisect_left(starts, row["untrimmed_end_frame"])
        cuts = anchored_cuts(row, measured, cues[low:high], policy=policy)
        changes += int(cuts != measured["cuts"])
        result.extend(ranges_for(row, cuts))
        if len(result) > screen.MAX_PIECES:
            raise SynthesisError("Anchored chunk count exceeds limit")
    return result, changes


def make_candidate(acoustic, evidence, manifest):
    if acoustic.get("schema") != screen.SCHEMA:
        raise SynthesisError("Cached speech refinement requires an acoustic source candidate")
    if milliseconds(acoustic["timing"]["duration_frames"]) != manifest["duration_ms"]:
        raise SynthesisError("Cached speech duration mismatch")
    ranges, changes = refined_ranges(acoustic, evidence, manifest)
    result = seal({**{k: v for k, v in acoustic.items() if k != "candidate_sha256"},
                   "schema": SCHEMA, "timing_granularity": GRANULARITY,
                   "acoustic_candidate_sha256": acoustic["candidate_sha256"],
                   "speech_refinement": {"policy": settings(screen.candidate_policy(acoustic)), "evidence": evidence, "changed_pieces": changes},
                   "windows": candidate_windows({}, acoustic["timing"], ranges=ranges)}, "candidate_sha256")
    if len(canonical(result)) > MAX_TIMELINE_BYTES:
        raise SynthesisError("Anchored source candidate exceeds size limit")
    return result


def acoustic_base(candidate):
    base = {k: v for k, v in candidate.items() if k not in (
        "candidate_sha256", "base_candidate_sha256", "screen_chunk_refinement",
        "acoustic_candidate_sha256", "speech_refinement")}
    base.update(schema=PIECE_SCHEMA, timing_granularity="accepted-piece",
                windows=candidate_windows({}, candidate["timing"], ranges=candidate["piece_ranges"]))
    base = seal(base, "candidate_sha256")
    acoustic = screen.make_candidate(base, candidate["screen_chunk_refinement"]["pieces"],
                                     policy=screen.candidate_policy(candidate))
    if (acoustic["candidate_sha256"] != candidate["acoustic_candidate_sha256"]
            or base["candidate_sha256"] != candidate["base_candidate_sha256"]):
        raise SynthesisError("Anchored source base candidate changed")
    return acoustic


def validate(candidate, manifest):
    acoustic = acoustic_base(candidate)
    evidence = candidate["speech_refinement"]["evidence"]
    if canonical(make_candidate(acoustic, evidence, manifest)) != canonical(candidate):
        raise SynthesisError("Anchored source candidate does not reproduce cached evidence")
    return refined_ranges(acoustic, evidence, manifest)[0]


def provenance(candidate):
    refinement = candidate["speech_refinement"]
    evidence = refinement["evidence"]
    return {"base_candidate_sha256": candidate["base_candidate_sha256"],
            "acoustic_candidate_sha256": candidate["acoustic_candidate_sha256"],
            "policy": refinement["policy"], "speech_profile": evidence["profile"],
            "speech_evidence_sha256": sha(canonical(evidence)),
            "speech_windows": len(evidence["windows"]),
            "changed_pieces": refinement["changed_pieces"], "timing_qualified": False}
