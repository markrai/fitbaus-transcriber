import argparse
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import wave

from .narrator_qualification import (
    QualificationError, canonical, is_digest, read_json, sha, validate_manifest, MAX_JSON_BYTES,
)
from .narrator_reference import NarratorError, verify_reference


REVIEW_SCHEMA = "fitbaus.narrator-source-review/v1"
PLAN_SCHEMA = "fitbaus.narrator-plan/v1"
PLAN_SCHEMA_V2 = "fitbaus.narrator-plan/v2"
PLAN_SCHEMA_V3 = "fitbaus.narrator-plan/v3"
JOB_SCHEMA = "fitbaus.narrator-research-job/v1"
CHECKPOINT_SCHEMA = "fitbaus.narrator-audio-checkpoint/v1"
POLICY = "exact-source-chunks-v1"
PLANNER_V2 = "sentence-chunks-v2"
PLANNER_NOTES = "sentence-notes-v1"
PLANNERS = (POLICY, PLANNER_V2, PLANNER_NOTES)
MAX_SEGMENT_CHARS = 800
MAX_SEGMENTS = 100000
MAX_REVIEW_BYTES = 4 * 1024 * 1024
MAX_AUDIO_BYTES = 8 * 1024 * 1024
MAX_JOB_AUDIO_BYTES = 64 * 1024 * 1024 * 1024
SAMPLE_RATE = 24000


class SynthesisError(ValueError):
    pass


def checked_source(source):
    if not isinstance(source, dict) or not is_digest(source.get("source_sha256")):
        raise SynthesisError("Invalid source manifest identity")
    if source.get("source_format") not in ("pdf", "epub"):
        raise SynthesisError("Unsupported source format")
    try:
        validate_manifest(source, {"source_sha256": source["source_sha256"],
                                   "source_format": source["source_format"], "sections": []})
    except QualificationError:
        raise SynthesisError("Source manifest failed integrity validation") from None


def seal(value, key):
    return {**value, key: sha(canonical(value))}


def chunks(text):
    start = 0
    while start < len(text):
        end = min(start + MAX_SEGMENT_CHARS, len(text))
        if end < len(text):
            window = text[start:end]
            preferred = list(re.finditer(r"(?:[.!?][\"'”’)]*\s+|\n\n+)", window))
            if preferred and preferred[-1].end() >= MAX_SEGMENT_CHARS // 2:
                end = start + preferred[-1].end()
            elif not (text[end - 1].isspace() or text[end].isspace()):
                matches = list(re.finditer(r"\s+", window))
                if not matches:
                    raise SynthesisError("Source contains a token longer than the segment limit")
                end = start + matches[-1].end()
        part = text[start:end]
        if not part.strip():
            raise SynthesisError("Source contains an unsupported whitespace-only segment")
        yield start, end, part
        start = end


def review_template(source):
    checked_source(source)
    return {
        "schema": REVIEW_SCHEMA,
        "source_manifest_sha256": source["manifest_sha256"],
        "sections": [
            {"index": row["index"], "text_sha256": row["text_sha256"],
             "findings": row["findings"], "decision": "pending", "reason": ""}
            for row in source["sections"]
        ],
    }


def planned_segments(text, planner):
    if planner == POLICY:
        for start, end, part in chunks(text):
            yield start, end, part, None
        return
    from .narrator_planner import plan_section
    for start, end, kind in plan_section(text):
        yield start, end, text[start:end], kind


