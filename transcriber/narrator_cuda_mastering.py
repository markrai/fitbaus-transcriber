import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from . import narrator_cuda_completion as completion
from . import narrator_cuda_execution as execution
from .narrator_qualification import MAX_JSON_BYTES, QualificationError, canonical, is_digest, sha
from .narrator_reference import NarratorError, bounded_read
from .narrator_segmentation import join_wavs
from .narrator_source import MAX_SOURCE_BYTES
from .narrator_synthesis import (
    SAMPLE_RATE, SynthesisError, atomic_bytes, audio_info, read_object, seal,
)
from .workbench import audiobook, audiobook_library, audiobook_projects, narrator_timeline

STORE = "cuda-narrator-mastered"
SCHEMA = "fitbaus.cuda-mastering-handoff/v1"


def checked_ledger(base, overlay, job, plan):
    state = completion.complete_book(base, overlay, job, plan, None)
    if state["state"] != "resolved" or not state.get("sealed"):
        raise SynthesisError("Seal the fully resolved CUDA completion before mastering")
    ledger = read_object(overlay / "completion.json", MAX_JSON_BYTES)
    if ledger["completion_sha256"] != state["completion_sha256"]:
        raise SynthesisError("CUDA completion identity changed")
    return ledger


def source_epub(base, raw):
    source = read_object(base / "source.json", MAX_JSON_BYTES)
    if (source["source_format"] != "epub" or not isinstance(raw, bytes)
            or not 0 < len(raw) <= MAX_SOURCE_BYTES or len(raw) != source["source_bytes"]
            or sha(raw) != source["source_sha256"]):
        raise SynthesisError("Mastering requires the exact original EPUB")
    return source


def load_segment(base, overlay, job, plan, ledger, index):
    segment = plan["segments"][index]
    entry = ledger["segments"][index]
    original = read_object(base / f"{index:06d}.json", completion.LIMIT)
    if (entry["segment_index"] != index or entry["text_sha256"] != segment["text_sha256"]
            or entry["original_marker_sha256"] != sha(canonical(original))):
        raise SynthesisError("CUDA mastering segment identity changed")
    layout = original["layout"]
    if len(entry["pieces"]) != len(layout["pieces"]):
        raise SynthesisError("CUDA completion does not cover the entire layout")
    pieces = []
    for piece, selection in enumerate(entry["pieces"]):
        candidate = selection["candidate"]
        if candidate["piece"] != piece or selection["authority"] not in ("risk-v3", "operator-listened"):
            raise SynthesisError("Invalid CUDA completion piece authority")
        item = completion.get_candidate(base, overlay / f"{index:06d}", job, segment, layout, candidate)
        pieces.append(item[1])
    raw, frames = join_wavs(pieces)
    if sha(raw) != entry["audio_sha256"] or frames != entry["frames"]:
        raise SynthesisError("CUDA completion joined audio changed")
    audio_info(raw)
    return raw


def expected_ranges(plan, ledger):
    ranges, cursor, prior = [], 0, None
    for index, segment in enumerate(plan["segments"]):
        entry = ledger["segments"][index]
        if prior is not None and prior != segment["section_index"]:
            cursor += narrator_timeline.PAUSE_FRAMES
        ranges.append(narrator_timeline.segment_range(
            segment, cursor, entry["frames"], entry["audio_sha256"]))
        cursor += entry["frames"]
        prior = segment["section_index"]
    return ranges, cursor


def handoff(job, ledger, project, book, timeline):
    return seal({"schema": SCHEMA, "job_id": job["job_id"], "plan_sha256": job["plan_sha256"],
                 "completion_sha256": ledger["completion_sha256"],
                 "source_sha256": project["source_sha256"], "project_id": project["project_id"],
                 "book_id": book["book_id"], "m4b_sha256": book["m4b_sha256"],
                 "m4b_bytes": book["m4b_bytes"], "timeline_sha256": sha(timeline),
                 "workbench_admitted": False, "publication_authorized": False}, "handoff_sha256")


