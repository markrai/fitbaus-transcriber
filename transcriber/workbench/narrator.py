import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import threading
import tempfile
import time

from transcriber.narrator_source import MAX_SOURCE_BYTES, SourcePreparationError, prepare_epub
from transcriber.narrator_epub_sections import MODE_V3, logical_epub, section_labels
from transcriber.narrator_synthesis import (
    JOB_SCHEMA, MAX_JOB_AUDIO_BYTES, MAX_JSON_BYTES, SynthesisError, atomic_bytes, bounded_audio, canonical, checkpoint,
    POLICY as PLANNER_V1, PLANNER_V2, PLANNER_NOTES, checked_source, create_plan, is_digest, job_lock, read_object, review_template, seal, sha,
)
from transcriber.narrator_jobs import (
    VERSIONED_JOB_SCHEMAS, JobIdentityError, job_route, job_state, sealed_job, verified_segment,
)
from .audiobook import (
    BITRATE, MASTERED_BOOK_SCHEMA, CHAPTER_PAUSE_S, PEAK_DBFS, assemble_checkpoint_program,
    epub_presentation, ffmetadata, file_digest, master_default_m4b as master_m4b, report_progress,
)
from .coordinator import require_ffmpeg
from .audiobook_library import list_books, open_verified, record_for
from .audiobook_delivery import (delivery_root, publish_file, destination_identity, delivery_receipt,
                                 delivery_summary, deliver_project)
from .audiobook_projects import collection_groups, list_projects, read_project, save_project
from .audiobook_index import check_delivery_index
from . import audiobook_api_delivery as api_delivery, audiobook_delivery_worker
from . import audiobook_cleanup as cleanup
from . import audiobook_lifecycle as lifecycle
from . import narrator_routes, narrator_experimental, narrator_timeline, narrator_local_edition
from . import narrator_cuda_routes as cuda
from transcriber import narrator_jobs, narrator_review
from transcriber.audiobookshelf import SourceError
from transcriber import gpu_ownership

ROOT = Path(__file__).resolve().parents[2]
MAX_UPLOAD_BYTES = MAX_SOURCE_BYTES
MAX_SECTION_CHARS = 128_000
MAX_CONFIG_BYTES = 16_384
MAX_OUTPUT_TAIL = 65_536
MAX_PREVIEW_SEGMENTS = 4
AUDIOBOOK_BUDGET = 8
CONFIG_KEYS = {"distribution", "python", "breeze_checkout", "model", "model_sha256",
               "profile", "reference_audio", "reference_text", "work_dir"}
LINUX_PATHS = CONFIG_KEYS - {"distribution", "model_sha256", "work_dir"}
MLX_CONFIG_KEYS = (CONFIG_KEYS - {"distribution", "breeze_checkout"}) | {"backend"}
MLX_PATHS = MLX_CONFIG_KEYS - {"backend", "model_sha256", "work_dir"}


class NarratorUIError(ValueError):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def read_config():
    native_mlx = sys.platform == "darwin"
    if os.name != "nt" and not native_mlx:
        raise NarratorUIError("Narrator requires Windows with WSL2 or Apple Silicon macOS.")
    path = os.environ.get("FITBAUS_NARRATOR_CONFIG")
    local = os.environ.get("LOCALAPPDATA")
    if not path and not local and not native_mlx:
        raise NarratorUIError("Configure the private Narrator settings on this machine.")
    try:
        default = (Path.home() / "Library" / "Application Support" / "FitBaus" / "narrator.json"
                   if native_mlx else Path(local or ".") / "FitBaus" / "narrator.json")
        config_path = Path(path) if path else default
        if not config_path.is_absolute() or config_path.resolve().is_relative_to(ROOT):
            raise ValueError()
        with config_path.open("rb") as stream:
            raw = stream.read(MAX_CONFIG_BYTES + 1)
        if len(raw) > MAX_CONFIG_BYTES:
            raise ValueError()
        value = json.loads(raw)
        optional = (narrator_routes.POLICY_KEYS | narrator_routes.PLANNER_KEYS) if native_mlx else cuda.KEYS
        if (not isinstance(value, dict)
                or set(value) - optional != (MLX_CONFIG_KEYS if native_mlx else CONFIG_KEYS)):
            raise ValueError()
        if any(not isinstance(v, str) or not v or len(v) > 4096 or "\x00" in v
               or "\n" in v or "\r" in v for v in value.values()):
            raise ValueError()
        if native_mlx:
            if value["backend"] != "mlx":
                raise ValueError()
            narrator_routes.checked_policy_settings(value)
        elif not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value["distribution"]):
            raise ValueError()
        if not native_mlx and set(value) & cuda.KEYS:
            if not cuda.KEYS <= set(value) or any(not is_digest(value[k]) for k in cuda.KEYS - cuda.PATHS):
                raise ValueError()
            if any(not PurePosixPath(value[k]).is_absolute() for k in cuda.PATHS):
                raise ValueError()
            value["backend"] = "cuda"
        if not is_digest(value["model_sha256"]):
            raise ValueError()
        if any(not PurePosixPath(value[k]).is_absolute() for k in (MLX_PATHS if native_mlx else LINUX_PATHS)):
            raise ValueError()
        parent = Path(value["work_dir"])
        if not parent.is_absolute() or parent.resolve().is_relative_to(ROOT):
            raise ValueError()
        value["work_dir"] = str(parent.resolve() / "fitbaus-narrator-preview")
        return value
    except (OSError, ValueError, TypeError, RecursionError):
        raise NarratorUIError("Configure the private Narrator JSON as described in docs/NARRATOR.md.") from None


def source_summary(source, titles=None, has_cover=False):
    if source is None:
        return None
    labels = section_labels(source)
    return {"manifest_sha256": source["manifest_sha256"], "title": source["title"],
            "author": source["author"], "word_count": source["word_count"], "has_cover": has_cover,
            "sections": [{"index": r["index"], "word_count": r["word_count"],
                          "title": (titles or {}).get(r["index"], "Section %d" % (r["index"] + 1)),
                          "eligible": bool(r["text"].strip()) and (labels is not None or len(r["text"]) <= MAX_SECTION_CHARS),
                          "preview_eligible": bool(r["text"].strip()) and len(r["text"]) <= MAX_SECTION_CHARS,
                          "back_matter": labels[r["index"]]["back_matter"] if labels is not None else False}
                         for r in source["sections"]]}


def selected_section(source, digest, index):
    if source is None or digest != source["manifest_sha256"]:
        raise NarratorUIError("Source changed; select the EPUB again.", 409)
    if type(index) is not int or not 0 <= index < len(source["sections"]):
        raise NarratorUIError("Unknown source section.", 404)
    row = source["sections"][index]
    if not row["text"].strip() or len(row["text"]) > MAX_SECTION_CHARS:
        raise NarratorUIError("Choose a nonempty section within the preview size limit.")
    return row


def preview_plan(source, request, planner=PLANNER_V1):
    required = {"manifest_sha256", "section", "reviewed", "license"}
    if (not isinstance(request, dict) or set(request) not in (required, required | {"max_new"})
            or request["reviewed"] is not True or request["license"] is not True):
        raise NarratorUIError("Explicit source review and research-license acknowledgement are required.")
    budget = request.get("max_new", 1)
    if type(budget) is not int or not 1 <= budget <= MAX_PREVIEW_SEGMENTS:
        raise NarratorUIError("Choose between one and four new preview segments.")
    row = selected_section(source, request["manifest_sha256"], request["section"])
    review = review_template(source)
    for item in review["sections"]:
        if item["index"] == row["index"]:
            item.update(decision="include", reason="Operator reviewed selected section and findings for research preview.")
        else:
            item.update(decision="omit", reason="Operator selected only one section for research preview.")
    return review, create_plan(source, review, planner)


def audiobook_plan(source, request, planner=PLANNER_V1):
    required = {"manifest_sha256", "sections", "reviewed", "license"}
    if (not isinstance(request, dict) or set(request) != required
            or request["reviewed"] is not True or request["license"] is not True):
        raise NarratorUIError("Explicit section review and research-license acknowledgement are required.")
    indices = request["sections"]
    if (not isinstance(indices, list) or not indices
            or any(type(index) is not int for index in indices)):
        raise NarratorUIError("Select at least one source section.")
    ordered = sorted(set(indices))
    rows = {row["index"]: row for row in (source or {}).get("sections", [])}
    if (source is None or request["manifest_sha256"] != source["manifest_sha256"]
            or any(index not in rows for index in ordered)):
        raise NarratorUIError("Source changed; select the EPUB again.", 409)
    for index in ordered:
        row = rows[index]
        if not row["text"].strip() or (section_labels(source) is None and len(row["text"]) > MAX_SECTION_CHARS):
            raise NarratorUIError("Choose nonempty sections within the applicable audiobook size limit.")
    review = review_template(source)
    for item in review["sections"]:
        if item["index"] in ordered:
            item.update(decision="include", reason="Operator selected this section for the audiobook.")
        else:
            item.update(decision="omit", reason="Operator did not select this section for the audiobook.")
    return review, create_plan(source, review, planner)


def workbench_plan(config, source, review, legacy, *, restored=None, book=False, chapter_recovery=False):
    if cuda.enabled(config):
        if chapter_recovery:
            raise NarratorUIError("Legacy completed-chapter recovery cannot run on the CUDA route.", 409)
        modern = create_plan(source, review, PLANNER_V2)
        if restored is not None and restored != modern["plan_sha256"]:
            raise NarratorUIError("This saved project uses a different planner. Restore the original backend configuration.", 409)
        if narrator_routes.saved_job(config, legacy) is not None or narrator_routes.saved_job(config, modern) is not None:
            raise NarratorUIError("Existing narration checkpoints belong to another backend; original audio retained.", 409)
        if book:
            inventory = list_projects(config)
            if inventory["skipped"] or inventory["truncated"]:
                raise NarratorUIError("Saved project inventory is incomplete.", 409)
            if legacy["plan_sha256"] != modern["plan_sha256"] and any(
                    p["plan_sha256"] == legacy["plan_sha256"] for p in inventory["projects"]):
                raise NarratorUIError("A saved legacy project owns this selection; use its original backend configuration.", 409)
        return modern
    if chapter_recovery and restored is None:
        return legacy
    if restored == legacy["plan_sha256"]:
        return legacy
    if config.get("backend") != "mlx" and restored is None:
        return legacy
    try:
        modern = create_plan(source, review, PLANNER_V2)
    except SynthesisError:
        raise NarratorUIError("The selected source could not form a sentence-aware plan.") from None
    if chapter_recovery:
        if restored == modern["plan_sha256"]:
            raise NarratorUIError("Completed-chapter recovery supports legacy plans only.", 409)
        return legacy
    if restored == modern["plan_sha256"]:
        selected = modern
    elif config.get("backend") != "mlx":
        return legacy
    else:
        candidates = (legacy, modern)
        try:
            existing = {plan["plan_sha256"] for plan in candidates
                        if narrator_routes.saved_job(config, plan) is not None}
            if book:
                inventory = list_projects(config)
                if inventory.get("skipped") or inventory.get("truncated"):
                    raise SynthesisError("Saved project inventory is incomplete")
                existing.update(row["plan_sha256"] for row in inventory["projects"])
            matches = [plan for plan in candidates if plan["plan_sha256"] in existing]
        except (OSError, SynthesisError, ValueError, TypeError, KeyError, RecursionError):
            raise NarratorUIError("Saved narration identities could not be verified; planning refused.", 409) from None
        if len(matches) > 1:
            raise NarratorUIError("Multiple saved planner versions match this selection. Restore the intended project first.", 409)
        selected = matches[0] if matches else (modern if config.get("planner") == PLANNER_V2 else legacy)
    if selected["policy"] == PLANNER_V2:
        try:
            narrator_routes.policy_for(config, selected)
        except narrator_routes.RouteError as error:
            try:
                terminal = (book and config.get("backend") == "mlx"
                            and narrator_routes.saved_terminal_job(config, selected) is not None)
            except (OSError, ValueError, TypeError, RecursionError):
                raise NarratorUIError("Saved narration could not be verified; existing audio retained.", 409) from None
            if not terminal:
                raise NarratorUIError(str(error), 409) from None
    return selected


