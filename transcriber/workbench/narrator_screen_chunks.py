"""Deterministic, provisional screen-chunk timing from accepted source pieces."""

import re

from transcriber.narrator_planner import sentence_starts
from transcriber.narrator_synthesis import SAMPLE_RATE, SynthesisError, audio_info, canonical
from .narrator_pause_timing import quiet_pauses, WINDOW_FRAMES, MIN_PAUSE_WINDOWS, QUIET_RMS

LEGACY_POLICY = "screen-chunks-pause-candidate-v1"
PUNCTUATION_POLICY = "screen-chunks-pause-candidate-v2"
POLICY = "screen-chunks-pause-candidate-v3"
TARGET_CHARS = 140
MIN_FRAGMENT = 24
MIN_CUE_FRAMES = SAMPLE_RATE
SEARCH_FRAMES = SAMPLE_RATE * 3 // 2
AMBIGUITY_FRAMES = SAMPLE_RATE // 5
MAX_PAUSES = 1000
MAX_CHARS = 1200


def settings(policy=POLICY):
    if policy not in (LEGACY_POLICY, PUNCTUATION_POLICY, POLICY):
        raise SynthesisError("Unsupported source chunk policy")
    return {"policy": policy, "target_chars": TARGET_CHARS, "min_fragment": MIN_FRAGMENT,
            "min_cue_frames": MIN_CUE_FRAMES, "search_frames": SEARCH_FRAMES,
            "ambiguity_frames": AMBIGUITY_FRAMES, "window_frames": WINDOW_FRAMES,
            "min_pause_windows": MIN_PAUSE_WINDOWS, "quiet_rms_pcm16": QUIET_RMS}


def boundaries(text, *, policy=POLICY):
    settings(policy)
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_CHARS:
        raise SynthesisError("Invalid source chunk text")
    natural = sorted(p for p in sentence_starts(text) if 0 < p < len(text)
                     and text[:p].strip() and text[p:].strip())
    points = set(natural)
    for a, b in zip([0, *natural], [*natural, len(text)]):
        start = a
        while b - start > TARGET_CHARS:
            low = start + MIN_FRAGMENT
            high = min(start + TARGET_CHARS, b - MIN_FRAGMENT)
            if high < low:
                break
            fragment = text[start:b]
            clauses = [start + m.end() for m in re.finditer(r"[,;:\u2013\u2014]\s+", fragment)]
            options = [p for p in clauses if low <= p <= high]
            if not options and policy == LEGACY_POLICY:
                options = [start + m.end() for m in re.finditer(r"\s+", fragment)
                           if low <= start + m.end() <= high]
            if options:
                cut = max(options)
            elif policy == POLICY:
                later = [p for p in clauses if high < p <= b - MIN_FRAGMENT]
                if not later:
                    break
                cut = min(later)
            else:
                break
            if not text[start:cut].strip() or not text[cut:b].strip():
                break
            points.add(cut)
            start = cut
    return sorted(points)


def estimates(row, offsets):
    text = row["source_text"]
    weights = [0]
    for char in text:
        weights.append(weights[-1] + (1 if char.isspace() else 8 if char in ".!?" else
                                      4 if char in ",;:" else 3))
    start, end = row["start_frame"], row["end_frame"]
    return [start + (end - start) * weights[p] // weights[-1] for p in offsets]


def checked_pauses(row, pauses):
    if not isinstance(pauses, list) or len(pauses) > MAX_PAUSES:
        raise SynthesisError("Invalid source pause inventory")
    origin, limit = row["untrimmed_start_frame"], row["untrimmed_end_frame"]
    previous = origin
    for pause in pauses:
        if (not isinstance(pause, list) or len(pause) != 2
                or any(type(v) is not int for v in pause)):
            raise SynthesisError("Invalid source pause")
        a, b = pause
        if (not origin < a < b < limit or a < previous
                or (a - origin) % WINDOW_FRAMES or (b - origin) % WINDOW_FRAMES
                or b - a < MIN_PAUSE_WINDOWS * WINDOW_FRAMES):
            raise SynthesisError("Pause outside accepted piece or frozen policy")
        previous = b


def cuts_for(row, pauses, *, policy=POLICY):
    checked_pauses(row, pauses)
    offsets = boundaries(row["source_text"], policy=policy)
    predicted = estimates(row, offsets)
    start, end = row["start_frame"], row["end_frame"]
    mids = [(a + b) // 2 for a, b in pauses]
    cuts = []
    last = start
    for i, (offset, estimate) in enumerate(zip(offsets, predicted)):
        choices = sorted((abs(mid - estimate), j) for j, mid in enumerate(mids)
                         if abs(mid - estimate) <= SEARCH_FRAMES
                         and last + MIN_CUE_FRAMES <= mid <= end - MIN_CUE_FRAMES)
        if not choices:
            continue
        distance, index = choices[0]
        if len(choices) > 1 and choices[1][0] - distance < AMBIGUITY_FRAMES:
            continue
        mid = mids[index]
        if any(abs(mid - other) <= distance + AMBIGUITY_FRAMES
               for k, other in enumerate(predicted) if k != i):
            continue
        if not row["source_text"][cuts[-1]["source_offset"] if cuts else 0:offset].strip():
            continue
        cuts.append({"source_offset": offset, "cut_frame": mid, "pause_index": index})
        last = mid
    return cuts


def measure(row, raw, *, policy=POLICY):
    info = audio_info(raw)
    if (info["audio_sha256"] != row["audio_sha256"]
            or info["frames"] != row["untrimmed_end_frame"] - row["untrimmed_start_frame"]):
        raise SynthesisError("Source chunk audio differs from accepted piece")
    origin = row["untrimmed_start_frame"]
    pauses = [[origin + a, origin + b] for a, b in quiet_pauses(raw)] if boundaries(row["source_text"], policy=policy) else []
    if len(pauses) > MAX_PAUSES:
        pauses = []
    return {"segment_index": row["segment_index"], "piece_index": row["piece_index"],
            "source_text_sha256": row["source_text_sha256"], "audio_sha256": row["audio_sha256"],
            "pauses": pauses, "cuts": cuts_for(row, pauses, policy=policy)}


def ranges_for(row, evidence, *, policy=POLICY):
    expected = {"segment_index": row["segment_index"], "piece_index": row["piece_index"],
                "source_text_sha256": row["source_text_sha256"], "audio_sha256": row["audio_sha256"]}
    if (not isinstance(evidence, dict) or set(evidence) != {*expected, "pauses", "cuts"}
            or any(type(evidence[k]) is not type(v) or evidence[k] != v for k, v in expected.items())):
        raise SynthesisError("Source chunk evidence identity mismatch")
    cuts = cuts_for(row, evidence["pauses"], policy=policy)
    if canonical(evidence["cuts"]) != canonical(cuts):
        raise SynthesisError("Source chunk cuts do not reproduce frozen policy")
    offsets = [0, *(c["source_offset"] for c in cuts), len(row["source_text"])]
    times = [row["start_frame"], *(c["cut_frame"] for c in cuts), row["end_frame"]]
    result = []
    for i, (a, b) in enumerate(zip(offsets, offsets[1:])):
        text = row["source_text"][a:b]
        if not text.strip() or times[i] >= times[i + 1]:
            raise SynthesisError("Invalid reconstructed source chunk")
        result.append({"segment_index": row["segment_index"], "piece_index": row["piece_index"],
                       "source_text": text, "start_frame": times[i], "end_frame": times[i + 1]})
    return result
