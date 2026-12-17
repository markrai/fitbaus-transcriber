"""Source-text provenance and sample ranges captured during mastering."""

from transcriber.narrator_synthesis import SAMPLE_RATE, SynthesisError, canonical, is_digest, seal, sha
from .audiobook import CHAPTER_PAUSE_S, MAX_FFMPEG_BYTES

SCHEMA = "fitbaus.narrator-source-timeline/v1"
TIMELINE_NAME = "source-timeline.json"
MAX_TIMELINE_BYTES = 64 * 1024 * 1024
MAX_SEGMENTS = 100000
PAUSE_FRAMES = int(CHAPTER_PAUSE_S * SAMPLE_RATE)


def segment_range(segment, start, frames, audio_digest):
    if (type(start) is not int or start < 0 or type(frames) is not int or frames <= 0
            or frames > SAMPLE_RATE * 120 or not is_digest(audio_digest)):
        raise SynthesisError("Invalid narration timeline sample range")
    text = segment["text"]
    if not isinstance(text, str) or not text or sha(text.encode("utf-8")) != segment["text_sha256"]:
        raise SynthesisError("Narration timeline source text changed")
    return {"segment_index": segment["index"], "section_index": segment["section_index"],
            "source_start_char": segment["start_char"], "source_end_char": segment["end_char"],
            "source_text": text, "source_text_sha256": segment["text_sha256"],
            "checkpoint_audio_sha256": audio_digest, "start_frame": start, "end_frame": start + frames}


def build_timeline(plan, book, ranges):
    if (not isinstance(plan, dict) or not is_digest(plan.get("plan_sha256"))
            or seal({k: v for k, v in plan.items() if k != "plan_sha256"}, "plan_sha256") != plan
            or not is_digest(plan.get("source_sha256")) or book["plan_sha256"] != plan["plan_sha256"]
            or not all(is_digest(book.get(k)) for k in ("job_id", "book_id", "m4b_sha256"))):
        raise SynthesisError("Invalid narration timeline identity")
    segments = plan["segments"]
    if not 0 < len(segments) == len(ranges) == plan["segment_count"] <= MAX_SEGMENTS:
        raise SynthesisError("Narration timeline does not cover every planned segment")
    if book["chapter_pause_s"] != CHAPTER_PAUSE_S:
        raise SynthesisError("Narration timeline chapter pause changed")
    cursor, previous = 0, None
    chapters = []
    for index, (segment, row) in enumerate(zip(segments, ranges)):
        section = segment["section_index"]
        if previous is not None and section != previous:
            if section <= previous:
                raise SynthesisError("Narration timeline section order changed")
            chapters[-1][1] = cursor
            cursor += PAUSE_FRAMES
        if previous != section:
            chapters.append([cursor, None])
        if (segment["index"] != index or row != segment_range(
                segment, cursor, row["end_frame"] - row["start_frame"], row["checkpoint_audio_sha256"])):
            raise SynthesisError("Narration timeline segment range or identity changed")
        cursor = row["end_frame"]
        previous = section
    chapters[-1][1] = cursor
    if (cursor * 2 + 44 >= MAX_FFMPEG_BYTES or round(cursor / SAMPLE_RATE, 3) != book["seconds"]
            or len(chapters) != len(book["chapters"])
            or any(round(start / SAMPLE_RATE, 3) != chapter["start_s"]
                   or round(end / SAMPLE_RATE, 3) != chapter["end_s"]
                   for (start, end), chapter in zip(chapters, book["chapters"]))):
        raise SynthesisError("Narration timeline does not match the mastered program")
    return seal({"schema": SCHEMA, "job_id": book["job_id"], "book_id": book["book_id"],
                 "plan_sha256": plan["plan_sha256"], "source_sha256": plan["source_sha256"],
                 "planner": plan["policy"], "m4b_sha256": book["m4b_sha256"],
                 "m4b_bytes": book["m4b_bytes"], "sample_rate": SAMPLE_RATE,
                 "program_frames": cursor, "chapter_pause_frames": PAUSE_FRAMES,
                 "timing_basis": "pre-encode-pcm-samples", "text_basis": "intended-source-text",
                 "playback_qualified": False, "segments": ranges}, "timeline_sha256")


def timeline_bytes(plan, book, ranges):
    raw = canonical(build_timeline(plan, book, ranges))
    if len(raw) > MAX_TIMELINE_BYTES:
        raise SynthesisError("Narration timeline exceeds its size limit")
    return raw
