"""Read-only binding of a private narration candidate to an exact remote audio revision."""

import argparse
from contextlib import redirect_stdout
from getpass import GetPassWarning
import os
from pathlib import Path
import tempfile
import shutil
import sys
import time

from transcriber.audiobookshelf import identifier, parse_manifest, SourceError
from transcriber.narrator_synthesis import SynthesisError, canonical, is_digest, read_object, seal, sha
from .audiobook_epub_audit import audit, checked_item, delivery_binding, snapshot
from .audiobook_library import record_for, open_verified
from .narrator_timeline import MAX_TIMELINE_BYTES, TIMELINE_NAME
from . import narrator_cuda_admission as admission, narrator_cuda_routes as cuda
from .audiobook_projects import read_project
from .narrator_timing import PIECE_SCHEMA, build_candidate, checked_plan, milliseconds
from .narrator_alignment import checkpoint_reader
from .narrator_refined_candidate import SCHEMA as REFINED_SCHEMA, GRANULARITY, validate_refined, provenance

from . import narrator_screen_candidate as screen

SCHEMA = "fitbaus.narrator-source-revision-binding/v1"
MAX_DURATION_DELTA_MS = 1


def checked_manifest(library, item_id, record, binding, candidate):
    library_id, item_path, audio_path, _, _ = binding
    item, audio_id = checked_item(library, item_id, library_id, item_path, audio_path, record)
    manifest = parse_manifest(library.source.config, item_id, item)
    if len(manifest.tracks) != 1:
        raise SynthesisError("Narration binding requires one mastered audio track")
    track = manifest.tracks[0]
    if (track.file_id != audio_id or track.offset_ms != 0 or track.size != record["m4b_bytes"]):
        raise SynthesisError("Playback track does not match the verified mastered file")
    candidate_duration = milliseconds(candidate["timing"]["duration_frames"])
    if abs(manifest.duration_ms - candidate_duration) > MAX_DURATION_DELTA_MS:
        raise SynthesisError("Audiobookshelf duration differs from the candidate")
    return manifest, snapshot(item)


def validate_candidate_identity(candidate, record):
    if (not isinstance(candidate, dict) or candidate.get("schema") not in (PIECE_SCHEMA, REFINED_SCHEMA, screen.SCHEMA)
            or candidate.get("job_id") != record["job_id"]
            or candidate.get("book_id") != record["book_id"]
            or candidate.get("plan_sha256") != record["plan_sha256"]
            or candidate.get("m4b_sha256") != record["m4b_sha256"]
            or candidate.get("m4b_bytes") != record["m4b_bytes"]
            or not is_digest(candidate.get("source_sha256"))
            or not is_digest(candidate.get("timeline_sha256"))
            or candidate.get("publication_authorized") is not False
            or candidate.get("playback_qualified") is not False
            or candidate.get("text_basis") != "intended-source-text"
            or candidate.get("timing_granularity") != ({REFINED_SCHEMA: GRANULARITY, screen.SCHEMA: screen.GRANULARITY}.get(candidate["schema"], "accepted-piece"))
            or seal({key: value for key, value in candidate.items() if key != "candidate_sha256"},
                    "candidate_sha256") != candidate):
        raise SynthesisError("Private source candidate does not match the mastered book")
    if candidate["schema"] == REFINED_SCHEMA:
        validate_refined(candidate)
    elif candidate["schema"] == screen.SCHEMA:
        screen.validate(candidate)


def checked_cuda_admission(record, path, project_id):
    if path is None:
        return None
    marker = path.parent / "cuda-admission.json"
    try:
        marker.lstat()
    except FileNotFoundError:
        return None
    admission.regular(marker)
    receipt = read_object(marker, 16384)
    if not isinstance(receipt, dict):
        raise SynthesisError("Invalid native CUDA admission")
    expected = seal({"schema": admission.ADMISSION, "handoff_sha256": receipt.get("handoff_sha256"),
                     "job_id": record["job_id"], "plan_sha256": record["plan_sha256"],
                     "project_id": project_id, "book_id": record["book_id"],
                     "workbench_admitted": True, "publication_authorized": False}, "admission_sha256")
    if receipt != expected or not is_digest(receipt["handoff_sha256"]):
        raise SynthesisError("Native CUDA admission identity changed")
    return receipt


