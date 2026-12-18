"""Conservative independent sentence boundary evidence from words and retained PCM."""


from transcriber.narrator_fidelity import normalized_words
from transcriber.narrator_planner import sentence_starts
from transcriber.narrator_synthesis import SAMPLE_RATE, SynthesisError, audio_info
from .audiobook import read_wav
from .narrator_word_evidence import finite_real

POLICY = "unique-local-anchors-pause-v1"
ANCHOR_WORDS = 3
MIN_PROBABILITY = 0.60
WINDOW_FRAMES = SAMPLE_RATE // 50
MIN_PAUSE_WINDOWS = 6
QUIET_RMS = 184
SEARCH_FRAMES = int(SAMPLE_RATE * .65)
MAX_ANCHOR_GAP = 2 * SAMPLE_RATE
MAX_WORDS = 2000


def settings():
    return {"policy": POLICY, "anchor_words_each_side": ANCHOR_WORDS,
            "minimum_probability": MIN_PROBABILITY, "window_frames": WINDOW_FRAMES,
            "minimum_pause_windows": MIN_PAUSE_WINDOWS, "quiet_rms_pcm16": QUIET_RMS,
            "search_frames": SEARCH_FRAMES, "max_anchor_gap_frames": MAX_ANCHOR_GAP}


def occurrences(tokens, pattern):
    width = len(pattern)
    return [i for i in range(len(tokens) - width + 1) if tokens[i:i + width] == pattern]


def word_evidence(words, duration):
    if not isinstance(words, list) or len(words) > MAX_WORDS:
        raise SynthesisError("Invalid bounded word evidence")
    tokens, timings = [], []
    for word in words:
        if not isinstance(word, dict) or not isinstance(word.get("text"), str):
            raise SynthesisError("Invalid word evidence")
        normalized = normalized_words(word["text"])
        a, b, p = (finite_real(word.get(key)) for key in ("start_s", "end_s", "probability"))
        valid = all(v is not None for v in (a, b, p))
        timing = None
        if valid and 0 <= a < b <= duration / SAMPLE_RATE and MIN_PROBABILITY <= p <= 1:
            timing = (round(a * SAMPLE_RATE), round(b * SAMPLE_RATE))
            if timing[0] >= timing[1]:
                timing = None
        for token in normalized:
            tokens.append(token)
            timings.append(timing if len(normalized) == 1 else None)
        if len(tokens) > MAX_WORDS:
            raise SynthesisError("Normalized word evidence exceeds limit")
    return tokens, timings


def quiet_pauses(raw):
    pcm = read_wav(raw)
    quiet = []
    start = None
    for offset in range(0, len(pcm) - WINDOW_FRAMES + 1, WINDOW_FRAMES):
        block = pcm[offset:offset + WINDOW_FRAMES]
        is_quiet = sum(x * x for x in block) <= WINDOW_FRAMES * QUIET_RMS ** 2
        if is_quiet and start is None:
            start = offset
        elif not is_quiet and start is not None:
            if start > 0 and offset - start >= MIN_PAUSE_WINDOWS * WINDOW_FRAMES:
                quiet.append((start, offset))
            start = None
    return quiet


def measure_boundaries(row, words, raw):
    text = row["source_text"]
    cuts = [0, *sorted(sentence_starts(text)), len(text)]
    groups = [normalized_words(text[a:b]) for a, b in zip(cuts, cuts[1:])]
    expected = [token for group in groups for token in group]
    duration = row["untrimmed_end_frame"] - row["untrimmed_start_frame"]
    if audio_info(raw)["frames"] != duration:
        raise SynthesisError("Pause evidence does not match retained piece length")
    if len(expected) > MAX_WORDS or not all(groups):
        return None, "unsupported_source_spans", []
    actual, timings = word_evidence(words, duration)
    pauses = quiet_pauses(raw)
    evidence = []
    position = 0
    origin = row["untrimmed_start_frame"]
    for index, group in enumerate(groups[:-1]):
        position += len(group)
        boundary = cuts[index + 1]
        entry = {"source_offset": boundary, "state": "withheld", "reason": "insufficient_anchor"}
        evidence.append(entry)
        if len(group) < ANCHOR_WORDS or len(groups[index + 1]) < ANCHOR_WORDS:
            continue
        pattern = expected[position - ANCHOR_WORDS:position + ANCHOR_WORDS]
        hits = occurrences(actual, pattern)
        if occurrences(expected, pattern) != [position - ANCHOR_WORDS] or len(hits) != 1:
            entry["reason"] = "nonunique_or_missing_anchor"
            continue
        match = hits[0]
        times = timings[match:match + 2 * ANCHOR_WORDS]
        if any(value is None for value in times) or any(
                left[1] > right[0] for left, right in zip(times, times[1:])):
            entry["reason"] = "uncertain_anchor_timing"
            continue
        left, right = times[ANCHOR_WORDS - 1][1], times[ANCHOR_WORDS][0]
        if right - left > MAX_ANCHOR_GAP:
            entry["reason"] = "anchor_gap_too_large"
            continue
        center = (left + right) // 2
        low = max(center - SEARCH_FRAMES, times[0][0], row["start_frame"] - origin)
        high = min(center + SEARCH_FRAMES, times[-1][1], row["end_frame"] - origin)
        choices = [(a, b) for a, b in pauses if low <= (a + b) // 2 <= high
                   and a >= times[0][0] and b <= times[-1][1]]
        entry.update(anchor_end_frame=origin + left, anchor_start_frame=origin + right,
                     observed_word_index=match + ANCHOR_WORDS, pause_count=len(choices))
        if len(choices) != 1:
            entry["reason"] = "missing_or_ambiguous_pause"
            continue
        a, b = choices[0]
        cut = origin + (a + b) // 2
        if not row["start_frame"] < cut < row["end_frame"]:
            entry["reason"] = "cut_outside_piece"
            continue
        entry.update(state="accepted", reason=None, cut_frame=cut,
                     pause_start_frame=origin + a, pause_end_frame=origin + b)
    accepted = [entry for entry in evidence if entry["state"] == "accepted"]
    conflicting = set()
    for i, left in enumerate(accepted):
        for right in accepted[i + 1:]:
            if (left["cut_frame"] >= right["cut_frame"]
                    or left["observed_word_index"] >= right["observed_word_index"]
                    or left["pause_end_frame"] > right["pause_start_frame"]):
                conflicting.update((left["source_offset"], right["source_offset"]))
    for entry in accepted:
        if entry["source_offset"] in conflicting:
            entry.update(state="withheld", reason="conflicting_boundary")
    accepted = [entry for entry in accepted if entry["state"] == "accepted"]
    if not accepted:
        return None, "no_qualified_boundary", evidence
    source_cuts = [0, *[entry["source_offset"] for entry in accepted], len(text)]
    frame_cuts = [row["start_frame"], *[entry["cut_frame"] for entry in accepted], row["end_frame"]]
    cues = [{"sentence_index": index, "text": text[a:b],
             "source_start_char": row["source_start_char"] + a,
             "source_end_char": row["source_start_char"] + b,
             "start_frame": frame_cuts[index], "end_frame": frame_cuts[index + 1]}
            for index, (a, b) in enumerate(zip(source_cuts, source_cuts[1:]))]
    if "".join(cue["text"] for cue in cues) != text or any(
            not cue["text"].strip() or cue["end_frame"] <= cue["start_frame"] for cue in cues):
        raise SynthesisError("Refined boundaries do not preserve the source piece")
    return cues, None, evidence