def checked_bundle(directory, job, plan, ledger, source, raw):
    if directory.is_symlink() or not directory.is_dir():
        raise SynthesisError("Invalid private CUDA mastered bundle")
    execution.retained_bytes(directory)
    config = {"work_dir": str(directory)}
    retained = read_object(directory / "handoff.json", MAX_JSON_BYTES)
    project, stored = audiobook_projects.read_project(config, retained["project_id"])
    book, _ = audiobook_library.record_for(config, job["job_id"])
    if (stored != raw or project["plan_sha256"] != plan["plan_sha256"]
            or project["manifest_sha256"] != source["manifest_sha256"]
            or project["sections"] != sorted({row["section_index"] for row in plan["segments"]})
            or project["segment_count"] != plan["segment_count"]
            or book["plan_sha256"] != plan["plan_sha256"]
            or book["title"] != (source["title"] or "Untitled")
            or book["author"] != (source["author"] or "")
            or book["schema"] != audiobook.MASTERED_BOOK_SCHEMA
            or book["bitrate"] != audiobook.BITRATE or book["peak_dbfs"] != audiobook.PEAK_DBFS):
        raise SynthesisError("CUDA mastered book or source identity changed")
    titles, _ = audiobook.epub_presentation(raw, source)
    sections = sorted({row["section_index"] for row in plan["segments"]})
    if [chapter["title"] for chapter in book["chapters"]] != [
            titles.get(i, "Section %d" % (i + 1)) for i in sections]:
        raise SynthesisError("CUDA mastered chapter titles changed")
    ranges, _ = expected_ranges(plan, ledger)
    timeline = narrator_timeline.timeline_bytes(plan, book, ranges)
    book_dir = directory / "audiobooks" / job["job_id"]
    path = book_dir / narrator_timeline.TIMELINE_NAME
    if bounded_read(path, narrator_timeline.MAX_TIMELINE_BYTES) != timeline:
        raise SynthesisError("CUDA mastered source timeline changed")
    with audiobook_library.open_verified(config, job["job_id"], book)[0]:
        pass
    expected = handoff(job, ledger, project, book, timeline)
    if expected != retained:
        raise SynthesisError("CUDA mastering handoff changed")
    return retained