def publication_schema(config, record, path, project_id):
    if checked_cuda_admission(record, path, project_id) is not None:
        return PIECE_SCHEMA
    if path is None:
        raise SynthesisError("Missing retained narration route evidence")
    plan = checked_plan(config, record, path.parent)
    checkpoint_reader(config, record, plan)
    return PIECE_SCHEMA


def cuda_candidate(config, record, path, project_id):
    from . import narrator
    if not cuda.enabled(config):
        raise SynthesisError("Restore the configured Windows CUDA route before preparing source text")
    marker = path.parent / "cuda-admission.json"
    receipt = checked_cuda_admission(record, path, project_id)
    if receipt is None:
        raise SynthesisError("Native CUDA admission missing")
    root = cuda.workspace(config)
    if admission.linked(root) or not root.is_dir():
        raise SynthesisError("Retained CUDA source workspace is unavailable")
    native_timeline = path.parent / TIMELINE_NAME
    admission.regular(native_timeline)
    timeline = read_object(native_timeline, MAX_TIMELINE_BYTES)
    project, _ = read_project(config, project_id)
    with tempfile.TemporaryDirectory(prefix=".cuda-source-", dir=config["work_dir"]) as temp:
        report = Path(temp) / "candidate.json"
        command = cuda.command(config, "transcriber.narrator_cuda_source_candidate", [
            "--work-dir", narrator.wsl_path(config, root),
            "--plan-sha256", record["plan_sha256"], "--job-id", record["job_id"],
            "--project-id", project_id, "--book-id", record["book_id"],
            "--handoff-sha256", receipt["handoff_sha256"],
            "--output", narrator.wsl_path(config, report)])
        result = narrator.run_command(command)
        admission.regular(report)
        candidate = read_object(report, MAX_TIMELINE_BYTES)
        if result != {"job_id": record["job_id"], "report_sha256": sha(canonical(candidate))}:
            raise SynthesisError("CUDA source candidate report changed")
    validate_candidate_identity(candidate, record)
    if (candidate["schema"] != PIECE_SCHEMA or candidate["source_sha256"] != project["source_sha256"]
            or candidate["timeline_sha256"] != timeline.get("timeline_sha256")
            or timeline != read_object(native_timeline, MAX_TIMELINE_BYTES)
            or timeline != seal({k: v for k, v in timeline.items() if k != "timeline_sha256"}, "timeline_sha256")
            or read_object(marker, 16384) != receipt or read_project(config, project_id)[0] != project):
        raise SynthesisError("CUDA candidate differs from the retained native source or timeline")
    return candidate