def workbench_selection(config, source, review, legacy, epub_raw, *, restored=None, book=False, chapter_recovery=False):
    enriched = "note_references" in source["extraction"]
    if cuda.enabled(config) and enriched:
        raise NarratorUIError("Note-aware narration remains on the MLX route.", 409)
    if section_labels(source) is not None and config.get("planner") == PLANNER_NOTES:
        raise NarratorUIError("Logical EPUB sections are not yet supported by the optional note-aware route. "
                              "Reimport the EPUB under the configured note-aware route to use legacy extraction.", 409)
    if not enriched and config.get("planner") != PLANNER_NOTES:
        return source, review, workbench_plan(config, source, review, legacy, restored=restored,
                                             book=book, chapter_recovery=chapter_recovery)
    if config.get("backend") != "mlx" and not enriched:
        raise NarratorUIError("Note-aware plans require the verified macOS MLX route.", 409)
    try:
        if not isinstance(epub_raw, bytes) or sha(epub_raw) != source["source_sha256"]:
            raise SynthesisError("Original EPUB identity changed")
        ordinary = prepare_epub(epub_raw) if enriched else source
        notes = prepare_epub(epub_raw, note_references=True)
        if enriched and notes != source:
            raise SynthesisError("Saved note reference evidence changed")
        for candidate in (ordinary, notes):
            checked_source(candidate)
            if (candidate["source_sha256"] != source["source_sha256"]
                    or candidate["sections"] != source["sections"]
                    or len(canonical(candidate)) > MAX_JSON_BYTES):
                raise SynthesisError("Source review differs from extracted EPUB")
        ordinary_review = {**review, "source_manifest_sha256": ordinary["manifest_sha256"]}
        note_review = {**review, "source_manifest_sha256": notes["manifest_sha256"]}
        choices = [(ordinary, ordinary_review, create_plan(ordinary, ordinary_review, PLANNER_V1)),
                   (ordinary, ordinary_review, create_plan(ordinary, ordinary_review, PLANNER_V2)),
                   (notes, note_review, create_plan(notes, note_review, PLANNER_NOTES))]
        exact = [choice for choice in choices if choice[2]["plan_sha256"] == restored]
        if chapter_recovery:
            if exact and exact[0][2]["policy"] != PLANNER_V1:
                raise NarratorUIError("Completed-chapter recovery supports legacy plans only.", 409)
            return choices[0]
        if exact:
            selected = exact[0]
        else:
            existing = {plan["plan_sha256"] for _, _, plan in choices
                        if narrator_routes.saved_job(config, plan) is not None}
            if book:
                inventory = list_projects(config)
                if inventory.get("skipped") or inventory.get("truncated"):
                    raise SynthesisError("Saved project inventory is incomplete")
                existing.update(row["plan_sha256"] for row in inventory["projects"])
            matches = [choice for choice in choices if choice[2]["plan_sha256"] in existing]
            if len(matches) > 1:
                raise NarratorUIError("Multiple saved planner versions match this selection. Restore the intended project first.", 409)
            selected = matches[0] if matches else next(
                choice for choice in choices if choice[2]["policy"] == config.get("planner", PLANNER_V1))
        if selected[2]["policy"] != PLANNER_V1:
            try:
                narrator_routes.policy_for(config, selected[2])
            except narrator_routes.RouteError:
                if not (book and config.get("backend") == "mlx"
                        and narrator_routes.saved_terminal_job(config, selected[2]) is not None):
                    raise
        return selected
    except NarratorUIError:
        raise
    except narrator_routes.RouteError as error:
        raise NarratorUIError(str(error), 409) from None
    except (OSError, SynthesisError, ValueError, TypeError, KeyError, StopIteration, RecursionError):
        raise NarratorUIError("Original EPUB or saved narration identities could not be verified; planning refused.", 409) from None


def assemble_audiobook(config, source, plan, result, epub_raw, *, progress=None):
    root = Path(config["work_dir"])
    if root.is_symlink() or root.resolve().is_relative_to(ROOT):
        raise SynthesisError("Invalid private audiobook workspace")
    completed = result.get("completed_segments")
    if (not is_digest(result.get("job_id")) or type(completed) is not int
            or completed != plan["segment_count"]):
        raise SynthesisError("Audiobook needs every planned segment")
    directory = root / "audiobooks" / result["job_id"]
    if directory.is_symlink() or directory.parent.is_symlink():
        raise SynthesisError("Invalid private audiobook directory")
    directory.mkdir(parents=True, exist_ok=True)
    titles, cover = epub_presentation(epub_raw, source)
    # The uncompressed program (~172 MB per audio hour) is only mastering input;
    # it is rebuilt from verified checkpoints on every assembly, so never retain it.
    program = directory / "program.wav"
    ranges = []

    def capture(segment, start, frames, digest):
        ranges.append(narrator_timeline.segment_range(segment, start, frames, digest))

    try:
        chapters, seconds = assemble_checkpoint_program(
            plan["segments"], lambda index: verified_audio(root, plan, result, index),
            program, titles, progress=progress, capture=capture)
        title = source.get("title") or "Untitled"
        author = source.get("author") or ""
        atomic_bytes(directory / "chapters.ffmeta", ffmetadata(title, author, chapters))
        cover_path = None
        if cover is not None:
            data, media = cover
            cover_path = directory / ("cover.jpg" if media == "image/jpeg" else "cover.png")
            atomic_bytes(cover_path, data)
        m4b_path = directory / "book.m4b"
        if m4b_path.is_symlink():
            raise SynthesisError("Invalid audiobook output")
        fd, temporary = tempfile.mkstemp(dir=directory, suffix=".m4b")
        os.close(fd)
        try:
            candidate = Path(temporary)
            mastering = master_m4b(require_ffmpeg(), program, directory / "chapters.ffmeta",
                                   cover_path, title, author, candidate,
                                   progress=progress, seconds=seconds)
            report_progress(progress, "finalize")
            with candidate.open("rb") as stream:
                digest, size = file_digest(stream)
            book = seal({"schema": MASTERED_BOOK_SCHEMA, "job_id": result["job_id"],
                         "plan_sha256": plan["plan_sha256"], "title": title, "author": author,
                         "chapters": chapters, "seconds": seconds, "m4b_sha256": digest,
                         "m4b_bytes": size, "peak_dbfs": PEAK_DBFS,
                         "chapter_pause_s": CHAPTER_PAUSE_S, "bitrate": BITRATE,
                         "mastering": mastering, "research_only": True, "synthesis_qualified": False}, "book_id")
            timeline = narrator_timeline.timeline_bytes(plan, book, ranges)
            timeline_path = directory / narrator_timeline.TIMELINE_NAME
            if timeline_path.is_symlink():
                raise SynthesisError("Invalid source timeline output")
            os.replace(candidate, m4b_path)
            atomic_bytes(timeline_path, timeline)
        finally:
            Path(temporary).unlink(missing_ok=True)
    finally:
        program.unlink(missing_ok=True)
    atomic_bytes(directory / "book.json", canonical(book))
    return directory, book


def persist(path, raw):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise SynthesisError("Invalid private preview destination")
    if path.exists():
        with path.open("rb") as stream:
            if stream.read(len(raw) + 1) != raw:
                raise SynthesisError("Existing preview input changed")
    else:
        atomic_bytes(path, raw)


def wsl_path(config, path):
    result = subprocess.run(["wsl.exe", "--distribution", config["distribution"], "--exec",
                             "wslpath", "-a", "-u", str(path)], capture_output=True,
                            timeout=20, check=True)
    value = result.stdout.decode("utf-8").strip()
    if not PurePosixPath(value).is_absolute() or "\n" in value or "\x00" in value:
        raise SynthesisError("Cannot resolve shared WSL path")
    return value


STOP_REQUEST = "stop-request"


def stop_request_path(config, plan):
    return Path(config["work_dir"]) / "inputs" / plan["plan_sha256"] / STOP_REQUEST


def command_for(config, directory, max_new=1, progress=False):
    if config.get("narration_policy"):
        return narrator_routes.policy_command(config, directory, max_new, progress, directory / STOP_REQUEST, ROOT)
    if config.get("backend") == "mlx":
        prefix = ["/usr/bin/env", "PYTHONPATH=" + str(ROOT),
                  "HF_HUB_OFFLINE=1", "TRANSFORMERS_OFFLINE=1"]
        if progress:
            prefix += ["FITBAUS_NARRATOR_PROGRESS_MODEL=" + config["model_sha256"],
                       "FITBAUS_NARRATOR_STOP_FILE=" + str(directory / STOP_REQUEST)]
            if config.get("expected_job_id"):
                prefix += ["FITBAUS_NARRATOR_EXPECTED_JOB=" + config["expected_job_id"]]
        prefix += [config["python"], "-B", "-m", "transcriber.narrator_mlx", "research-run"]
        for name in ("source", "review", "plan"):
            prefix += ["--" + name, str(directory / (name + ".json"))]
        for name in ("profile", "reference_audio", "reference_text", "model", "model_sha256"):
            prefix += ["--" + name.replace("_", "-"), config[name]]
        return prefix + ["--work-dir", str(directory.parent.parent),
                         "--max-new", str(max_new), "--accept-research-license"]
    prefix = ["wsl.exe", "--distribution", config["distribution"],
              "--cd", wsl_path(config, ROOT), "--exec"]
    if progress:
        prefix += ["/usr/bin/env", "FITBAUS_NARRATOR_PROGRESS_MODEL=" + config["model_sha256"],
                   "FITBAUS_NARRATOR_STOP_FILE=" + wsl_path(config, directory) + "/" + STOP_REQUEST]
    if progress and config.get("expected_job_id"):
        prefix += ["FITBAUS_NARRATOR_EXPECTED_JOB=" + config["expected_job_id"]]
    prefix += [config["python"], "-B", "-m", "transcriber.narrator_breeze", "research-run"]
    for name in ("source", "review", "plan"):
        prefix += ["--" + name, wsl_path(config, directory / (name + ".json"))]
    for name in ("profile", "reference_audio", "reference_text", "breeze_checkout", "model", "model_sha256"):
        prefix += ["--" + name.replace("_", "-"), config[name]]
    return prefix + ["--work-dir", wsl_path(config, directory.parent.parent),
                     "--max-new", str(max_new), "--accept-research-license"]


PROGRESS_PREFIX = b"FITBAUS_NARRATOR_PROGRESS "


def write_failure_tail(path, tail, returncode):
    if path is None:
        return False
    try:
        path = Path(path)
        if (path.parent.is_symlink() or path.is_symlink()
                or (path.exists() and not path.is_file())):
            return False
        header = f"Breeze process exit code: {returncode}\n".encode("ascii")
        atomic_bytes(path, header + tail[-MAX_OUTPUT_TAIL:])
        return True
    except (OSError, ValueError):
        return False


def breeze_failure(tail, returncode):
    if b"Saved narration job identity changed; resume refused" in tail:
        return NarratorUIError("Saved narration job identity changed; restore the original model, reference and runtime to resume.", 409)
    if b"Local verification unavailable" in tail:
        return NarratorUIError("Local verification is unavailable, so narration paused. Accepted audio is retained. "
                               "Check the configured verifier_python and its offline model, then resume.", 409)
    if b"already has saved narration under" in tail:
        return NarratorUIError("This book already has saved narration under another generation route. "
                               "Existing audio is retained; continue it with its original settings.", 409)
    if b"GPU is reserved by" in tail or b"Narration job is already owned by another runner" in tail:
        return NarratorUIError("GPU or narration job is reserved by another workload. Wait for it to finish. If the "
                               "reservation was left behind by a restart, release it with "
                               "python -m transcriber.gpu_ownership recover.", 409)
    causes = (
        ((b"Breeze reached a generation limit; segment not committed",
          b"Breeze generation ended at an unsupported token limit",
          b"B1 reference and text exhaust the generation context"),
         "Breeze reached its generation limit on a segment. Existing checkpoints are retained."),
        ((b"Completed audio checkpoint is corrupt", b"Live progress requires contiguous retained checkpoints"),
         "Saved narration checkpoints failed integrity or continuity verification. Existing files were retained."),
        ((b"B1 reference verification failed",),
         "B1 reference verification failed. Restore the original reference files."),
        ((b"Local checkpoint does not match operator-bound model identity",),
         "The local Breeze model no longer matches its configured identity."),
        ((b"Job audio storage limit reached", b"Retained job audio exceeds storage limit"),
         "Narration checkpoint storage limit reached. Existing audio is retained."),
        ((b"Segment audio duration outside bounds", b"Segment audio is truncated or silent",
          b"Invalid Breeze audio chunk", b"Invalid or oversized segment audio",
          b"Expected 24 kHz mono PCM16 WAV", b"Invalid segment WAV"),
         "Breeze produced invalid or out-of-bounds segment audio. That segment was not committed."),
        ((b"CUDA out of memory", b"torch.OutOfMemoryError"),
         "CUDA ran out of memory. Existing narration checkpoints are retained."),
        ((b"No space left on device", b"Disk quota exceeded"),
         "The local narration storage is full or its quota has been exceeded."),
        ((b"CUDA eager inference is required",),
         "Breeze requires a working CUDA runtime in WSL."),
    )
    for markers, message in causes:
        if any(marker in tail for marker in markers):
            return NarratorUIError(message)
    return NarratorUIError(f"Breeze exited with code {returncode}. Existing checkpoints were not removed. Check the private runtime diagnostic.")


def run_command(command, progress=None, *, failure_log=None, progress_prefix=PROGRESS_PREFIX):
    tail = b""
    line = b""
    overflow = False
    observer_error = None
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        while True:
            block = process.stdout.read1(4096)
            if not block:
                break
            tail = (tail + block)[-MAX_OUTPUT_TAIL:]
            if progress is None:
                continue
            parts = block.split(b"\n")
            for index, part in enumerate(parts):
                if not overflow:
                    if len(line) + len(part) > MAX_OUTPUT_TAIL:
                        overflow = True
                        line = b""
                    else:
                        line += part
                if index == len(parts) - 1:
                    continue
                if not overflow and line.startswith(progress_prefix) and observer_error is None:
                    try:
                        progress(json.loads(line[len(progress_prefix):]))
                    except Exception as error:
                        observer_error = error
                line = b""
                overflow = False
        result = process.wait()
    if observer_error is not None:
        write_failure_tail(failure_log, tail, result)
        raise SynthesisError("Invalid Narrator progress report") from observer_error
    if result:
        logged = write_failure_tail(failure_log, tail, result)
        error = breeze_failure(tail, result)
        hint = (" Private diagnostic saved as inputs/<plan identity>/breeze-last-failure.log in the Narrator workspace."
                if logged else " Private diagnostic could not be saved.")
        raise NarratorUIError(str(error) + hint, error.status)
    for line in reversed(tail.splitlines()):
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict) and is_digest(value.get("job_id")):
            return value
    raise SynthesisError("Missing Breeze completion report")


