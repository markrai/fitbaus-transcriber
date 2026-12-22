"""Refine private source cues using committed synthesis-piece timing."""

from pathlib import Path

from transcriber.narrator_jobs import VERSIONED_JOB_SCHEMAS, read_attempt, verified_segment
from transcriber.narrator_synthesis import SAMPLE_RATE, SynthesisError, audio_info, canonical, sha
from transcriber.narrator_segmentation import join_wavs
from .audiobook import read_wav
from .narrator_alignment import safe_directory

EDGE_GUARD_FRAMES = SAMPLE_RATE // 10
MIN_TRIM_FRAMES = SAMPLE_RATE // 5


def zero_edges(raw):
    frames = read_wav(raw)
    first = next((i for i, value in enumerate(frames) if value != 0), None)
    if first is None:
        raise SynthesisError("Cannot refine an entirely silent narration piece")
    last = next(i for i, value in enumerate(reversed(frames)) if value != 0)
    return tuple(max(0, count - EDGE_GUARD_FRAMES) if count >= MIN_TRIM_FRAMES else 0
                 for count in (first, last))


def piece_ranges(segment, row, parts, *, screen_evidence=None):
    if not parts or sha(join_wavs([raw for _, _, raw in parts])[0]) != row["checkpoint_audio_sha256"]:
        raise SynthesisError("Retained piece audio does not reproduce the accepted checkpoint")
    cursor = row["start_frame"]
    position = 0
    ranges = []
    for index, (start, end, raw) in enumerate(parts):
        if (type(start) is not int or type(end) is not int or start != position
                or not start < end <= len(segment["text"])):
            raise SynthesisError("Retained piece text does not cover the source segment")
        text = segment["text"][start:end]
        if not text.strip():
            raise SynthesisError("Retained piece has no displayable source text")
        info = audio_info(raw)
        leading, trailing = zero_edges(raw)
        next_cursor = cursor + info["frames"]
        ranges.append({"segment_index": segment["index"], "piece_index": index,
                       "source_text": text, "source_text_sha256": sha(text.encode("utf-8")),
                       "source_start_char": segment["start_char"] + start,
                       "source_end_char": segment["start_char"] + end,
                       "audio_sha256": info["audio_sha256"],
                       "start_frame": cursor + leading, "end_frame": next_cursor - trailing,
                       "untrimmed_start_frame": cursor, "untrimmed_end_frame": next_cursor})
        if screen_evidence is not None:
            from .narrator_screen_chunks import measure
            screen_evidence.append(measure(ranges[-1], raw))
        cursor, position = next_cursor, end
    if position != len(segment["text"]) or cursor != row["end_frame"]:
        raise SynthesisError("Retained piece ranges do not match the accepted segment")
    return ranges


def collect_ranges(config, job, plan, timeline, *, screen_evidence=None):
    directory = Path(config["work_dir"]) / "narrator-research" / job["job_id"]
    safe_directory(directory)
    ranges = []
    for segment, row in zip(plan["segments"], timeline["segments"]):
        found = verified_segment(directory, job, segment)
        if found is None:
            raise SynthesisError("Missing accepted narration checkpoint")
        raw, marker = found
        if sha(raw) != row["checkpoint_audio_sha256"]:
            raise SynthesisError("Accepted checkpoint changed during cue refinement")
        if job["schema"] in VERSIONED_JOB_SCHEMAS:
            layout = marker["layout"]
            parts = []
            for piece, chosen in enumerate(marker["pieces"]):
                attempt = read_attempt(directory, job, segment, layout, piece, chosen["attempt"])
                if attempt is None or sha(canonical(attempt[0])) != chosen["record_sha256"]:
                    raise SynthesisError("Accepted piece evidence changed during cue refinement")
                span = layout["pieces"][piece]
                parts.append((span["start"], span["end"], attempt[1]))
        else:
            parts = [(0, len(segment["text"]), raw)]
        ranges.extend(piece_ranges(segment, row, parts, screen_evidence=screen_evidence))
    return ranges


def refinement_summary(ranges):
    if not ranges:
        raise SynthesisError("No retained cue ranges")
    durations = [row["end_frame"] - row["start_frame"] for row in ranges]
    return {"cue_count": len(ranges),
            "mean_cue_ms": round(sum(durations) * 1000 / (len(ranges) * SAMPLE_RATE), 3),
            "max_cue_ms": round(max(durations) * 1000 / SAMPLE_RATE, 3),
            "cues_over_15s": sum(frames > SAMPLE_RATE * 15 for frames in durations),
            "trimmed_frames": sum(row["untrimmed_end_frame"] - row["untrimmed_start_frame"]
                                  - row["end_frame"] + row["start_frame"] for row in ranges)}