def bind_source(config, library, job, item_id, ffprobe, *, ffmpeg=None, model_directory=None, screen_chunks=False):
    if screen_chunks and model_directory is not None:
        raise SynthesisError("Choose one source refinement policy")
    if not is_digest(job):
        raise SynthesisError("Invalid narration job ID")
    item_id = identifier(item_id)
    record, path = record_for(config, job)
    binding = delivery_binding(config, library, record)
    admission_receipt = checked_cuda_admission(record, path, binding[3])
    if admission_receipt is not None:
        if model_directory is not None or screen_chunks:
            raise SynthesisError("CUDA source publication requires accepted-piece timing")
        candidate = cuda_candidate(config, record, path, binding[3])
        if candidate.get("schema") != PIECE_SCHEMA:
            raise SynthesisError("CUDA source publication requires accepted-piece timing")
    else:
        if not ffprobe:
            raise SynthesisError("FFprobe not found on PATH")
        candidate = build_candidate(config, job, ffprobe, ffmpeg=ffmpeg,
                                    reconstruct=True, piece_timing=True,
                                    **({"screen_chunks": True} if screen_chunks else {}))
    if model_directory is not None:
        from .narrator_full_refinement import refine_candidate
        candidate = refine_candidate(config, job, candidate, model_directory)
    validate_candidate_identity(candidate, record)
    manifest, before = checked_manifest(library, item_id, record, binding, candidate)
    report = audit(config, library, job, item_id)
    if (report.get("state") != "exact_primary" or report.get("audio_verified") is not True
            or report.get("mutated") is not False or report.get("job_id") != job
            or report.get("book_id") != record["book_id"] or report.get("item_id") != item_id
            or report.get("project_id") != binding[3] or report.get("route") != binding[4]
            or report.get("source_sha256") != candidate["source_sha256"]):
        raise SynthesisError("Exact delivered audio and primary source EPUB are required")
    current, after = checked_manifest(library, item_id, record, binding, candidate)
    if current != manifest or before != after:
        raise SynthesisError("Audiobookshelf track or item metadata changed during binding")
    if delivery_binding(config, library, record) != binding:
        raise SynthesisError("Delivery destination changed during binding")
    if checked_cuda_admission(record, path, binding[3]) != admission_receipt:
        raise SynthesisError("Narration route changed during binding")
    with open_verified(config, job, record)[0]:
        pass
    candidate_duration = milliseconds(candidate["timing"]["duration_frames"])
    proof = seal({"schema": SCHEMA, "job_id": job, "book_id": record["book_id"],
                  "project_id": binding[3], "plan_sha256": record["plan_sha256"],
                  "source_sha256": candidate["source_sha256"],
                  "m4b_sha256": record["m4b_sha256"], "m4b_bytes": record["m4b_bytes"],
                  "candidate_sha256": candidate["candidate_sha256"],
                  "timeline_sha256": candidate["timeline_sha256"],
                  "manifest": manifest.to_json(), "delivery_route": binding[4],
                  "library_id": binding[0], "checked_at": int(time.time()),
                  "source_address_sha256": sha(canonical(library.source.config.base_url)),
                  "source_id_requires_server_configuration": True,
                  "candidate_duration_ms": candidate_duration,
                  "duration_delta_ms": manifest.duration_ms - candidate_duration,
                  "remote_audio_verified": True, "remote_primary_epub_verified": True,
                  "text_basis": "intended-source-text", "playback_qualified": False,
                  "publication_authorized": False,
                  **({"timing_granularity": GRANULARITY, "refinement_provenance": provenance(candidate)}
                     if candidate["schema"] == REFINED_SCHEMA else
                     {"timing_granularity": screen.GRANULARITY, "refinement_provenance": screen.provenance(candidate)}
                     if candidate["schema"] == screen.SCHEMA else {})}, "binding_sha256")
    result = {"binding": proof, "candidate": candidate}
    if len(canonical(result)) > MAX_TIMELINE_BYTES:
        raise SynthesisError("Private bound candidate exceeds its size limit")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Private read-only narration revision binding")
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--item-id", required=True)
    parser.add_argument("--source-id", required=True, help="Operator-configured transcriber source ID")
    parser.add_argument("--abs-url", default=os.environ.get("FITBAUS_ABS_URL"))
    parser.add_argument("--refine-model-directory", help="Explicit offline full-book refinement with an existing local Whisper model")
    parser.add_argument("--screen-chunks", action="store_true", help="Prepare provisional acoustic screen chunks for private research (non-CUDA only; not qualified for publication)")
    args = parser.parse_args(argv)
    if not args.abs_url:
        parser.error("Provide --abs-url or FITBAUS_ABS_URL")
    from .abs_auth import authenticate
    from .narrator import read_config

    try:
        if not is_digest(args.job_id):
            raise SynthesisError("Invalid narration job ID")
        identifier(args.item_id)
        identifier(args.source_id)
        executable = shutil.which("ffprobe")
        config = read_config()
        with redirect_stdout(sys.stderr):
            library = authenticate(args.abs_url, args.source_id)
            result = bind_source(config, library, args.job_id, args.item_id, executable,
                                 model_directory=args.refine_model_directory, screen_chunks=args.screen_chunks)
        sys.stdout.write(canonical(result).decode("ascii") + "\n")
    except (OSError, ValueError, TypeError, KeyError, RecursionError, RuntimeError, SourceError, EOFError,
            GetPassWarning, OverflowError):
        print("Source binding blocked: verify local candidate, delivery, remote audio/EPUB and source identity.",
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