def verified_audio(root, plan, result, index):
    job_id = result.get("job_id")
    completed = result.get("completed_segments")
    if (not is_digest(job_id) or type(completed) is not int
            or not 0 <= completed <= plan["segment_count"]
            or type(index) is not int or not 0 <= index < completed):
        raise SynthesisError("Invalid preview checkpoint identity")
    directory = root / "narrator-research" / job_id
    if directory.is_symlink() or directory.parent.is_symlink():
        raise SynthesisError("Invalid private job directory")
    job = read_object(directory / "job.json", 16384)
    if (job.get("job_id") != job_id or job.get("plan_sha256") != plan["plan_sha256"]
            or job.get("segment_count") != plan["segment_count"]
            or job.get("adapter_sha256") != result.get("adapter_sha256")
            or not is_digest(job.get("adapter_sha256"))
            or job.get("research_only") is not True
            or seal({k: v for k, v in job.items() if k != "job_id"}, "job_id") != job):
        raise SynthesisError("Preview job metadata changed")
    if job.get("schema") in VERSIONED_JOB_SCHEMAS:
        try:
            sealed = sealed_job(job, job_id)
            narrator_routes.retained_policy(directory, sealed)
            found = verified_segment(directory, sealed, plan["segments"][index])
        except SynthesisError:
            found = None
        if found is None:
            raise SynthesisError("Preview audio checkpoint changed")
        return found[0]
    stem = f"{index:06d}"
    raw = bounded_audio(directory / (stem + ".wav"))
    marker = read_object(directory / (stem + ".json"), 16384)
    if canonical(marker) != canonical(checkpoint(job_id, plan["segments"][index], raw)):
        raise SynthesisError("Preview audio checkpoint changed")
    return raw


MLX_PERFORMANCE_KEYS = {"worker_s", "model_hash_s", "model_load_s", "generation_s",
                        "wav_encode_s", "renderer_other_s", "checkpoint_and_validation_s"}


def save_mlx_performance(directory, result, subprocess_s):
    performance = result.get("mlx_performance")
    generated = result.get("generated_segments")
    completed = result.get("completed_segments")
    if (not isinstance(performance, dict) or set(performance) != MLX_PERFORMANCE_KEYS
            or any(type(value) not in (float, int) or not 0 <= value <= subprocess_s
                   or not math.isfinite(value) for value in performance.values())
            or type(generated) is not int or type(completed) is not int
            or not 0 < generated <= completed or not is_digest(result.get("job_id"))):
        return
    path = directory / ("mlx-performance-" + result["job_id"] + "-%06d.json" % completed)
    if directory.is_symlink() or path.is_symlink() or (path.exists() and not path.is_file()):
        return
    report = {"schema": "fitbaus.mlx-performance/v1", "job_id": result["job_id"],
              "first_segment": completed - generated, "completed_segments": completed,
              "generated_segments": generated, "subprocess_s": subprocess_s,
              **performance}
    try:
        atomic_bytes(path, canonical(report))
    except OSError:
        return


def render_preview(config, source, review, plan, max_new=1, progress=None, *, epub_raw=None):
    root = Path(config["work_dir"])
    if root.is_symlink() or root.resolve().is_relative_to(ROOT):
        raise SynthesisError("Invalid private preview workspace")
    inputs = root / "inputs"
    directory = inputs / plan["plan_sha256"]
    if inputs.is_symlink() or directory.is_symlink():
        raise SynthesisError("Invalid preview input directory")
    try:
        policy = narrator_routes.policy_for(config, plan)
    except narrator_routes.RouteError as error:
        raise NarratorUIError(str(error), 409) from None
    if policy:
        config = {**config, "narration_policy": policy}
    if narrator_routes.note_aware(policy):
        if (not isinstance(epub_raw, bytes) or not 0 < len(epub_raw) <= MAX_SOURCE_BYTES
                or sha(epub_raw) != source["source_sha256"] or sha(epub_raw) != plan["source_sha256"]):
            raise SynthesisError("Note-aware narration requires the original verified EPUB")
    directory.mkdir(parents=True, exist_ok=True)
    if narrator_routes.note_aware(policy):
        persist(directory / narrator_routes.ORIGINAL_EPUB, epub_raw)
    for name, value in (("source", source), ("review", review), ("plan", plan)):
        persist(directory / (name + ".json"), canonical(value))
    started = time.perf_counter()
    result = run_command(command_for(config, directory, max_new, progress is not None), progress,
                         failure_log=directory / "breeze-last-failure.log")
    subprocess_s = time.perf_counter() - started
    if policy:
        state = narrator_routes.checked_result(root, plan, config, result)
        return root, {**result, "accepted_segments": state["accepted"]}
    completed = result.get("completed_segments")
    if (result.get("research_only") is not True or result.get("synthesis_qualified") is not False
            or result.get("model_sha256") != config["model_sha256"]
            or type(completed) is not int or not 1 <= completed <= plan["segment_count"]
            or result.get("segment_count") != plan["segment_count"]):
        raise SynthesisError("Invalid Breeze completion report")
    verified_audio(root, plan, result, completed - 1)
    if config.get("backend") == "mlx":
        save_mlx_performance(directory, result, subprocess_s)
    return root, result


def recover_completed_chapters(config, source, review, plan, original_job_id):
    if not is_digest(original_job_id):
        raise SynthesisError("Invalid recovery job identity")
    root = Path(config["work_dir"])
    jobs = root / "narrator-research"
    original_dir = jobs / original_job_id
    inputs = root / "inputs"
    if any(path.is_symlink() for path in (root, jobs, original_dir, inputs)):
        raise SynthesisError("Invalid recovery workspace")
    original = read_object(original_dir / "job.json", 16384)
    keys = {"schema", "plan_sha256", "reference_profile_sha256", "adapter_sha256",
            "segment_count", "research_only", "synthesis_qualified", "job_id"}
    if (not isinstance(original, dict) or set(original) != keys
            or original["schema"] != JOB_SCHEMA or original["job_id"] != original_job_id
            or not all(is_digest(original[key]) for key in
                       ("plan_sha256", "reference_profile_sha256", "adapter_sha256"))
            or type(original["segment_count"]) is not int
            or original["research_only"] is not True or original["synthesis_qualified"] is not False
            or seal({key: value for key, value in original.items() if key != "job_id"}, "job_id") != original):
        raise SynthesisError("Invalid original recovery job")
    original_inputs = inputs / original["plan_sha256"]
    if original_inputs.is_symlink():
        raise SynthesisError("Invalid original recovery plan directory")
    old_plan = read_object(original_inputs / "plan.json", MAX_JSON_BYTES)
    if not isinstance(old_plan, dict) or not isinstance(old_plan.get("segments"), list):
        raise SynthesisError("Invalid original recovery plan")
    try:
        original_sections = sorted({segment["section_index"] for segment in old_plan["segments"]})
        _, rebuilt = audiobook_plan(source, {"manifest_sha256": source["manifest_sha256"],
                                            "sections": original_sections, "reviewed": True, "license": True})
    except (KeyError, TypeError, ValueError):
        raise SynthesisError("Original recovery plan cannot be reproduced") from None
    if (rebuilt != old_plan or original["plan_sha256"] != rebuilt["plan_sha256"]
            or original["segment_count"] != rebuilt["segment_count"]):
        raise SynthesisError("Original recovery plan changed")
    selected = {segment["section_index"] for segment in plan["segments"]}
    if not selected or not selected < set(original_sections):
        raise SynthesisError("Recovery requires a strict subset of the original chapters")
    old_segments = [segment for segment in rebuilt["segments"] if segment["section_index"] in selected]
    if (len(old_segments) != plan["segment_count"]
            or any({**old, "index": new["index"]} != new
                   for old, new in zip(old_segments, plan["segments"]))):
        raise SynthesisError("Selected chapter segment identities changed")
    if create_plan(source, review) != plan:
        raise SynthesisError("Recovery selection does not match the reviewed source")
    original_report = {"job_id": original_job_id, "adapter_sha256": original["adapter_sha256"],
                       "completed_segments": original["segment_count"]}
    target = seal({**{key: value for key, value in original.items() if key != "job_id"},
                   "plan_sha256": plan["plan_sha256"], "segment_count": plan["segment_count"]}, "job_id")
    target_dir = jobs / target["job_id"]
    target_inputs = inputs / plan["plan_sha256"]
    if target_dir.is_symlink() or target_inputs.is_symlink():
        raise SynthesisError("Invalid recovered job destination")
    total_frames = total_bytes = 0
    for old in old_segments:
        raw = verified_audio(root, rebuilt, original_report, old["index"])
        marker = checkpoint(original_job_id, old, raw)
        total_frames += marker["frames"]
        total_bytes += marker["audio_bytes"]
        if total_bytes > MAX_JOB_AUDIO_BYTES:
            raise SynthesisError("Recovered audio exceeds checkpoint storage limit")
    target_inputs.mkdir(parents=True, exist_ok=True)
    for name, value in (("source", source), ("review", review), ("plan", plan)):
        persist(target_inputs / (name + ".json"), canonical(value))
    with job_lock(target_dir):
        job_path = target_dir / "job.json"
        if job_path.exists() or job_path.is_symlink():
            if read_object(job_path, 16384) != target:
                raise SynthesisError("Recovered job metadata conflicts")
        else:
            if any(path.name != "job.lock" for path in target_dir.iterdir()):
                raise SynthesisError("Unexpected files in recovered job destination")
            atomic_bytes(job_path, canonical(target))
        for old, new in zip(old_segments, plan["segments"]):
            raw = verified_audio(root, rebuilt, original_report, old["index"])
            stem = f'{new["index"]:06d}'
            audio = target_dir / (stem + ".wav")
            marker_path = target_dir / (stem + ".json")
            marker = checkpoint(target["job_id"], new, raw)
            if marker_path.exists() or marker_path.is_symlink():
                if (read_object(marker_path, 16384) != marker
                        or bounded_audio(audio) != raw):
                    raise SynthesisError("Recovered checkpoint conflicts with existing audio")
            else:
                if audio.exists() or audio.is_symlink():
                    if bounded_audio(audio) != raw:
                        raise SynthesisError("Uncommitted recovered audio conflicts")
                else:
                    atomic_bytes(audio, raw)
                atomic_bytes(marker_path, canonical(marker))
    return {"job_id": target["job_id"], "adapter_sha256": target["adapter_sha256"],
            "completed_segments": plan["segment_count"], "segment_count": plan["segment_count"],
            "audio_frames": total_frames, "reused_segments": plan["segment_count"],
            "generated_segments": 0}


def restored_progress(config, plan, source, titles):
    if cuda.enabled(config) and plan["policy"] == PLANNER_V2:
        return cuda.restored(config, plan, source, titles)
    root = Path(config["work_dir"])
    directory = root / "narrator-research"
    if root.is_symlink() or directory.is_symlink():
        raise SynthesisError("Invalid saved narration workspace")
    if not directory.exists():
        return None
    candidates = []
    with os.scandir(directory) as entries:
        for index, entry in enumerate(entries):
            if index >= 512:
                raise SynthesisError("Saved narration discovery limit reached")
            if not is_digest(entry.name) or not entry.is_dir(follow_symlinks=False):
                continue
            folder = directory / entry.name
            try:
                job = read_object(folder / "job.json", 16384)
            except (OSError, ValueError, TypeError, RecursionError):
                continue
            if not isinstance(job, dict) or job.get("plan_sha256") != plan["plan_sha256"]:
                continue
            try:
                sealed_job(job, entry.name)
            except JobIdentityError:
                raise SynthesisError("Saved narration metadata changed") from None
            if job["segment_count"] != plan["segment_count"]:
                raise SynthesisError("Saved narration metadata changed")
            try:
                record, _ = record_for(config, entry.name)
                if record["plan_sha256"] == plan["plan_sha256"]:
                    stream, _ = open_verified(config, entry.name, record)
                    stream.close()
                    continue
            except (OSError, ValueError, TypeError, RecursionError):
                pass
            completed = frames = size = 0
            missing = False
            review = []
            if job["schema"] != JOB_SCHEMA:
                narrator_routes.retained_policy(folder, job)
                state = job_state(folder, job, plan)
                done_set = set(state["accepted"])
                review = state["needs_review"]
                completed, frames, size = len(done_set), state["audio_frames"], state["audio_bytes"]
                if size > MAX_JOB_AUDIO_BYTES:
                    raise SynthesisError("Saved narration exceeds checkpoint storage limit")
            for segment in plan["segments"] if job["schema"] == JOB_SCHEMA else ():
                stem = f'{segment["index"]:06d}'
                marker = folder / (stem + ".json")
                if not marker.exists() and not marker.is_symlink():
                    missing = True
                    continue
                if missing:
                    raise SynthesisError("Saved narration checkpoints are not contiguous")
                raw = bounded_audio(folder / (stem + ".wav"))
                actual = checkpoint(entry.name, segment, raw)
                if canonical(read_object(marker, 16384)) != canonical(actual):
                    raise SynthesisError("Saved narration checkpoint changed")
                completed += 1
                frames += actual["frames"]
                size += actual["audio_bytes"]
                if size > MAX_JOB_AUDIO_BYTES:
                    raise SynthesisError("Saved narration exceeds checkpoint storage limit")
            if completed or review:
                counts = {}
                for segment in plan["segments"]:
                    section = segment["section_index"]
                    total, done = counts.get(section, (0, 0))
                    finished = (segment["index"] < completed if job["schema"] == JOB_SCHEMA
                                else segment["index"] in done_set)
                    counts[section] = (total + 1, done + int(finished))
                words = {row["index"]: row["word_count"] for row in source["sections"]}
                sections = [{"index": section, "title": titles.get(section, "Section %d" % (section + 1)),
                             "word_count": words.get(section, 0), "segment_count": total,
                             "completed_segments": done}
                            for section, (total, done) in sorted(counts.items())]
                candidates.append({"job_id": entry.name, "state": "interrupted",
                                   "completed_segments": completed, "segment_count": plan["segment_count"],
                                   "audio_seconds": frames / 24000, "audio_frames": frames,
                                   "adapter_sha256": job["adapter_sha256"], "sections": sections,
                                   "eta_s": None, "elapsed_s": None, "book": None, "delivery": "local",
                                   "selection": sorted(counts), "route": job_route(job),
                                   "needs_review_segments": review,
                                   "accepted_segments": sorted(done_set) if job["schema"] != JOB_SCHEMA else None})
    if len(candidates) > 1:
        raise SynthesisError("Multiple saved narration identities match this project")
    return candidates[0] if candidates else None