def create_plan(source, review, planner=POLICY):
    if planner not in PLANNERS:
        raise SynthesisError("Unknown narration planner")
    expected = review_template(source)
    if (not isinstance(review, dict) or set(review) != set(expected)
            or review.get("schema") != REVIEW_SCHEMA
            or review.get("source_manifest_sha256") != expected["source_manifest_sha256"]
            or not isinstance(review.get("sections"), list)
            or len(review["sections"]) != len(expected["sections"])):
        raise SynthesisError("Review must cover this exact source manifest")
    segments = []
    omitted = []
    for row, label, template in zip(source["sections"], review["sections"], expected["sections"]):
        if (not isinstance(label, dict) or set(label) != set(template)
                or type(label["index"]) is not int or label["index"] != row["index"]
                or label["text_sha256"] != row["text_sha256"]
                or canonical(label["findings"]) != canonical(row["findings"])
                or not isinstance(label["reason"], str) or len(label["reason"]) > 1024
                or "\x00" in label["reason"]):
            raise SynthesisError("Review section identity or findings disagree")
        if label["decision"] not in ("include", "omit") or not label["reason"].strip():
            raise SynthesisError("Every source section needs an explicit decision and reason")
        if label["decision"] == "omit":
            omitted.append(row["index"])
            continue
        if not row["text"].strip():
            raise SynthesisError("Empty sections must be explicitly omitted")
        for start, end, text, kind in planned_segments(row["text"], planner):
            if len(segments) >= MAX_SEGMENTS:
                raise SynthesisError("Narration plan exceeds segment limit")
            segment = {"index": len(segments), "section_index": row["index"],
                       "start_char": start, "end_char": end, "text": text,
                       "text_sha256": sha(text.encode("utf-8"))}
            if kind is not None:
                segment["start_boundary"] = kind
            segments.append(segment)
    if not segments:
        raise SynthesisError("Narration plan has no included text")
    if planner == PLANNER_NOTES:
        attach_note_omissions(source, segments, omitted)
    schema = {POLICY: PLAN_SCHEMA, PLANNER_V2: PLAN_SCHEMA_V2, PLANNER_NOTES: PLAN_SCHEMA_V3}[planner]
    return seal({"schema": schema, "policy": planner,
                 "source_sha256": source["source_sha256"],
                 "source_manifest_sha256": source["manifest_sha256"],
                 "review_sha256": sha(canonical(review)), "omitted_sections": omitted,
                 "segments": segments, "segment_count": len(segments),
                 "synthesis_qualified": False}, "plan_sha256")


def attach_note_omissions(source, segments, omitted):
    from .narrator_presentation import protected_spans

    evidence = source["extraction"].get("note_references")
    if source["source_format"] != "epub" or evidence is None:
        raise SynthesisError("Note-aware plans require sealed EPUB reference evidence")
    selected = set(range(len(source["sections"]))) - set(omitted)
    references = {}
    for row in evidence["references"]:
        if row["section_index"] in selected and row["target"]["section_index"] in selected:
            references.setdefault(row["section_index"], []).append(row)
    positions = {}
    for segment in segments:
        index, start, end = segment["section_index"], segment["start_char"], segment["end_char"]
        text = segment["text"]
        candidates = references.get(index, ())
        cursor = positions.get(index, 0)
        while cursor < len(candidates) and candidates[cursor]["end"] <= start:
            cursor += 1
        protected = protected_spans(text)
        rows = []
        while cursor < len(candidates) and candidates[cursor]["start"] < end:
            row = candidates[cursor]
            a, b = row["start"] - start, row["end"] - start
            if 0 <= a < b <= len(text) and not any(a < y and b > x for x, y in protected):
                rows.append({"start": a, "end": b, "text": row["text"], "target": row["target"],
                             "semantics": row["semantics"]})
            cursor += 1
        positions[index] = cursor
        remaining = text
        for row in reversed(rows):
            remaining = remaining[:row["start"]] + remaining[row["end"]:]
        segment["note_omissions"] = rows if any(c.isalnum() for c in remaining) else []


def verify_plan(source, review, plan, planners=(POLICY,)):
    """Rebuild a plan with its own recorded planner. Only planners the caller accepts are rebuilt; by default
    that is planner v1 alone, so routes that have not opted in never receive another planner's plan."""
    planner = plan.get("policy") if isinstance(plan, dict) else None
    if planner not in PLANNERS or planner not in planners:
        raise SynthesisError("Narration plan uses a planner this route does not accept")
    actual = create_plan(source, review, planner)
    if canonical(actual) != canonical(plan):
        raise SynthesisError("Narration plan does not match reviewed source")
    return actual