def build(root, base, overlay, job, plan, raw, *, ffmpeg=None, progress=None):
    source = source_epub(base, raw)
    ledger = checked_ledger(base, overlay, job, plan)
    root = Path(root)
    store = root / STORE
    if store.is_symlink() or (store.exists() and not store.is_dir()):
        raise SynthesisError("Invalid CUDA mastering store")
    directory = store / plan["plan_sha256"]
    if directory.exists() or directory.is_symlink():
        return checked_bundle(directory, job, plan, ledger, source, raw)
    ranges, frames = expected_ranges(plan, ledger)
    program_bytes = frames * 2 + 44
    if program_bytes >= audiobook.MAX_FFMPEG_BYTES:
        raise SynthesisError("CUDA audiobook exceeds shared PCM program limit")
    store.mkdir(parents=True, exist_ok=True)
    estimated = program_bytes * 2 + len(raw) + audiobook.MAX_COVER_BYTES + execution.RESERVE_FREE
    if shutil.disk_usage(store).free < estimated:
        raise SynthesisError("Insufficient free storage for CUDA mastering")
    ffmpeg = ffmpeg or shutil.which("ffmpeg")
    if not ffmpeg:
        raise SynthesisError("FFmpeg is required for CUDA mastering")
    titles, cover = audiobook.epub_presentation(raw, source)
    title, author = source["title"] or "Untitled", source["author"] or ""
    with tempfile.TemporaryDirectory(prefix=".cuda-master-", dir=store) as temporary:
        staged = Path(temporary) / "bundle"
        staged.mkdir()
        config = {"work_dir": str(staged)}
        project = audiobook_projects.save_project(config, source, plan, raw)
        book_dir = staged / "audiobooks" / job["job_id"]
        book_dir.mkdir(parents=True)
        program = Path(temporary) / "program.wav"
        captured = []

        def capture(segment, start, count, digest):
            captured.append(narrator_timeline.segment_range(segment, start, count, digest))

        chapters, seconds = audiobook.assemble_checkpoint_program(
            plan["segments"], lambda index: load_segment(base, overlay, job, plan, ledger, index),
            program, titles, progress=progress, capture=capture)
        if captured != ranges or seconds != round(frames / SAMPLE_RATE, 3):
            raise SynthesisError("CUDA assembled program differs from completion timeline")
        meta = Path(temporary) / "chapters.ffmeta"
        atomic_bytes(meta, audiobook.ffmetadata(title, author, chapters))
        cover_path = None
        if cover is not None:
            data, media = cover
            cover_path = Path(temporary) / ("cover.jpg" if media == "image/jpeg" else "cover.png")
            atomic_bytes(cover_path, data)
        output = book_dir / "book.m4b"
        mastering = audiobook.master_default_m4b(ffmpeg, program, meta, cover_path, title, author,
                                                output, progress=progress, seconds=seconds)
        if not audiobook.valid_mastering(mastering):
            raise SynthesisError("Invalid CUDA mastering result")
        with output.open("rb") as stream:
            digest, size = audiobook.file_digest(stream)
            os.fsync(stream.fileno())
        book = seal({"schema": audiobook.MASTERED_BOOK_SCHEMA, "job_id": job["job_id"],
                     "plan_sha256": plan["plan_sha256"], "title": title, "author": author,
                     "chapters": chapters, "seconds": seconds, "m4b_sha256": digest, "m4b_bytes": size,
                     "peak_dbfs": audiobook.PEAK_DBFS, "chapter_pause_s": audiobook.CHAPTER_PAUSE_S,
                     "bitrate": audiobook.BITRATE, "mastering": mastering,
                     "research_only": True, "synthesis_qualified": False}, "book_id")
        timeline = narrator_timeline.timeline_bytes(plan, book, captured)
        atomic_bytes(book_dir / narrator_timeline.TIMELINE_NAME, timeline)
        atomic_bytes(book_dir / "book.json", canonical(book))
        record = handoff(job, ledger, project, book, timeline)
        atomic_bytes(staged / "handoff.json", canonical(record))
        checked_bundle(staged, job, plan, ledger, source, raw)
        if directory.exists() or directory.is_symlink():
            raise SynthesisError("CUDA mastering destination appeared during assembly")
        os.replace(staged, directory)
        fd = os.open(store, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return record


def master(root, plan_digest, expected_job, raw, *, ffmpeg=None, progress=None):
    with completion.opened(root, plan_digest, expected_job) as (base, overlay, job, plan):
        return build(root, base, overlay, job, plan, raw, ffmpeg=ffmpeg, progress=progress)


def verify_handoff(root, plan_digest, expected_job, raw):
    with completion.opened(root, plan_digest, expected_job) as (base, overlay, job, plan):
        source = source_epub(base, raw)
        ledger = checked_ledger(base, overlay, job, plan)
        store = Path(root) / STORE
        if store.is_symlink() or not store.is_dir():
            raise SynthesisError("Missing private CUDA mastering store")
        return checked_bundle(store / plan_digest, job, plan, ledger, source, raw)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Master a sealed CUDA narration to a private local bundle")
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--expected-job", required=True)
    parser.add_argument("--epub", type=Path, required=True)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args(argv)
    try:
        if sys.platform != "linux" or os.environ.get("FITBAUS_GPU_OWNER_TOKEN") is not None:
            raise SynthesisError("Run CUDA mastering in WSL2 outside GPU ownership")
        raw = bounded_read(args.epub, MAX_SOURCE_BYTES)

        def progress(row):
            print("FITBAUS_CUDA_MASTERING_PROGRESS " + canonical(row).decode("ascii"), flush=True)

        result = (verify_handoff(args.work_dir, args.plan_sha256, args.expected_job, raw)
                  if args.verify_only else master(args.work_dir, args.plan_sha256, args.expected_job, raw,
                                                  progress=progress))
        print(canonical(result).decode("ascii"), flush=True)
        return 0
    except KeyboardInterrupt:
        return 130
    except (SynthesisError, QualificationError, NarratorError, OSError, subprocess.SubprocessError,
            ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        print(str(error) if isinstance(error, SynthesisError) else
              "CUDA mastering failed; retained narration evidence was not deleted", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