BOOK_STATES = ("checking", "running", "pausing", "paused", "cancelling", "assembling", "ready", "failed", "cancelled",
               "needs_review")


def synthesis_active_seconds(book, now):
    active = book.get("active_seconds", 0)
    started = book.get("batch_started")
    return active + (max(0, now - started) if started is not None else 0)


def synthesis_metrics(book, now):
    sample = book.get("synthesis_sample")
    active = synthesis_active_seconds(book, now)
    remaining = book["plan"]["segment_count"] - book["completed"] - len(book.get("flagged", ()))
    output = {"eta_s": None, "synthesis_active_s": round(active, 1),
              "segments_per_minute": None, "audio_realtime_factor": None,
              "eta_state": "inactive"}
    if book["state"] != "running" or remaining <= 0:
        return output
    output["eta_state"] = "measuring"
    if not sample or sample["segments"] < 3 or sample["active_s"] <= 0:
        return output
    mean = sample["active_s"] / sample["segments"]
    if active - sample["active_s"] > max(120, 3 * mean):
        output["eta_state"] = "stale"
        return output
    frames = sample.get("frames")
    frame_time = sample.get("frame_active_s", sample["active_s"])
    output.update(eta_state="estimated",
                  eta_s=round(mean * remaining, 1),
                  segments_per_minute=round(60 / mean, 2),
                  audio_realtime_factor=(round(frames / 24000 / frame_time, 2)
                                         if frames is not None and frame_time > 0 else None))
    return output