def audio_info(raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_AUDIO_BYTES:
        raise SynthesisError("Invalid or oversized segment audio")
    try:
        with wave.open(io.BytesIO(raw), "rb") as stream:
            if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate(),
                    stream.getcomptype()) != (1, 2, SAMPLE_RATE, "NONE"):
                raise SynthesisError("Expected 24 kHz mono PCM16 WAV")
            frames = stream.getnframes()
            if not 1 <= frames <= SAMPLE_RATE * 120:
                raise SynthesisError("Segment audio duration outside bounds")
            pcm = stream.readframes(frames)
            if len(pcm) != frames * 2 or not any(pcm):
                raise SynthesisError("Segment audio is truncated or silent")
    except (wave.Error, EOFError):
        raise SynthesisError("Invalid segment WAV") from None
    return {"audio_sha256": sha(raw), "audio_bytes": len(raw), "frames": frames,
            "sample_rate": SAMPLE_RATE}


def bounded_audio(path):
    if path.is_symlink() or not path.is_file():
        raise SynthesisError("Missing or invalid checkpoint audio")
    with path.open("rb") as stream:
        return stream.read(MAX_AUDIO_BYTES + 1)


def atomic_bytes(path, raw):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".partial-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name != "nt":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextmanager
def job_lock(directory):
    if directory.is_symlink():
        raise SynthesisError("Job directory must not be a symlink")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "job.lock"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise SynthesisError("Invalid job lock")
    with path.open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SynthesisError("Narration job is already owned by another runner") from None
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def checkpoint(job_id, segment, raw):
    return {"schema": CHECKPOINT_SCHEMA, "job_id": job_id,
            "segment_index": segment["index"], "text_sha256": segment["text_sha256"],
            **audio_info(raw), "listening_qualified": False}


def read_object(path, limit):
    if path.is_symlink() or not path.is_file():
        raise SynthesisError("Missing or invalid job metadata")
    try:
        return read_json(path, limit)
    except QualificationError:
        raise SynthesisError("Invalid job metadata") from None


