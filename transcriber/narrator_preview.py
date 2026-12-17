"""An explicitly experimental listening preview of a verified narration job that still has passages awaiting review.

The normal route refuses to assemble a book while any passage awaits review, and it still does. This module makes a
separate file for listening instead. It accepts nothing: it only reads the job, uses the best saved attempt for each
unresolved passage, and lists every such passage with its evidence. Verifier-rejected passages are kept apart from
uncertain discrepancies. Neither category is a human-confirmed synthesis defect. The result has its own schema and name and lives outside the narration
workspace, so mastering, delivery and collection code never sees it.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import traceback

from . import narrator_content, narrator_jobs as jobs, narrator_review
from .narrator_qualification import QualificationError, canonical, read_json, sha
from .narrator_segmentation import join_wavs
from .narrator_synthesis import MAX_AUDIO_BYTES, MAX_JSON_BYTES, SAMPLE_RATE, SynthesisError, atomic_bytes, checked_source, job_lock, seal
from .workbench import audiobook


SCHEMA = "fitbaus.narrator-experimental-preview/v1"
NAME = "EXPERIMENTAL-PREVIEW"
TITLE = "EXPERIMENTAL PREVIEW (not qualified): "
REJECTED, UNCERTAIN = "verifier-rejected", "uncertain"
AUDIO_REASONS = ("duration-short", "duration-long", "over-cap", "silence", "token-limit", "unscorable")
ROOT = Path(__file__).resolve().parents[1]


def reason_kind(reason):
    """Classify a verifier reason without asserting that the audio is actually defective."""
    return UNCERTAIN if reason in narrator_content.REVIEWS else REJECTED


def flagged(record):
    """Report verifier findings, not human-confirmed defects."""
    verification = record["verification"]
    evidence = verification["checks"].get("content") or {}
    rows = [{"kind": REJECTED, "reason": reason} for reason in verification["reasons"] if reason in AUDIO_REASONS]
    for reading, found in (("first", evidence.get("differences")),
                           ("second", (evidence.get("second") or {}).get("differences"))):
        for row in found or ():
            # A run of missing or added words rejects at once, without a second reading or a reason of its own.
            reason = row.get("reason") if evidence.get("second") else "long-run"
            if reason is not None:
                rows.append({"kind": REJECTED if reason == "long-run" else reason_kind(reason), "reason": reason,
                             "reading": reading, "expected": row["expected"], "heard": row["heard"],
                             "words": row["words"]})
    represented = {row["reason"] for row in rows}
    rows += [{"kind": reason_kind(reason), "reason": reason} for reason in verification["reasons"]
             if reason not in represented]
    return rows


def attempt_status(record):
    disposition = record["verification"].get("disposition")
    if record["outcome"] == "passed" and disposition == "accept":
        return "passed"
    if record["outcome"] == "rejected" and disposition in ("reject", "review"):
        return REJECTED if disposition == "reject" else UNCERTAIN
    raise SynthesisError("Preview attempt has an invalid verifier disposition")


def best_attempt(history):
    """Prefer passed, then review-only, then rejected attempts; rank findings within each category."""
    def damage(found):
        record = found[0]
        status = attempt_status(record)
        rows = flagged(record)
        rejected = [row for row in rows if row["kind"] == REJECTED]
        return (("passed", UNCERTAIN, REJECTED).index(status),
                sum(row.get("words", 100) for row in rejected), len(rows), record["attempt"])
    return min(history, key=damage)


def unresolved(directory, job, policy, segment):
    """(audio, open pieces) of a passage awaiting review."""
    _, layout = narrator_review.reviewed_layout(directory, job, policy, segment)
    parts, rows, at = [], [], 0
    for piece, span in enumerate(layout["pieces"]):
        history = jobs.piece_attempts(directory, job, segment, layout, piece, jobs.MAX_ATTEMPT_FILES)
        if not history:
            raise SynthesisError("A passage awaiting review has a piece without audio")
        record, raw = best_attempt(history)
        parts.append(raw)
        if record["outcome"] != "passed":
            found = flagged(record)
            rows.append({"segment": segment["index"], "section": segment["section_index"], "piece": piece,
                         "status": attempt_status(record),
                         "reasons": record["verification"]["reasons"], "findings": found,
                         "text": segment["text"][span["start"]:span["end"]],
                         "transcript": record["verification"]["transcript"], "verification": record["verification"],
                         "attempt": record["attempt"],
                         "attempts_saved": len(history), "audio_sha256": record["audio_sha256"],
                         "record_sha256": sha(canonical(record)), "start": at, "frames": record["frames"]})
        at += record["frames"]
    return join_wavs(parts)[0], rows


def collect(root, plan):
    """Read one finished job under its lock: its identity, one WAV per segment, and the open pieces."""
    found = jobs.plan_jobs(root, plan["plan_sha256"])
    if len(found) != 1:
        raise SynthesisError("A preview needs exactly one saved narration job for this plan")
    job = found[0]
    if job["schema"] not in jobs.VERSIONED_JOB_SCHEMAS:
        raise SynthesisError("A preview needs a verified policy job")
    directory = jobs.store(root) / job["job_id"]
    with job_lock(directory):
        policy = jobs.read_policy(directory, job)
        if policy["verification"]["name"] != "risk-v3":
            raise SynthesisError("A preview needs the word-by-word evidence of risk-v3")
        state = jobs.job_state(directory, job, plan)
        if state["pending"]:
            raise SynthesisError("%d passages have not been narrated yet" % len(state["pending"]))
        waiting, audio, rows = set(state["needs_review"]), [], []
        cursor, section = 0, None
        for segment in plan["segments"]:
            if section is not None and segment["section_index"] != section:
                cursor += int(audiobook.CHAPTER_PAUSE_S * SAMPLE_RATE)
            section = segment["section_index"]
            if segment["index"] in waiting:
                raw, pieces = unresolved(directory, job, policy, segment)
                for row in pieces:
                    start, frames = cursor + row.pop("start"), row.pop("frames")
                    rows.append({"start_s": round(start / SAMPLE_RATE, 3),
                                 "end_s": round((start + frames) / SAMPLE_RATE, 3), **row})
            else:
                raw = jobs.verified_segment(directory, job, segment)[0]
            audio.append(sha(raw))
            yield "audio", segment["index"], raw
            cursor += jobs.audio_info(raw)["frames"]
    yield "job", {"job_id": job["job_id"], "policy": job["policy"], "policy_sha256": job["policy_sha256"],
                  "accepted": len(state["accepted"]), "needs_review": len(waiting), "segments": len(audio),
                  "segment_audio_sha256": audio}, rows


def clock(seconds):
    return "%d:%02d:%02d" % (seconds // 3600, seconds // 60 % 60, seconds % 60)


def described(row):
    words = [("expected “%s”, heard “%s”" % (f["expected"], f["heard"]) if f["expected"] and f["heard"]
              else "not heard: “%s”" % f["expected"] if f["expected"] else "extra: “%s”" % f["heard"])
             for f in row["findings"] if "expected" in f]
    return "; ".join(dict.fromkeys(words)) or "audio check"


def notes(value):
    """The listening notes: what this file is, then the two lists. Nothing in them needs an answer."""
    def cell(text):
        return text.replace("|", "\\|").replace("\n", " ")
    lines = ["# Experimental preview: not an accepted audiobook", "", value["title"], "",
             "This file was made for listening only. The verifier (`risk-v3`) did not qualify. Its findings can be wrong, "
             "and it misses faults, above all repeated words. No passage below has been accepted. The narration job is "
             "unchanged, and the normal route still refuses to finish or deliver this book.", "",
             "- Passages: %d, of which %d await review" % (value["job"]["segments"], value["job"]["needs_review"]),
             "- Policy: `%s`" % value["job"]["policy"], "- Length: %s" % clock(value["seconds"])]
    for status, title, text in (
            (REJECTED, "Verifier-rejected passages", "The experimental verifier rejected the selected attempt. "
             "This is not proof of a synthesis defect. The best saved attempt is used."),
            (UNCERTAIN, "Uncertain discrepancies", "The readings disagree, or the difference is a name or a word ending. "
             "Many of these are recogniser errors.")):
        rows = [row for row in value["unresolved"] if row["status"] == status]
        lines += ["", "## %s (%d)" % (title, len(rows)), "", text]
        if rows:
            lines += ["", "| Time | Passage | Finding | Reason |", "| --- | --- | --- | --- |"]
            lines += ["| %s | %d | %s | %s |" % (clock(row["start_s"]), row["segment"], cell(described(row)),
                                                ", ".join(row["reasons"])) for row in rows]
    return "\n".join(lines) + "\n"


def checked_destination(out, root):
    out, root = Path(out), Path(root)
    if out.exists() or out.is_symlink() or not out.parent.is_dir():
        raise SynthesisError("Choose a new folder for the preview")
    target = out.parent.resolve() / out.name
    if target.is_relative_to(root.resolve()) or target.is_relative_to(ROOT):
        raise SynthesisError("The preview must be outside the narration workspace and the repository")
    return target


def build(root, source, plan, out, ffmpeg=None, epub=None):
    root, out = Path(root), checked_destination(out, root)
    checked_source(source)
    if source["manifest_sha256"] != plan.get("source_manifest_sha256"):
        raise SynthesisError("Source and plan do not belong together")
    title = TITLE + (source.get("title") or "Untitled")
    titles = audiobook.epub_presentation(epub, source)[0] if epub is not None else {}
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".experimental-preview-") as temporary:
        stage = Path(temporary) / "ready"
        stage.mkdir()
        parts = stage / "parts"
        parts.mkdir()
        staged_bytes = 0
        for kind, first, second in collect(root, plan):
            if kind == "audio":
                staged_bytes += len(second) + int(audiobook.CHAPTER_PAUSE_S * SAMPLE_RATE * 2)
                if len(second) > MAX_AUDIO_BYTES or staged_bytes >= audiobook.MAX_FFMPEG_BYTES:
                    raise SynthesisError("Experimental preview exceeds the audio size limit")
                (parts / ("%06d.wav" % first)).write_bytes(second)
            else:
                job, rows = first, second
        program = stage / (NAME + ".wav")
        chapters, seconds = audiobook.assemble_checkpoint_program(
            plan["segments"], lambda index: (parts / ("%06d.wav" % index)).read_bytes(), program, titles)
        mastering = None
        if ffmpeg is not None:
            meta, book = parts / "chapters.ffmeta", stage / (NAME + ".m4b")
            meta.write_bytes(audiobook.ffmetadata(title, source.get("author") or "", chapters))
            mastering = audiobook.master_m4b(ffmpeg, program, meta, None, title, source.get("author") or "", book,
                                             seconds=seconds)
            program.unlink()
            program = book
        with program.open("r+b") as stream:
            os.fsync(stream.fileno())
            digest, size = audiobook.file_digest(stream)
        value = seal({"schema": SCHEMA, "title": title, "plan_sha256": plan["plan_sha256"], "job": job,
                      "audio": {"file": program.name, "sha256": digest, "bytes": size}, "seconds": seconds,
                      "chapters": chapters, "mastering": mastering, "unresolved": rows,
                      "counts": {status: sum(row["status"] == status for row in rows) for status in (REJECTED, UNCERTAIN)},
                      "experimental": True, "accepted": False, "synthesis_qualified": False,
                      "verifier_qualified": False}, "preview_id")
        atomic_bytes(stage / "LISTENING-NOTES.md", notes(value).encode("utf-8"))
        encoded = canonical(value)
        if len(encoded) > MAX_JSON_BYTES:
            raise SynthesisError("Experimental preview evidence exceeds the manifest size limit")
        atomic_bytes(stage / "preview.json", encoded)
        for path in parts.iterdir():
            path.unlink()
        parts.rmdir()
        checked_destination(out, root)
        os.rename(stage, out)
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description="Experimental listening preview of a narration job awaiting review")
    for name in ("work-dir", "source", "plan", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--original-epub", type=Path, help="for chapter names")
    parser.add_argument("--ffmpeg", help="absolute path; writes a chaptered M4B instead of a WAV")
    args = parser.parse_args(argv)
    try:
        epub = None
        if args.original_epub is not None:
            from .narrator_source import source_bytes
            epub = source_bytes(args.original_epub)
        value = build(args.work_dir, read_json(args.source, MAX_JSON_BYTES), read_json(args.plan, MAX_JSON_BYTES),
                      args.out, args.ffmpeg, epub)
    except (SynthesisError, QualificationError, OSError, ValueError, KeyError, TypeError):
        traceback.print_exc(file=sys.stderr)
        return 1
    print(json.dumps({key: value[key] for key in ("preview_id", "audio", "seconds", "counts", "accepted")}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