class NarratorWorkbench:
    def __init__(self):
        self.lock = threading.RLock()
        self.delivery_lock = threading.Lock()
        self.source = None
        self.epub_raw = None
        self.titles = {}
        self.cover = None
        self.running = False
        self.result = None
        self.state = "idle"
        self.error = None
        self.book = None
        self.recovery = None
        self.recovery_error = None
        self.restored_plan_sha256 = None
        self.restored_sections = None
        self.restored_intent = None
        self.restored_mastered = False

    def book_status(self):
        book = self.book
        if book is None:
            return None
        plan = book["plan"]
        completed = book["completed"]
        accepted = book.get("accepted")
        counts = {}
        for segment in plan["segments"]:
            total, done = counts.get(segment["section_index"], (0, 0))
            finished = segment["index"] in accepted if accepted is not None else segment["index"] < completed
            counts[segment["section_index"]] = (total + 1, done + int(finished))
        words = {row["index"]: row["word_count"] for row in book["source"]["sections"]}
        sections = [{"index": index, "word_count": words.get(index, 0),
                     "title": self.titles.get(index, "Section %d" % (index + 1)),
                     "completed_segments": done, "segment_count": total}
                    for index, (total, done) in sorted(counts.items())]
        now = time.monotonic()
        elapsed = round(book.get("ended", now) - book["started"], 1)
        output = {"job_id": book.get("job_id"), "project_id": book.get("project_id"), "state": book["state"],
                  "error": book["error"], "completed_segments": completed,
                  "segment_count": plan["segment_count"], "sections": sections,
                  "elapsed_s": elapsed, **synthesis_metrics(book, now),
                  "audio_seconds": round(book.get("audio_frames", 0) / 24000, 1),
                  "book": book["assembled"], "delivery": book.get("delivery", "local"),
                  "mastering_progress": book.get("mastering_progress"),
                  "delivery_progress": book.get("delivery_progress"),
                  "policy": book.get("policy"), "needs_review_segments": len(book.get("flagged", ())),
                  "review": book.get("review_passages"),
                  "regenerating": sorted(book.get("regenerating", ())),
                  "reviewed": sorted(book.get("reviewed", ())),
                  "experimental_preview_available": self.experimental_preview_available(book),
                  "experimental_preview": book.get("experimental_preview"),
                  "local_edition_available": narrator_local_edition.available(book),
                  "local_edition": book.get("local_edition")}
        return output

    def status(self):
        try:
            config = read_config() or {}
            configuration = None
        except NarratorUIError as error:
            config = {}
            configuration = str(error)
        with self.lock:
            output = None
            if self.result:
                _, plan, result = self.result
                index = result["completed_segments"] - 1
                output = {"job_id": result["job_id"], "section": plan["segments"][index]["section_index"],
                          "index": index, "text": plan["segments"][index]["text"],
                          "completed_segments": result["completed_segments"],
                          "segment_count": plan["segment_count"],
                          "segments": [{"index": s["index"], "text": s["text"]}
                                       for s in plan["segments"][:result["completed_segments"]]]}
            audiobook = self.book_status()
            state, error = self.state, self.error
            if audiobook is not None:
                state = {"checking": "Checking saved audio", "running": "Creating audiobook · GPU", "paused": "Audiobook paused",
                         "pausing": "Pausing after current segment", "cancelling": "Cancelling after current segment",
                         "assembling": "Mastering audiobook", "ready": "Audiobook ready",
                         "failed": "Audiobook failed",
                         "cancelled": "Audiobook cancelled",
                         "needs_review": "Audiobook needs passage review"}[audiobook["state"]]
                if audiobook["delivery"] == "transferring":
                    state = "Delivering audiobook"
                if (audiobook.get("experimental_preview") or {}).get("state") == "building":
                    state = "Assembling experimental listening preview"
                if (audiobook.get("local_edition") or {}).get("state") in ("preparing", "building"):
                    state = "Preparing local edition" if audiobook["local_edition"]["state"] == "preparing" else "Mastering local edition"
                error = audiobook["error"]
                if self.book and cuda.enabled(self.book["config"]) and audiobook["state"] == "running":
                    state = "Creating audiobook · CUDA"
            return {"source": source_summary(self.source, self.titles, self.cover is not None), "running": self.running,
                    "state": state, "error": error,
                    "configuration_error": configuration, "backend": config.get("backend", "legacy"), "preview": output,
                    "automatic_delivery_configured": destination_identity() is not None,
                    "audiobook": audiobook, "recovery": self.recovery,
                    "recovery_error": self.recovery_error,
                    "restored_sections": self.restored_sections,
                    "restored_intent": self.restored_intent, "restored_mastered": self.restored_mastered}

    def prepare(self, raw):
        if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_UPLOAD_BYTES:
            raise NarratorUIError("Invalid EPUB upload.", 413)
        with self.lock:
            if self.running:
                raise NarratorUIError("Wait for the current Narrator job to finish.", 409)
            try:
                source = prepare_epub(raw)
                try:
                    note_route = read_config().get("planner") == PLANNER_NOTES
                except NarratorUIError:
                    note_route = False
                if not note_route:
                    source = logical_epub(raw, source, mode=MODE_V3)
                checked_source(source)
                if len(canonical(source)) > MAX_JSON_BYTES:
                    raise SynthesisError("Source manifest exceeds preview limit")
            except (SourcePreparationError, SynthesisError, ValueError, RecursionError):
                raise NarratorUIError("EPUB extraction failed or exceeded the preview limits.") from None
            self.source = source
            self.epub_raw = raw
            self.titles, self.cover = epub_presentation(raw, source)
            self.result = None
            self.state = "idle"
            self.error = None
            self.book = None
            self.recovery = self.recovery_error = self.restored_plan_sha256 = self.restored_sections = None
            self.restored_intent = None
            self.restored_mastered = False
            return source_summary(source, self.titles, self.cover is not None)

    def clear_source(self, request):
        if (not isinstance(request, dict) or set(request) != {"manifest_sha256"}
                or not is_digest(request["manifest_sha256"])):
            raise NarratorUIError("Invalid loaded EPUB identity.")
        if not self.delivery_lock.acquire(blocking=False):
            raise NarratorUIError("Wait for audiobook delivery or verification to finish.", 409)
        try:
            with self.lock:
                if self.running:
                    raise NarratorUIError("Wait for the current Narrator job to finish.", 409)
                if self.source is None or self.source["manifest_sha256"] != request["manifest_sha256"]:
                    raise NarratorUIError("The loaded EPUB changed. Refresh and try again.", 409)
                self.source = self.epub_raw = self.cover = None
                self.titles = {}
                self.result = self.book = self.error = None
                self.recovery = self.recovery_error = None
                self.restored_plan_sha256 = self.restored_sections = None
                self.restored_intent = None
                self.restored_mastered = False
                self.state = "idle"
                return {"cleared": True}
        finally:
            self.delivery_lock.release()

    def cover_image(self, digest):
        with self.lock:
            if self.source is None or digest != self.source["manifest_sha256"] or self.cover is None:
                raise NarratorUIError("Cover unavailable.", 404)
            return self.cover

    def section(self, digest, index):
        with self.lock:
            return dict(selected_section(self.source, digest, index))

    def start(self, request):
        with self.lock:
            if self.running:
                raise NarratorUIError("A Narrator preview is already running.", 409)
            try:
                review, plan = preview_plan(self.source, request)
            except SynthesisError:
                raise NarratorUIError("The selected source could not form a valid preview plan.") from None
            config = read_config()
            self.require_clean_storage(config)
            source, review, plan = workbench_selection(config, self.source, review, plan, self.epub_raw)
            self.running = True
            self.state = "running"
            self.error = None
            self.result = None
            worker = threading.Thread(target=self.run,
                                      args=(config, source, review, plan, request.get("max_new", 1)),
                                      daemon=False)
            try:
                worker.start()
            except RuntimeError:
                self.running = False
                self.state = "failed"
                raise NarratorUIError("Cannot start the local preview worker.", 500) from None

    def run(self, config, source, review, plan, max_new=1):
        result = None
        error = None
        try:
            if cuda.enabled(config):
                root = Path(config["work_dir"])
                cuda.persist_inputs(config, source, review, plan, self.epub_raw)
                state = cuda.scan(config, plan)
                if state is None or state["processed"] < plan["segment_count"]:
                    stop_request_path(config, plan).unlink(missing_ok=True)
                    state = cuda.execute(config, plan, state["job_id"] if state else None, max_new, None)
                report = {"job_id": state["job_id"], "completed_segments": len(state["accepted"]),
                          "accepted_segments": state["accepted"], "needs_review_segments": state["flagged"],
                          "segment_count": plan["segment_count"], "cuda_preview": True}
            else:
                original = {"epub_raw": self.epub_raw} if plan["policy"] == PLANNER_NOTES else {}
                root, report = render_preview(config, source, review, plan, max_new, **original)
            accepted = report.get("accepted_segments")
            if accepted is not None and (report["needs_review_segments"] or not accepted
                                         or accepted != list(range(len(accepted)))):
                raise NarratorUIError("The preview passage did not pass verification and needs review. "
                                      "Its attempts are kept; no audio was accepted for it.")
            result = (root, plan, report)
        except NarratorUIError as failure:
            error = str(failure)
        except Exception:
            error = "Preview failed; check the local runtime and GPU reservation."
        finally:
            with self.lock:
                self.result = result
                self.error = error
                self.state = "ready" if result else "failed"
                self.running = False

    def audio(self, job, index):
        with self.lock:
            if self.result is None:
                raise NarratorUIError("Preview audio unavailable.", 404)
            root, plan, result = self.result
            if (job != result["job_id"] or type(index) is not int
                    or not 0 <= index < result["completed_segments"]):
                raise NarratorUIError("Preview audio unavailable.", 404)
            try:
                if result.get("cuda_preview"):
                    config = read_config()
                    if not cuda.enabled(config) or Path(config["work_dir"]) != root:
                        raise SynthesisError("CUDA preview configuration changed")
                    return cuda.run_bridge(config, plan, job, "preview", index=index)
                return verified_audio(root, plan, result, index)
            except (OSError, SynthesisError, ValueError):
                raise NarratorUIError("Preview audio failed integrity verification.", 404) from None

    def create(self, request, *, api_target=None, api_sender=None):
        with self.lock:
            if self.running:
                raise NarratorUIError("A Narrator job is already running.", 409)
            if not isinstance(request, dict):
                raise NarratorUIError("Invalid audiobook request.")
            recovery_job = request.get("recover_from_job")
            if "recover_from_job" in request and not is_digest(recovery_job):
                raise NarratorUIError("Invalid completed-chapter recovery identity.")
            automatic = request.get("deliver_to_abs", False)
            if type(automatic) is not bool:
                raise NarratorUIError("Invalid automatic delivery approval.")
            if api_target is not None and (not automatic or api_sender is None):
                raise NarratorUIError("Invalid API delivery approval.")
            destination = destination_identity() if automatic and api_target is None else None
            if automatic and destination is None and api_target is None:
                raise NarratorUIError("Configure the private Audiobookshelf destination first.")
            try:
                review, plan = audiobook_plan(self.source, {k: v for k, v in request.items() if k not in ("deliver_to_abs", "recover_from_job")})
            except SynthesisError:
                raise NarratorUIError("The selected sections could not form a valid audiobook plan.") from None
            config = read_config()
            self.require_clean_storage(config)
            source, review, plan = workbench_selection(config, self.source, review, plan, self.epub_raw,
                                                        restored=self.restored_plan_sha256, book=True,
                                                        chapter_recovery=recovery_job is not None)
            if recovery_job is None and plan["plan_sha256"] == self.restored_plan_sha256:
                if self.recovery_error:
                    raise NarratorUIError(self.recovery_error, 409)
                if self.recovery:
                    config = {**config, "expected_job_id": self.recovery["job_id"]}
            epub_raw = self.epub_raw
            try:
                outputs = list_books(config)
                if outputs["truncated"]:
                    raise NarratorUIError("Audiobook inventory is incomplete; creation refused.", 409)
                if any(row["plan_sha256"] == plan["plan_sha256"] for row in outputs["books"]):
                    raise NarratorUIError("This selection already has a mastered audiobook. Continue from the Library.", 409)
                project = save_project(config, source, plan, epub_raw)
                intent = lifecycle.save_intent(config, project, destination, api_target, recovery_job)
                recovery_job = intent["recovery_job"]
            except NarratorUIError:
                raise
            except (OSError, SynthesisError, ValueError, TypeError, KeyError):
                raise NarratorUIError("Cannot save the private production plan or its destination.") from None
            self.running = True
            self.state = "running"
            self.error = None
            self.book = {"config": config, "source": source, "epub_raw": epub_raw,
                         "review": review, "plan": plan, "project_id": project["project_id"], "job_id": None, "completed": 0,
                         "state": "assembling" if recovery_job else "checking", "error": None, "started": time.monotonic(),
                         "assembled": None, "paused": False, "cancelled": False,
                         "wake": threading.Event(), "delivery": "pending" if automatic else "local",
                         "delivery_destination": destination, "api_target": api_target, "api_sender": api_sender,
                         "delivery_project": project["project_id"] if automatic else None,
                         "recover_from_job": recovery_job}
            worker = threading.Thread(target=self.run_book, daemon=False)
            try:
                worker.start()
            except RuntimeError:
                self.running = False
                self.book = None
                raise NarratorUIError("Cannot start the local audiobook worker.", 500) from None

    @staticmethod
    def request_stop(book):
        # Ask the running worker to stop at its next segment boundary. Without the
        # marker (e.g. unwritable workspace) the stop still happens at the batch end.
        path = stop_request_path(book["config"], book["plan"])
        try:
            if path.parent.is_dir() and not path.parent.is_symlink():
                path.touch()
        except OSError:
            pass

    def pause(self):
        with self.lock:
            if self.book is None or self.book["state"] != "running" or self.book["paused"]:
                raise NarratorUIError("No running audiobook to pause.", 409)
            self.book["paused"] = True
            self.book["state"] = "pausing"
            self.request_stop(self.book)

    def resume(self):
        with self.lock:
            if self.book is None or self.book["state"] != "paused":
                raise NarratorUIError("No paused audiobook to resume.", 409)
            self.book["paused"] = False
            self.book["state"] = "running"
            self.book["wake"].set()

    def cancel(self):
        with self.lock:
            if self.book is None or self.book["state"] not in ("checking", "running", "paused", "pausing"):
                raise NarratorUIError("No active audiobook to cancel.", 409)
            self.book["cancelled"] = True
            self.book["state"] = "cancelling"
            self.request_stop(self.book)
            self.book["wake"].set()

    def observe_progress(self, book, event, baseline, generated_before):
        plan, config = book["plan"], book["config"]
        if (not isinstance(event, dict)
                or event.get("plan_sha256") != plan["plan_sha256"]
                or event.get("model_sha256") != config["model_sha256"]
                or event.get("segment_count") != plan["segment_count"]
                or not is_digest(event.get("job_id"))
                or not is_digest(event.get("adapter_sha256"))
                or type(event.get("completed_segments")) is not int
                or type(event.get("generated_segments")) is not int
                or type(event.get("audio_frames")) is not int
                or not 0 <= event["generated_segments"] <= AUDIOBOOK_BUDGET
                or not 0 <= event["completed_segments"] <= plan["segment_count"]
                or not 0 <= event["audio_frames"] <= event["completed_segments"] * 24000 * 120):
            raise SynthesisError("Invalid live checkpoint progress")
        completed = event["completed_segments"]
        generated = event["generated_segments"]
        with self.lock:
            if (self.book is not book
                    or book.get("job_id") not in (None, event["job_id"])
                    or book.get("adapter_sha256") not in (None, event["adapter_sha256"])
                    or completed < book["completed"]
                    or event["audio_frames"] < book.get("audio_frames", 0)
                    or generated_before + generated < book.get("generated", 0)
                    or (baseline is not None and completed != baseline + generated)):
                raise SynthesisError("Live checkpoint progress changed identity or regressed")
            if baseline is None and generated != 0:
                raise SynthesisError("Live checkpoint progress lacks retained baseline")
        if completed:
            verified_audio(Path(config["work_dir"]), plan, event, completed - 1)
        with self.lock:
            new_segments = generated_before + generated - book.get("generated", 0)
            if baseline is not None and new_segments > 0:
                sample = book.get("synthesis_sample") or {"segments": 0, "frames": 0}
                book["synthesis_sample"] = {
                    "segments": sample["segments"] + new_segments,
                    "frames": sample["frames"] + event["audio_frames"] - book.get("audio_frames", 0),
                    "active_s": synthesis_active_seconds(book, time.monotonic()),
                }
            book["job_id"] = event["job_id"]
            book["adapter_sha256"] = event["adapter_sha256"]
            book["completed"] = completed
            book["generated"] = generated_before + generated
            book["audio_frames"] = event["audio_frames"]
        return completed if baseline is None else baseline

    @staticmethod
    def experimental_preview_available(book):
        return bool(book and book["state"] == "needs_review" and book.get("job_id")
                    and narrator_experimental.supports(book.get("policy"))
                    and book.get("flagged") and not book.get("regenerating")
                    and book["completed"] + len(book["flagged"]) == book["plan"]["segment_count"])

    def start_experimental_preview(self, request):
        if (not isinstance(request, dict) or set(request) != {"job_id"}
                or not is_digest(request["job_id"])):
            raise NarratorUIError("Invalid experimental preview identity.", 400)
        if not self.delivery_lock.acquire(blocking=False):
            raise NarratorUIError("Wait for the current audiobook operation.", 409)
        started = False
        try:
            with self.lock:
                book = self.book
                if (self.running or not self.experimental_preview_available(book)
                        or book["job_id"] != request["job_id"]):
                    raise NarratorUIError("Experimental preview requires a fully narrated job awaiting review.", 409)
                self.require_clean_storage(book["config"])
                self.running = True
                book["experimental_preview"] = {"state": "building"}
                worker = threading.Thread(target=self.run_experimental_preview, args=(book,), daemon=False)
                try:
                    worker.start()
                    started = True
                except RuntimeError:
                    self.running = False
                    book["experimental_preview"] = {"state": "failed", "error": "Cannot start preview assembly."}
                    raise NarratorUIError("Cannot start preview assembly.", 500) from None
        finally:
            if not started:
                self.delivery_lock.release()

    def run_experimental_preview(self, book):
        result = {"state": "failed", "error": "Preview assembly interrupted."}
        try:
            directory, job = narrator_routes.opened_job(Path(book["config"]["work_dir"]), book["plan"],
                                                        book["job_id"], book["adapter_sha256"])
            state = narrator_jobs.job_state(directory, job, book["plan"])
            if state["pending"] or not state["needs_review"]:
                raise SynthesisError("Experimental preview needs a completed narration awaiting review")
            result = narrator_experimental.prepare(book, require_ffmpeg())
        except (OSError, SynthesisError, ValueError, TypeError, KeyError, RuntimeError, RecursionError):
            result = {"state": "failed", "error": "Preview could not be assembled or verified. Check local disk space, "
                      "FFmpeg and the saved narration. Existing checkpoints were retained."}
        finally:
            with self.lock:
                if self.book is book:
                    book["experimental_preview"] = result
                    self.running = False
            self.delivery_lock.release()

    def experimental_preview_target(self, job_id, preview_id):
        with self.lock:
            book = self.book
            if (not is_digest(job_id) or not is_digest(preview_id) or not book or book.get("job_id") != job_id
                    or not book.get("experimental_preview")
                    or book["experimental_preview"].get("state") != "ready"
                    or book["experimental_preview"].get("preview_id") != preview_id):
                raise NarratorUIError("Experimental preview is unavailable.", 404)
            return book["config"], book["plan"]["plan_sha256"]

    def open_experimental_preview(self, job_id, preview_id):
        config, plan = self.experimental_preview_target(job_id, preview_id)
        try:
            return narrator_experimental.open_audio(config, job_id, plan, preview_id)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            raise NarratorUIError("Experimental preview audio failed integrity verification.", 404) from None

    def experimental_preview_notes(self, job_id, preview_id):
        config, plan = self.experimental_preview_target(job_id, preview_id)
        try:
            return narrator_experimental.listening_notes(config, job_id, plan, preview_id)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            raise NarratorUIError("Experimental preview notes failed integrity verification.", 404) from None

    def start_local_edition(self, request, *, approve=False):
        keys = {"job_id", "proposal_sha256", "approve_assumption"} if approve else {"job_id"}
        if (not isinstance(request, dict) or set(request) != keys or not is_digest(request["job_id"])
                or (approve and (not is_digest(request["proposal_sha256"]) or request["approve_assumption"] is not True))):
            raise NarratorUIError("Invalid local edition request.", 400)
        if not self.delivery_lock.acquire(blocking=False):
            raise NarratorUIError("Wait for the current audiobook operation.", 409)
        started = False
        try:
            with self.lock:
                book = self.book
                if (self.running or not narrator_local_edition.available(book) or book["job_id"] != request["job_id"]):
                    raise NarratorUIError("Local edition requires a finished initial narration awaiting review.", 409)
                current = book.get("local_edition") or {}
                if approve and (current.get("state") != "proposal" or not current.get("can_complete")
                                or current.get("proposal_sha256") != request["proposal_sha256"]):
                    raise NarratorUIError("Prepare the exact current local edition proposal first.", 409)
                self.require_clean_storage(book["config"])
                self.running = True
                book["local_edition"] = {"state": "building" if approve else "preparing"}
                worker = threading.Thread(target=self.run_local_edition,
                                          args=(book, request.get("proposal_sha256")), daemon=False)
                try:
                    worker.start()
                    started = True
                except RuntimeError:
                    self.running = False
                    book["local_edition"] = {"state": "failed", "error": "Cannot start local edition worker."}
                    raise NarratorUIError("Cannot start local edition worker.", 500) from None
        finally:
            if not started:
                self.delivery_lock.release()

    def run_local_edition(self, book, proposal_sha256):
        result = {"state": "failed", "error": "Local edition interrupted; original narration retained."}
        try:
            if proposal_sha256 is None:
                from . import narrator_edition_repair
                result = narrator_local_edition.saved(book) or narrator_edition_repair.prepare(book, run_command)
            else:
                result = narrator_local_edition.build(book, proposal_sha256, require_ffmpeg())
        except (OSError, ValueError, SynthesisError, TypeError, KeyError, RuntimeError, RecursionError):
            result = {"state": "failed", "error": "Local edition could not be verified or assembled. Check the retained audio, free space and FFmpeg. The original job was retained."}
        finally:
            with self.lock:
                if self.book is book:
                    book["local_edition"] = result
                    self.running = False
            self.delivery_lock.release()

    def authorize_local_delivery(self, library, request):
        from . import audiobook_derived_delivery
        keys = {"job_id","completion_id","output_sha256","project_id","intent_id","api_destination","private_research"}
        if (not isinstance(request,dict) or set(request)!=keys or request["private_research"] is not True
                or any(not is_digest(request[key]) for key in keys-{"private_research","intent_id"})
                or (request["intent_id"] is not None and not is_digest(request["intent_id"]))):
            raise NarratorUIError("Explicit saved edition delivery approval is required.",400)
        if not self.delivery_lock.acquire(blocking=False):
            raise NarratorUIError("Wait for the current audiobook operation.",409)
        started=False
        try:
            with self.lock:
                if self.running:
                    raise NarratorUIError("Wait for the current Narrator job to finish.",409)
                config=read_config()
                self.require_clean_storage(config)
                self.running=started=True
            result=audiobook_derived_delivery.authorize_saved(config,library,request)
            with self.lock:
                if self.book and self.book.get("job_id")==request["job_id"]:
                    self.book["local_edition"]=narrator_local_edition.saved(self.book)
            return result
        except SynthesisError as error:
            raise NarratorUIError(str(error),409) from None
        except SourceError:
            raise NarratorUIError("Audiobookshelf connection or permission unavailable.",409) from None
        except (OSError,ValueError,TypeError,KeyError,RecursionError):
            raise NarratorUIError("Saved edition could not be verified; local audio retained.",409) from None
        finally:
            if started:
                with self.lock:
                    self.running=False
            self.delivery_lock.release()

    def open_local_edition(self, job_id, completion_id):
        with self.lock:
            book = self.book
            local = (book or {}).get("local_edition") or {}
            if (not is_digest(job_id) or not is_digest(completion_id) or not book or book.get("job_id") != job_id
                    or local.get("state") != "ready" or local.get("completion_id") != completion_id):
                raise NarratorUIError("Local edition unavailable.", 404)
            config, plan = book["config"], book["plan"]["plan_sha256"]
        try:
            directory = narrator_local_edition.workspace(config, job_id) / completion_id
            return narrator_local_edition.open_audio(directory, job_id, plan, completion_id,
                                                     audio=local.get("audio", narrator_local_edition.LEGACY_AUDIO))
        except (OSError, SynthesisError, ValueError, TypeError, KeyError, RecursionError):
            raise NarratorUIError("Local edition failed integrity verification.", 404) from None

    def review_target(self, job_id, index):
        book = self.book
        if (book is None or not book.get("policy") or self.running or book["state"] != "needs_review"
                or not is_digest(job_id) or book.get("job_id") != job_id
                or type(index) is not int or not 0 <= index < book["plan"]["segment_count"]):
            raise NarratorUIError("Passage review is available once narration stops for review.", 409)
        try:
            directory, job = narrator_routes.opened_job(Path(book["config"]["work_dir"]), book["plan"], job_id,
                                                        book["adapter_sha256"])
            policy = narrator_jobs.read_policy(directory, job)
        except (OSError, ValueError, SynthesisError):
            raise NarratorUIError("Saved narration for this passage failed verification. Existing files were retained.",
                                  409) from None
        return book, directory, job, policy, book["plan"]["segments"][index]

    @staticmethod
    def review_request_fields(request, keys):
        if not isinstance(request, dict) or not keys <= set(request) or not set(request) <= keys | {"note", "choices"}:
            raise NarratorUIError("Invalid passage review request.")
        return request

    def review_detail(self, job_id, index):
        with self.lock:
            if self.book and cuda.enabled(self.book["config"]):
                book = self.cuda_review_target(job_id, index)
                try:
                    detail = cuda.run_bridge(book["config"], book["plan"], job_id, "detail", index=index)
                    detail["section_title"] = self.titles.get(detail["section_index"], "Section %d" % (detail["section_index"] + 1))
                    return detail
                except (OSError, ValueError, TypeError, KeyError) as error:
                    raise NarratorUIError(str(error), 409) from None
            book, directory, job, policy, segment = self.review_target(job_id, index)
            try:
                return {**narrator_review.detail(directory, job, policy, segment), "text": segment["text"],
                        "section_index": segment["section_index"],
                        "section_title": self.titles.get(segment["section_index"],
                                                         "Section %d" % (segment["section_index"] + 1))}
            except (OSError, ValueError, SynthesisError) as error:
                raise NarratorUIError(str(error), 409) from None

    def attempt_audio(self, job_id, index, piece, attempt):
        with self.lock:
            if self.book and cuda.enabled(self.book["config"]):
                book = self.cuda_review_target(job_id, index)
                try:
                    return cuda.run_bridge(book["config"], book["plan"], job_id, "audio",
                                           index=index, piece=piece, attempt=attempt)
                except (OSError, ValueError, TypeError, KeyError):
                    raise NarratorUIError("CUDA attempt audio is unavailable or failed verification.", 404) from None
            _, directory, job, policy, segment = self.review_target(job_id, index)
            try:
                return narrator_review.attempt_audio(directory, job, policy, segment, piece, attempt)
            except (OSError, ValueError, SynthesisError):
                raise NarratorUIError("Attempt audio is unavailable or failed verification.", 404) from None

    def accept_passage(self, request):
        request = self.review_request_fields(request, {"job_id", "index", "choices", "note"})
        with self.lock:
            if self.book and cuda.enabled(self.book["config"]):
                book = self.cuda_review_target(request["job_id"], request["index"])
                if not isinstance(request["note"], str) or not request["note"].strip() or len(request["note"]) > 4096:
                    raise NarratorUIError("Describe what you checked before accepting.")
                try:
                    result = cuda.run_bridge(book["config"], book["plan"], book["job_id"], "approve",
                                             index=request["index"], choices=request["choices"])
                    state = cuda.scan(book["config"], book["plan"], book["job_id"])
                    self.apply_cuda_state(book, state)
                    book.setdefault("reviewed", set()).add(request["index"])
                    self.cuda_review_summary(book)
                    return result
                except (OSError, ValueError, TypeError, KeyError) as error:
                    raise NarratorUIError(str(error), 409) from None
            book, directory, job, policy, segment = self.review_target(request["job_id"], request["index"])
            try:
                marker = narrator_review.accept(directory, job, policy, segment, request["choices"], request["note"])
            except (OSError, ValueError, SynthesisError) as error:
                raise NarratorUIError(str(error), 409) from None
            index = segment["index"]
            book["flagged"].discard(index)
            book.pop("local_edition", None)
            book["accepted"].add(index)
            book["completed"] = len(book["accepted"])
            book["audio_frames"] = book.get("audio_frames", 0) + marker["frames"]
            book.setdefault("reviewed", set()).add(index)
            book["review_passages"] = [p for p in book.get("review_passages") or [] if p["index"] != index]
            return {"index": index, "state": "accepted", "decision": marker["decision"]}

    def regenerate_passage(self, request):
        request = self.review_request_fields(request, {"job_id", "index"})
        with self.lock:
            if self.book and cuda.enabled(self.book["config"]):
                book = self.cuda_review_target(request["job_id"], request["index"])
                try:
                    detail = cuda.run_bridge(book["config"], book["plan"], book["job_id"], "detail", index=request["index"])
                except (OSError, ValueError, TypeError, KeyError) as error:
                    raise NarratorUIError(str(error), 409) from None
                if detail["regeneration_rounds_left"] < 1 or (detail["pending"] and detail["pending"]["action"] != "regenerate"):
                    raise NarratorUIError("CUDA recovery cannot start another regeneration round.", 409)
                book.setdefault("regenerating", set()).add(request["index"])
                self.cuda_review_summary(book)
                return {"index": request["index"], "state": "pending"}
            book, directory, job, policy, segment = self.review_target(request["job_id"], request["index"])
            refusal = narrator_routes.regeneration_refusal(book["config"], job)
            if refusal:
                raise NarratorUIError(refusal, 409)
            try:
                rounds = narrator_review.regenerate(directory, job, policy, segment)
            except (OSError, ValueError, SynthesisError) as error:
                raise NarratorUIError(str(error), 409) from None
            index = segment["index"]
            book["flagged"].discard(index)
            book.pop("local_edition", None)
            book.setdefault("regenerating", set()).add(index)
            book["review_passages"] = [p for p in book.get("review_passages") or [] if p["index"] != index]
            return {"index": index, "state": "pending", "regeneration_rounds_used": rounds}

    def continue_review(self):
        with self.lock:
            book = self.book
            if book is None or not book.get("policy") or self.running or book["state"] != "needs_review":
                raise NarratorUIError("No audiobook is waiting for passage review.", 409)
            if book["flagged"] and not book.get("regenerating") and not book.get("reviewed"):
                raise NarratorUIError("Accept or regenerate at least one passage before continuing.", 409)
            if cuda.enabled(book["config"]):
                book["cuda_regenerate"] = sorted(book.get("regenerating", ()))
            book.update(state="checking", error=None, review_passages=None, regenerating=set(), reviewed=set(),
                        cancelled=False, paused=False)
            self.running = True
            worker = threading.Thread(target=self.run_book, daemon=False)
            try:
                worker.start()
            except RuntimeError:
                self.running = False
                book["state"] = "needs_review"
                raise NarratorUIError("Cannot start the local audiobook worker.", 500) from None

    def observe_policy_progress(self, book, event, generated_before):
        plan, config = book["plan"], book["config"]
        narrator_routes.checked_event(event, plan, {**config, "narration_policy": book["policy"]}, AUDIOBOOK_BUDGET)
        with self.lock:
            if (self.book is not book
                    or book.get("job_id") not in (None, event["job_id"])
                    or book.get("adapter_sha256") not in (None, event["adapter_sha256"])
                    or event["completed_segments"] < book["completed"]
                    or event["needs_review_segments"] < len(book["flagged"])
                    or event["audio_frames"] < book.get("audio_frames", 0)
                    or generated_before + event["generated_segments"] < book.get("generated", 0)):
                raise SynthesisError("Live checkpoint progress changed identity or regressed")
        index, outcome = event.get("last_segment"), event.get("last_outcome")
        if outcome == "accepted":
            narrator_routes.verified_policy_audio(Path(config["work_dir"]), plan, event["job_id"],
                                                  event["adapter_sha256"], index)
        with self.lock:
            if index is not None:
                if index in book["accepted"] or index in book["flagged"]:
                    raise SynthesisError("Live checkpoint progress repeated a passage")
                (book["accepted"] if outcome == "accepted" else book["flagged"]).add(index)
            if (len(book["accepted"]) != event["completed_segments"]
                    or len(book["flagged"]) != event["needs_review_segments"]):
                raise SynthesisError("Live checkpoint progress disagrees with observed passages")
            new_segments = generated_before + event["generated_segments"] - book.get("generated", 0)
            if new_segments > 0:
                sample = book.get("synthesis_sample") or {"segments": 0, "frames": 0}
                book["synthesis_sample"] = {
                    "segments": sample["segments"] + new_segments,
                    "frames": sample["frames"] + event["audio_frames"] - book.get("audio_frames", 0),
                    "active_s": synthesis_active_seconds(book, time.monotonic()),
                }
            book["job_id"] = event["job_id"]
            book["adapter_sha256"] = event["adapter_sha256"]
            book["completed"] = event["completed_segments"]
            book["generated"] = generated_before + event["generated_segments"]
            book["audio_frames"] = event["audio_frames"]

    def cuda_review_target(self, job_id, index):
        book = self.book
        if (book is None or not cuda.enabled(book["config"]) or self.running or book["state"] != "needs_review"
                or not is_digest(job_id) or book["job_id"] != job_id or type(index) is not int
                or index not in book.get("flagged", ()) or index in book.get("regenerating", ())):
            raise NarratorUIError("CUDA passage review is unavailable.", 409)
        return book

    def apply_cuda_state(self, book, state):
        if state is None or book.get("job_id") not in (None, state["job_id"]):
            raise SynthesisError("CUDA job identity changed")
        if not set(state["accepted"]) >= book.get("accepted", set()):
            raise SynthesisError("CUDA accepted checkpoint progress regressed")
        book.update(job_id=state["job_id"], accepted=set(state["accepted"]), flagged=set(state["flagged"]),
                    completed=len(state["accepted"]), audio_frames=state["audio_frames"])

    def cuda_review_summary(self, book):
        segments = book["plan"]["segments"]
        book["review_passages"] = [{"index": i, "section_index": segments[i]["section_index"],
                                    "section_title": self.titles.get(segments[i]["section_index"],
                                                                    "Section %d" % (segments[i]["section_index"] + 1)),
                                    "text": segments[i]["text"], "reasons": ["needs-review"]}
                                   for i in sorted(book["flagged"] - book.get("regenerating", set()))]

    def run_cuda_book(self, book):
        config, source, review, plan = book["config"], book["source"], book["review"], book["plan"]

        def mastering_progress(event):
            with self.lock:
                book["mastering_progress"] = event

        try:
            cuda.persist_inputs(config, source, review, plan, book["epub_raw"])
            saved = cuda.scan(config, plan, config.get("expected_job_id"))
            with self.lock:
                book["policy"] = cuda.POLICY
                book.setdefault("active_seconds", 0)
                book.setdefault("accepted", set())
                book.setdefault("flagged", set())
                if saved:
                    self.apply_cuda_state(book, saved)
                queued = set(book.pop("cuda_regenerate", ()))
                if saved:
                    queued.update(row["index"] for row in saved["pending"] if row["action"] == "regenerate")
            for index in sorted(queued):
                with self.lock:
                    if book["cancelled"]:
                        book["state"] = "cancelled"
                        return
                    if index not in book["flagged"]:
                        continue
                    book["state"] = "checking"
                cuda.regenerate(config, plan, book["job_id"], index)
                state = cuda.scan(config, plan, book["job_id"])
                with self.lock:
                    self.apply_cuda_state(book, state)
            while True:
                with self.lock:
                    if book["cancelled"]:
                        book["state"] = "cancelled"
                        return
                    if book["paused"]:
                        book["state"] = "paused"
                        book["wake"].clear()
                        wait = True
                    elif book["completed"] == plan["segment_count"]:
                        book["state"] = "assembling"
                        break
                    elif book["completed"] + len(book["flagged"]) == plan["segment_count"]:
                        book["state"] = "needs_review"
                        self.cuda_review_summary(book)
                        return
                    else:
                        wait = False
                        book["state"] = "running"
                        stop_request_path(config, plan).unlink(missing_ok=True)
                        before = book["completed"] + len(book["flagged"])
                        frames_before = book.get("audio_frames", 0)
                        sample_before = dict(book.get("synthesis_sample") or {})
                        book["batch_started"] = time.monotonic()
                if wait:
                    book["wake"].wait()
                    continue

                def progress(event):
                    if event.get("replaying"):
                        return
                    with self.lock:
                        if (event.get("plan_sha256") != plan["plan_sha256"]
                                or not is_digest(event.get("job_id"))
                                or book["job_id"] not in (None, event["job_id"])):
                            raise SynthesisError("CUDA live progress identity changed")
                        index = event["processed"] - 1
                        accepted, flagged = book["accepted"], book["flagged"]
                        if (index != len(accepted) + len(flagged) or not 0 <= index < plan["segment_count"]
                                or event["new_segments"] != index + 1 - before):
                            raise SynthesisError("CUDA live progress is not contiguous")
                        if event["accepted"] == len(accepted) + 1 and event["needs_review"] == len(flagged):
                            accepted.add(index)
                        elif event["accepted"] == len(accepted) and event["needs_review"] == len(flagged) + 1:
                            flagged.add(index)
                        else:
                            raise SynthesisError("CUDA live outcome counts disagree")
                        book["job_id"] = event["job_id"]
                        book["completed"] = len(accepted)
                        sample = book.get("synthesis_sample") or {}
                        book["synthesis_sample"] = {**sample,
                            "segments": sample_before.get("segments", 0) + event["new_segments"],
                            "active_s": synthesis_active_seconds(book, time.monotonic())}

                try:
                    state = cuda.execute(config, plan, book["job_id"], AUDIOBOOK_BUDGET, progress)
                finally:
                    with self.lock:
                        book["active_seconds"] = book.get("active_seconds", 0) + time.monotonic() - book.pop("batch_started")
                with self.lock:
                    self.apply_cuda_state(book, state)
                    advanced = state["processed"] - before
                    if advanced > 0:
                        active = synthesis_active_seconds(book, time.monotonic())
                        book["synthesis_sample"] = {
                            "segments": sample_before.get("segments", 0) + advanced,
                            "active_s": active,
                            "frames": sample_before.get("frames", 0) + state["audio_frames"] - frames_before,
                            "frame_active_s": active,
                        }
                    if state["processed"] <= before and not (book["paused"] or book["cancelled"]):
                        raise SynthesisError("CUDA execution did not advance")
            assembled = cuda.master_and_admit(config, plan, book["job_id"], mastering_progress)
            self.finish_book(book, config, assembled)
        except NarratorUIError as failure:
            with self.lock:
                book.update(error=str(failure), state="failed")
        except Exception:
            with self.lock:
                book.update(error="CUDA audiobook failed; check the pinned WSL runtime, retained evidence and FFmpeg.",
                            state="failed")
        finally:
            with self.lock:
                if self.book is book:
                    if plan["plan_sha256"] == self.restored_plan_sha256:
                        self.recovery = self.recovery_error = None
                        self.restored_mastered = book["state"] == "ready"
                    book["ended"] = time.monotonic()
                    self.running = False

    def finish_book(self, book, config, assembled):
        with self.lock:
            book["assembled"] = {
                "book_id": assembled["book_id"], "title": assembled["title"],
                "seconds": assembled["seconds"],
                "chapters": len(assembled["chapters"]),
                "m4b_bytes": assembled["m4b_bytes"], "mastering": assembled.get("mastering")}
            book["record"] = assembled
            automatic = book.get("delivery_destination")
            api_target = book.get("api_target")
            if automatic or api_target:
                book["delivery"] = "transferring"
        if api_target:
            def upload_progress(sent, total):
                with self.lock:
                    book["delivery_progress"] = {"sent": sent, "total": total}

            try:
                with self.delivery_lock:
                    api_delivery.prepare_delivery(config, assembled["job_id"], assembled["book_id"],
                                                  book["delivery_project"], api_target)
                    book["api_sender"](config, assembled["job_id"], assembled["book_id"],
                                       book["delivery_project"], api_target, upload_progress)
            except Exception:
                pass
            finally:
                summary = api_delivery.api_summary(config, assembled["job_id"], assembled["book_id"])
                with self.lock:
                    book["delivery"] = (summary or {}).get("state", "failed")
                    if book["delivery"] == "indexed":
                        book["delivery"] = "transferred"
        elif automatic:
            try:
                with self.delivery_lock:
                    result = deliver_project(config, assembled["job_id"], assembled["book_id"],
                                             book["delivery_project"], automatic)
                delivery = "transferred" if result["bundle"] else "audio_only"
            except Exception:
                delivery = "failed"
            with self.lock:
                book["delivery"] = delivery
        with self.lock:
            book["state"] = "ready"


    def run_book(self):
        with self.lock:
            book = self.book
        config, source, review, plan = book["config"], book["source"], book["review"], book["plan"]
        if cuda.enabled(config):
            return self.run_cuda_book(book)
        def mastering_progress(event):
            with self.lock:
                if self.book is book:
                    book["mastering_progress"] = event

        try:
            report = None
            if book.get("recover_from_job"):
                report_progress(mastering_progress, "recover_audio")
            saved = restored_progress(config, plan, source, self.titles)
            if saved and config.get("expected_job_id", saved["job_id"]) != saved["job_id"]:
                raise SynthesisError("Saved narration identity changed")
            if saved and saved["completed_segments"] == plan["segment_count"]:
                report = {key: saved[key] for key in ("job_id", "adapter_sha256", "completed_segments",
                                                       "segment_count", "audio_frames")}
            elif book.get("recover_from_job"):
                report_progress(mastering_progress, "recover_audio")
                try:
                    report = recover_completed_chapters(config, source, review, plan, book["recover_from_job"])
                except (OSError, SynthesisError, ValueError, TypeError, RecursionError):
                    raise NarratorUIError("Completed-chapter recovery could not verify or copy the selected checkpoints; original audio retained.") from None
            elif saved:
                config = {**config, "expected_job_id": saved["job_id"]}
            try:
                terminal_review = (saved and saved["accepted_segments"] is not None
                                   and saved["completed_segments"] + len(saved["needs_review_segments"]) == plan["segment_count"]
                                   and saved["needs_review_segments"])
                policy = (None if report is not None else saved["route"] if terminal_review
                          else narrator_routes.policy_for(config, plan))
            except narrator_routes.RouteError as error:
                raise NarratorUIError(str(error), 409) from None
            if policy:
                with self.lock:
                    book["policy"] = policy
                    book["accepted"] = set(saved["accepted_segments"] or ()) if saved else set()
                    book["flagged"] = set(saved["needs_review_segments"]) if saved else set()
                    if saved:
                        book["job_id"] = saved["job_id"]
                        book["adapter_sha256"] = saved["adapter_sha256"]
                        book["completed"] = saved["completed_segments"]
                        book["audio_frames"] = saved["audio_frames"]
                    book["generated"] = 0
            if report is not None:
                with self.lock:
                    book["job_id"] = report["job_id"]
                    book["adapter_sha256"] = report["adapter_sha256"]
                    book["completed"] = report["completed_segments"]
                    book["audio_frames"] = report["audio_frames"]
                    book["generated"] = 0
            while True:
                with self.lock:
                    if book["cancelled"]:
                        book["state"] = "cancelled"
                        finished = False
                        break
                    if book["paused"]:
                        book["state"] = "paused"
                        wait = True
                        book["wake"].clear()
                    elif book["completed"] == plan["segment_count"]:
                        book["state"] = "assembling"
                        finished = True
                        break
                    elif policy and book["completed"] + len(book["flagged"]) == plan["segment_count"]:
                        book["state"] = "needs_review"
                        finished = False
                        break
                    else:
                        book["state"] = "running"
                        wait = False
                if wait:
                    book["wake"].wait()
                    continue
                with self.lock:
                    stop_request_path(config, plan).unlink(missing_ok=True)
                    previous = book["completed"]
                    generated_before = book.get("generated", 0)
                    book["batch_started"] = time.monotonic()
                baseline = None

                def progress(event):
                    nonlocal baseline
                    if policy:
                        self.observe_policy_progress(book, event, generated_before)
                    else:
                        baseline = self.observe_progress(book, event, baseline, generated_before)

                try:
                    original = {"epub_raw": book["epub_raw"]} if plan["policy"] == PLANNER_NOTES else {}
                    _, report = render_preview(config, source, review, plan, AUDIOBOOK_BUDGET, progress, **original)
                finally:
                    with self.lock:
                        book["active_seconds"] = book.get("active_seconds", 0) + time.monotonic() - book.pop("batch_started")
                if policy:
                    with self.lock:
                        stopped = book["paused"] or book["cancelled"]
                        if ((book["job_id"] is not None and report["job_id"] != book["job_id"])
                                or report["adapter_sha256"] != book.get("adapter_sha256", report["adapter_sha256"])
                                or report["completed_segments"] < previous
                                or (report["generated_segments"] < 1 and not stopped)
                                or not set(report["accepted_segments"]) >= book["accepted"]
                                or not set(report["needs_review_segments"]) >= book["flagged"]):
                            raise SynthesisError("Audiobook checkpoint progress did not advance or disagreed")
                        book["job_id"] = report["job_id"]
                        book["adapter_sha256"] = report["adapter_sha256"]
                        book["accepted"] = set(report["accepted_segments"])
                        book["flagged"] = set(report["needs_review_segments"])
                        book["completed"] = report["completed_segments"]
                        book["audio_frames"] = report["audio_frames"]
                        book["generated"] = generated_before + report["generated_segments"]
                    continue
                with self.lock:
                    # A pause/cancel requested before the worker's first new segment
                    # legitimately ends the invocation without progress.
                    floor = previous if book["paused"] or book["cancelled"] else previous + 1
                    if (book["job_id"] is not None and report["job_id"] != book["job_id"]
                            or not floor <= report["completed_segments"] <= plan["segment_count"]
                            or report["segment_count"] != plan["segment_count"]
                            or (baseline is not None and (
                                report["completed_segments"] != book["completed"]
                                or report.get("adapter_sha256") != book["adapter_sha256"]
                                or report.get("audio_frames") != book["audio_frames"]
                                or report.get("generated_segments") != book["generated"] - generated_before))):
                        raise SynthesisError("Audiobook checkpoint progress did not advance or disagreed")
                    book["job_id"] = report["job_id"]
                    book["completed"] = report["completed_segments"]
                    if baseline is None:
                        frames = report.get("audio_frames", book.get("audio_frames", 0))
                        generated = report.get("generated_segments", 0)
                        if (type(frames) is not int or not book.get("audio_frames", 0) <= frames <= book["completed"] * 24000 * 120
                                or type(generated) is not int or not 0 <= generated <= AUDIOBOOK_BUDGET):
                            raise SynthesisError("Invalid final audio progress")
                        book["audio_frames"] = frames
                        book["generated"] = generated_before + generated
                        if generated:
                            book.pop("synthesis_sample", None)
            if policy and not finished and book["state"] == "needs_review":
                passages = narrator_routes.review_passages(Path(config["work_dir"]), plan, book["job_id"],
                                                           book["adapter_sha256"], sorted(book["flagged"]),
                                                           self.titles)
                try:
                    local_edition = narrator_local_edition.saved(book)
                except (OSError, SynthesisError, ValueError, TypeError, KeyError, RecursionError):
                    local_edition = {"state": "failed", "error": "Saved local edition could not be verified."}
                with self.lock:
                    book["review_passages"] = passages
                    book["local_edition"] = local_edition
            if finished:
                directory = Path(config["work_dir"]) / "audiobooks" / report["job_id"]
                if any((directory / name).exists() or (directory / name).is_symlink()
                       for name in ("api-delivery.json", "delivery.json")):
                    raise NarratorUIError("Existing delivery record protects this audiobook from remastering.", 409)
                report_progress(mastering_progress, "verify_checkpoints", 0, plan["segment_count"])
                _, assembled = assemble_audiobook(config, source, plan, report, book["epub_raw"],
                                                  progress=mastering_progress)
                self.finish_book(book, config, assembled)
        except NarratorUIError as failure:
            with self.lock:
                book["error"] = str(failure)
                book["state"] = "failed"
        except Exception:
            with self.lock:
                book["error"] = ("Audiobook mastering or recovery failed; check the local workspace and FFmpeg."
                                 if book.get("recover_from_job") else
                                 "Audiobook failed; check the local runtime and GPU reservation.")
                book["state"] = "failed"
        finally:
            with self.lock:
                if self.book is book:
                    if book.get("recover_from_job") and book["state"] == "ready":
                        self.recovery = self.recovery_error = self.restored_plan_sha256 = self.restored_sections = None
                        self.restored_intent = None
                        self.restored_mastered = False
                    elif plan["plan_sha256"] == self.restored_plan_sha256:
                        if book["state"] == "ready":
                            self.recovery = self.recovery_error = None
                            self.restored_mastered = True
                        else:
                            try:
                                self.recovery = restored_progress(config, plan, source, self.titles)
                                self.recovery_error = None
                            except (OSError, ValueError, TypeError, RecursionError):
                                self.recovery = None
                                self.recovery_error = "Saved narration progress could not be verified unambiguously; resume refused. Check the local checkpoint store."
                    book["ended"] = time.monotonic()
                    self.running = False

    def projects(self):
        config = read_config()
        try:
            return list_projects(config)
        except (OSError, ValueError, TypeError):
            raise NarratorUIError("Saved projects unavailable.", 422) from None

    def restore_project(self, request):
        if (not isinstance(request, dict) or set(request) != {"project_id"}
                or not is_digest(request["project_id"])):
            raise NarratorUIError("Invalid saved project identity.")
        with self.lock:
            if self.running:
                raise NarratorUIError("Wait for the current Narrator job to finish.", 409)
            config = read_config()
            self.require_clean_storage(config)
            try:
                record, raw = read_project(config, request["project_id"])
                source = prepare_epub(raw)
                if source["manifest_sha256"] != record["manifest_sha256"]:
                    logical = logical_epub(raw, source)
                    if logical["manifest_sha256"] != record["manifest_sha256"]:
                        logical = logical_epub(raw, source, mode=MODE_V3)
                    source = logical if logical["manifest_sha256"] == record["manifest_sha256"] else prepare_epub(raw, note_references=True)
                checked_source(source)
                if (source["manifest_sha256"] != record["manifest_sha256"]
                        or len(canonical(source)) > MAX_JSON_BYTES):
                    raise SynthesisError("Saved extraction identity changed")
                review, plan = audiobook_plan(source, {"manifest_sha256": source["manifest_sha256"],
                                                        "sections": record["sections"],
                                                        "reviewed": True, "license": True})
                if plan["plan_sha256"] != record["plan_sha256"]:
                    plan = create_plan(source, review, PLANNER_V2)
                if (plan["plan_sha256"] != record["plan_sha256"]
                        and "note_references" in source["extraction"]):
                    plan = create_plan(source, review, PLANNER_NOTES)
                if (plan["plan_sha256"] != record["plan_sha256"]
                        or plan["segment_count"] != record["segment_count"]):
                    raise SynthesisError("Saved narration plan changed")
                titles, cover = epub_presentation(raw, source)
                intent = lifecycle.read_intent(config, record)
                mastered = any(row["plan_sha256"] == plan["plan_sha256"]
                               for row in list_books(config)["books"])
            except (OSError, ValueError, TypeError, RecursionError):
                raise NarratorUIError("Saved project could not be restored or its identity changed.") from None
            self.source, self.epub_raw = source, raw
            self.titles, self.cover = titles, cover
            self.result = self.book = self.error = None
            self.state = "idle"
            self.restored_plan_sha256 = plan["plan_sha256"]
            self.restored_sections = record["sections"]
            self.recovery = self.recovery_error = None
            self.restored_intent = lifecycle.public_intent(intent)
            self.restored_mastered = mastered
            if not mastered:
                try:
                    self.recovery = restored_progress(config, plan, source, titles)
                except (OSError, ValueError, TypeError, RecursionError):
                    self.recovery_error = "Saved narration progress could not be verified unambiguously; resume refused. Check the local checkpoint store."
            return {"source": source_summary(source, titles, cover is not None),
                    "sections": record["sections"], "recovery": self.recovery,
                    "recovery_error": self.recovery_error, "intent": self.restored_intent,
                    "mastered": mastered}

    def collection(self):
        with self.lock:
            projects = self.projects()
            library = self.library()
            try:
                pending = cleanup.pending_cleanup(read_config())
            except (OSError, ValueError):
                pending = True
            groups = collection_groups(projects["projects"], library["books"])
            active = None
            if self.running and self.book:
                active = {"plan_sha256": self.book["plan"]["plan_sha256"],
                          "stage": "delivering" if self.book["delivery"] == "transferring" else self.book["state"]}
            config = read_config()
            lifecycle.annotate_collection(config, groups, projects["projects"], active)
            from . import audiobook_derived_delivery
            derived_error = False
            try:
                derived = audiobook_derived_delivery.summaries(config)
                local_editions = audiobook_derived_delivery.local_summaries(config, projects["projects"])
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                derived, local_editions, derived_error = {}, {}, True
            for group in groups:
                for version in group["versions"]:
                    project = version["project"]
                    if project and project["project_id"] in derived:
                        version["derived_delivery"] = derived[project["project_id"]]
                        version["delivery_protected"] = True
                    elif project and derived_error:
                        version["delivery_protected"] = True
                        version["derived_delivery_error"] = True
                    elif project and project["project_id"] in local_editions:
                        version["local_derived_edition"] = local_editions[project["project_id"]]
            return {"groups": groups,
                    "project_count": len(projects["projects"]), "book_count": len(library["books"]),
                    "skipped": projects["skipped"] + library["skipped"],
                    "truncated": projects["truncated"] or library["truncated"],
                    "delivery_available": library["delivery_available"],
                    "cleanup_pending": pending}

    def require_clean_storage(self, config):
        try:
            pending = cleanup.pending_cleanup(config)
        except (OSError, ValueError):
            raise NarratorUIError("Local storage cleanup needs attention.", 409) from None
        if pending:
            raise NarratorUIError("Recover interrupted storage cleanup before continuing.", 409)

    def resolve_source_publication(self, request):
        from . import narrator_auto_source
        if (not isinstance(request, dict)
                or set(request) != {"job_id", "book_id", "expected", "action", "confirm"}
                or request["action"] not in ("retry", "decline")
                or request["confirm"] is not True
                or not all(is_digest(request[k]) for k in ("job_id", "book_id", "expected"))):
            raise NarratorUIError("Explicit source publication action and confirmation required.", 400)
        if not self.delivery_lock.acquire(blocking=False):
            raise NarratorUIError("Wait for audiobook delivery or verification to finish.", 409)
        try:
            with self.lock:
                if self.running:
                    raise NarratorUIError("Wait for the active Narrator job to finish.", 409)
                config = read_config()
                self.require_clean_storage(config)
                try:
                    row = narrator_auto_source.resolve(config, request["job_id"], request["book_id"],
                                                       request["expected"], request["action"])
                except (OSError, ValueError, TypeError, KeyError, RecursionError):
                    raise NarratorUIError("Source publication changed or is unavailable. Refresh the library.", 409) from None
                return {"state": row["state"]}
        finally:
            self.delivery_lock.release()

    def storage_cleanup(self, request, *, library=None):
        if not isinstance(request, dict):
            raise NarratorUIError("Invalid storage request.", 400)
        action = request.get("action")
        keys = {"action"} if action == "recover" else {"action", "kind", "identity"}
        if action == "delete":
            keys |= {"token", "confirm"}
        if (action not in ("review", "delete", "recover") or set(request) != keys
                or (action != "recover" and (request["kind"] not in ("version", "source", "output", "release")
                                             or not is_digest(request["identity"])))
                or (action == "delete" and (request["confirm"] is not True or not is_digest(request["token"])))):
            raise NarratorUIError("Explicit deletion scope and confirmation are required.", 400)
        if not self.delivery_lock.acquire(blocking=False):
            raise NarratorUIError("Wait for audiobook delivery or verification to finish.", 409)
        try:
            with self.lock:
                if self.running:
                    raise NarratorUIError("Wait for the active Narrator job to finish.", 409)
                config = read_config()
                try:
                    if action == "review":
                        result = (cleanup.release_plan(config, request["identity"])
                                  if request["kind"] == "release" else
                                  cleanup.deletion_plan(config, request["kind"], request["identity"]))
                    else:
                        reservation = gpu_ownership.acquire("narrator") if os.name == "nt" or sys.platform == "darwin" else None
                        try:
                            if action == "delete" and request["kind"] == "release":
                                if library is None:
                                    raise NarratorUIError("Sign in to Audiobookshelf to verify the remote files before release.", 409)
                                result = cleanup.release_local(config, library, request["identity"], request["token"])
                            elif action == "delete":
                                result = cleanup.execute_deletion(config, request["kind"], request["identity"], request["token"])
                            else:
                                cleanup.recover_cleanup(config)
                                result = {"cleanup_pending": False}
                        finally:
                            if reservation is not None:
                                gpu_ownership.release(*reservation)
                except SourceError:
                    raise NarratorUIError("Audiobookshelf verification unavailable; local files retained.", 409) from None
                except gpu_ownership.GpuOwnershipError as error:
                    raise NarratorUIError(str(error), 409) from None
                except SynthesisError as error:
                    raise NarratorUIError(str(error), 409) from None
                except (OSError, ValueError, TypeError, RecursionError):
                    raise NarratorUIError("Local storage could not be verified or cleaned. Refresh and recover cleanup if needed.", 409) from None
                if action != "review":
                    self.source = self.epub_raw = self.cover = None
                    self.titles = {}
                    self.result = self.book = self.error = None
                    self.recovery = self.recovery_error = None
                    self.restored_plan_sha256 = self.restored_sections = None
                    self.restored_intent = None
                    self.restored_mastered = False
                    self.state = "idle"
                return {k: v for k, v in result.items() if k != "targets"}
        finally:
            self.delivery_lock.release()

    def library(self):
        with self.lock:
            config = read_config()
            exclude = self.book.get("job_id") if self.running and self.book else None
        try:
            result = list_books(config, exclude)
            for item in result["books"]:
                api = api_delivery.api_summary(config, item["job_id"], item["book_id"])
                item["api_delivery"] = api
                from . import narrator_auto_source
                source_status = narrator_auto_source.summary(config, item["job_id"], item["book_id"])
                if source_status is not None:
                    item["source_publication"] = source_status
                monitor = audiobook_delivery_worker.summary(config, item["job_id"], item["book_id"])
                if monitor is not None:
                    item["delivery_monitor"] = monitor
                item["delivery"] = (("transferred" if api["state"] == "indexed" else api["state"])
                                    if api is not None else delivery_summary(config, item["job_id"], item["book_id"]))
            try:
                delivery_root(config)
                result["delivery_available"] = True
            except (OSError, ValueError):
                result["delivery_available"] = False
            return result
        except (OSError, ValueError, TypeError):
            raise NarratorUIError("Private audiobook library unavailable.", 422) from None

    def check_index(self, library, request):
        if (not isinstance(request, dict) or set(request) != {"job_id", "book_id"}
                or not is_digest(request["job_id"]) or not is_digest(request["book_id"])):
            raise NarratorUIError("Invalid audiobook identity.", 400)
        if not self.delivery_lock.acquire(blocking=False):
            raise NarratorUIError("Wait for audiobook delivery to finish.", 409)
        try:
            with self.lock:
                if self.running:
                    raise NarratorUIError("Wait for the current Narrator job to finish.", 409)
                config = read_config()
            try:
                if api_delivery.api_receipt(config, request["job_id"], request["book_id"]) is not None:
                    return api_delivery.check_api_index(config, library, request["job_id"], request["book_id"])
                return check_delivery_index(config, library, request["job_id"], request["book_id"])
            except SourceError as error:
                return {"state": "sign_in" if error.code in ("unauthorized", "login_rejected") else "unavailable"}
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                raise NarratorUIError("Cannot verify the delivery record or index configuration.") from None
        finally:
            self.delivery_lock.release()

    def deliver_api(self, library, request, target):
        if (not isinstance(request, dict) or set(request) != {"job_id", "book_id", "private_research"}
                or request["private_research"] is not True
                or not is_digest(request["job_id"]) or not is_digest(request["book_id"])):
            raise NarratorUIError("Explicit private research delivery approval is required.", 400)
        if not self.delivery_lock.acquire(blocking=False):
            raise NarratorUIError("An audiobook delivery is already in progress.", 409)
        job, book_id = request["job_id"], request["book_id"]
        started = False
        try:
            with self.lock:
                if self.running:
                    raise NarratorUIError("Wait for the current Narrator job to finish.", 409)
                config = read_config()
                self.require_clean_storage(config)
                self.running = started = True
            record, _ = record_for(config, job)
            if record["book_id"] != book_id:
                raise SynthesisError("Audiobook changed; refresh the library.")
            existing = api_delivery.api_receipt(config, job, book_id)
            project_id = existing["project_id"] if existing else api_delivery.matching_project(config, record)
            if not existing:
                lifecycle.require_destination(config, {"project_id": project_id, "plan_sha256": record["plan_sha256"]},
                                              "api", sha(canonical(target)))
            return api_delivery.deliver_api(config, library, job, book_id, project_id, target)
        except NarratorUIError:
            raise
        except SourceError:
            raise NarratorUIError("Audiobookshelf connection or permission unavailable; saved audio retained.", 409) from None
        except SynthesisError as error:
            raise NarratorUIError(str(error)) from None
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            raise NarratorUIError("API delivery could not be verified; saved audio retained.") from None
        finally:
            if started:
                with self.lock:
                    self.running = False
                    if (self.book and self.book.get("job_id") == job
                            and (self.book.get("assembled") or {}).get("book_id") == book_id):
                        summary = api_delivery.api_summary(config, job, book_id)
                        if summary:
                            self.book["delivery"] = ("transferred" if summary["state"] == "indexed" else summary["state"])
            self.delivery_lock.release()

    def deliver(self, request):
        if (not isinstance(request, dict) or set(request) != {"job_id", "book_id", "private_research"}
                or request["private_research"] is not True
                or not is_digest(request["job_id"]) or not is_digest(request["book_id"])):
            raise NarratorUIError("Explicit private research delivery approval is required.", 400)
        if not self.delivery_lock.acquire(blocking=False):
            raise NarratorUIError("An audiobook delivery is already in progress.", 409)
        try:
            with self.lock:
                if self.running:
                    raise NarratorUIError("Wait for the current Narrator job to finish.", 409)
                config = read_config()
                self.require_clean_storage(config)
                try:
                    if api_delivery.api_receipt(config, request["job_id"], request["book_id"]) is not None:
                        raise SynthesisError("Use the original authenticated API delivery destination.")
                    receipt = delivery_receipt(config, request["job_id"], request["book_id"])
                    if receipt is not None:
                        return deliver_project(config, request["job_id"], request["book_id"],
                                               receipt["project_id"], receipt["destination_id"])
                    record, _ = record_for(config, request["job_id"])
                    if record["book_id"] != request["book_id"]:
                        raise SynthesisError("Audiobook changed; refresh the library.")
                    projects = list_projects(config)
                    matches = [project for project in projects["projects"]
                               if project["plan_sha256"] == record["plan_sha256"]]
                    if projects["truncated"] or projects["skipped"] or len(matches) > 1:
                        raise SynthesisError("Saved project identity could not be resolved unambiguously.")
                    if matches:
                        destination = destination_identity()
                        if destination is None:
                            raise SynthesisError("Configure the private Audiobookshelf destination first.")
                        lifecycle.require_destination(config, matches[0], "filesystem", destination)
                        return deliver_project(config, request["job_id"], request["book_id"],
                                               matches[0]["project_id"], destination)
                    return publish_file(config, request["job_id"], request["book_id"])
                except SynthesisError as error:
                    raise NarratorUIError(str(error)) from None
                except (OSError, ValueError, TypeError, RecursionError):
                    raise NarratorUIError("Private audiobook delivery failed; check the share and permissions.") from None
                finally:
                    if (self.book and self.book.get("job_id") == request["job_id"]
                            and (self.book.get("assembled") or {}).get("book_id") == request["book_id"]):
                        self.book["delivery"] = delivery_summary(config, request["job_id"], request["book_id"])
        finally:
            self.delivery_lock.release()

    def open_audiobook(self, job):
        with self.lock:
            book = self.book
            if self.running and book and book.get("job_id") == job:
                raise NarratorUIError("Audiobook is being created.", 409)
            if book and book.get("assembled") and book["record"]["job_id"] == job:
                config, expected = book["config"], book["record"]
            else:
                config, expected = read_config(), None
            try:
                return open_verified(config, job, expected)
            except (OSError, ValueError, TypeError, OverflowError, RecursionError):
                raise NarratorUIError("Audiobook unavailable or failed integrity verification.", 404) from None

    def audiobook(self, job):
        stream, _ = self.open_audiobook(job)
        with stream:
            return stream.read()