def ensure_regular_destination(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise SynthesisError("Invalid job destination")


def run_research_job(root, source, review, plan, *, profile_path, audio_path, text_path,
                     adapter_id, render, max_new=None, progress=None):
    plan = verify_plan(source, review, plan)
    if not is_digest(adapter_id) or not callable(render):
        raise SynthesisError("Research adapter needs a content identity and callable")
    progress_model = os.environ.get("FITBAUS_NARRATOR_PROGRESS_MODEL")
    if progress is None and progress_model is not None:
        if not is_digest(progress_model):
            raise SynthesisError("Invalid research progress model identity")

        def progress(event):
            print("FITBAUS_NARRATOR_PROGRESS " + canonical({
                **event, "model_sha256": progress_model,
            }).decode("ascii"), flush=True)
    if progress is not None and not callable(progress):
        raise SynthesisError("Invalid research progress observer")
    stop_request = os.environ.get("FITBAUS_NARRATOR_STOP_FILE")
    if stop_request is not None:
        if not stop_request or "\x00" in stop_request or not Path(stop_request).is_absolute():
            raise SynthesisError("Invalid research stop-request path")
        stop_request = Path(stop_request)
    if max_new is not None and (type(max_new) is not int or max_new < 0):
        raise SynthesisError("Invalid segment budget")
    try:
        profile = verify_reference(profile_path, audio_path, text_path)
    except NarratorError:
        raise SynthesisError("B1 reference verification failed") from None
    job = seal({"schema": JOB_SCHEMA, "plan_sha256": plan["plan_sha256"],
                "reference_profile_sha256": sha(canonical(profile)),
                "adapter_sha256": adapter_id, "segment_count": plan["segment_count"],
                "research_only": True, "synthesis_qualified": False}, "job_id")
    expected_job = os.environ.get("FITBAUS_NARRATOR_EXPECTED_JOB")
    if expected_job is not None and expected_job != job["job_id"]:
        raise SynthesisError("Saved narration job identity changed; resume refused")
    directory = Path(root) / "narrator-research" / job["job_id"]
    if directory.parent.is_symlink():
        raise SynthesisError("Research store must not be a symlink")
    completed = reused = generated = total_frames = total_bytes = 0
    with job_lock(directory):
        job_path = directory / "job.json"
        ensure_regular_destination(job_path)
        if job_path.exists():
            if canonical(read_object(job_path, 16384)) != canonical(job):
                raise SynthesisError("Job identity changed")
        else:
            if any(path.name != "job.lock" for path in directory.iterdir()):
                raise SynthesisError("Unexpected files in uninitialized job")
            atomic_bytes(job_path, canonical(job))
        pending = []
        for segment in plan["segments"]:
            stem = f'{segment["index"]:06d}'
            audio = directory / (stem + ".wav")
            marker = directory / (stem + ".json")
            ensure_regular_destination(audio)
            ensure_regular_destination(marker)
            if marker.exists():
                retained = read_object(marker, 16384)
                actual = checkpoint(job["job_id"], segment, bounded_audio(audio))
                if canonical(retained) != canonical(actual):
                    raise SynthesisError("Completed audio checkpoint is corrupt")
                reused += 1
                total_frames += actual["frames"]
                total_bytes += actual["audio_bytes"]
            else:
                pending.append((segment, audio, marker))
        if total_bytes > MAX_JOB_AUDIO_BYTES:
            raise SynthesisError("Retained job audio exceeds storage limit")
        if progress is not None:
            if any(segment["index"] != reused + offset
                   for offset, (segment, _, _) in enumerate(pending)):
                raise SynthesisError("Live progress requires contiguous retained checkpoints")
            progress({"job_id": job["job_id"], "adapter_sha256": adapter_id,
                      "plan_sha256": plan["plan_sha256"], "segment_count": plan["segment_count"],
                      "completed_segments": reused, "generated_segments": 0,
                      "audio_frames": total_frames})
        for segment, audio, marker in pending:
            if max_new is not None and generated >= max_new:
                break
            # Operator pause/cancel: stop cleanly at the next segment boundary;
            # every segment already generated remains a verified checkpoint.
            if stop_request is not None and stop_request.exists():
                break
            if total_bytes + MAX_AUDIO_BYTES > MAX_JOB_AUDIO_BYTES:
                raise SynthesisError("Job audio storage limit reached")
            raw = render(segment["text"].strip(), segment["index"])
            actual = checkpoint(job["job_id"], segment, raw)
            atomic_bytes(audio, raw)
            atomic_bytes(marker, canonical(actual))
            generated += 1
            total_frames += actual["frames"]
            total_bytes += actual["audio_bytes"]
            if progress is not None:
                progress({"job_id": job["job_id"], "adapter_sha256": adapter_id,
                          "plan_sha256": plan["plan_sha256"], "segment_count": plan["segment_count"],
                          "completed_segments": reused + generated, "generated_segments": generated,
                          "audio_frames": total_frames})
        completed = reused + generated
    return {"job_id": job["job_id"], "completed_segments": completed,
            "segment_count": plan["segment_count"], "reused_segments": reused,
            "generated_segments": generated, "audio_frames": total_frames,
            "audio_bytes": total_bytes, "sample_rate": SAMPLE_RATE,
            "state": "research_complete" if completed == plan["segment_count"] else "paused",
            "synthesis_qualified": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Prepare an explicitly reviewed local narration plan; no inference")
    parser.add_argument("source", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--planner", choices=PLANNERS, default=POLICY,
                        help="Segmentation planner; sentence-chunks-v2 is experimental and opt-in")
    args = parser.parse_args(argv)
    try:
        source = read_json(args.source, MAX_JSON_BYTES)
        result = (create_plan(source, read_json(args.review, MAX_REVIEW_BYTES), args.planner)
                  if args.review else review_template(source))
    except (SynthesisError, QualificationError, OSError, RecursionError):
        print("Narration plan rejected; check source integrity and section review", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
