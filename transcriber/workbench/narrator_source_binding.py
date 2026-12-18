"""Read-only binding of a private narration candidate to an exact remote audio revision."""

import argparse
from contextlib import redirect_stdout
from getpass import GetPassWarning
import os
import shutil
import sys
import time

from transcriber.audiobookshelf import identifier, parse_manifest, SourceError
from transcriber.narrator_synthesis import SynthesisError, canonical, is_digest, seal, sha
from .audiobook_epub_audit import audit, checked_item, delivery_binding, snapshot
from .audiobook_library import record_for, open_verified
from .narrator_timeline import MAX_TIMELINE_BYTES
from .narrator_timing import PIECE_SCHEMA, build_candidate, milliseconds
from .narrator_refined_candidate import SCHEMA as REFINED_SCHEMA, GRANULARITY, validate_refined, provenance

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
    if (not isinstance(candidate, dict) or candidate.get("schema") not in (PIECE_SCHEMA, REFINED_SCHEMA)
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
            or candidate.get("timing_granularity") != (GRANULARITY if candidate["schema"] == REFINED_SCHEMA else "accepted-piece")
            or seal({key: value for key, value in candidate.items() if key != "candidate_sha256"},
                    "candidate_sha256") != candidate):
        raise SynthesisError("Private source candidate does not match the mastered book")
    if candidate["schema"] == REFINED_SCHEMA:
        validate_refined(candidate)


def bind_source(config, library, job, item_id, ffprobe, *, ffmpeg=None, model_directory=None):
    if not is_digest(job):
        raise SynthesisError("Invalid narration job ID")
    item_id = identifier(item_id)
    record, _ = record_for(config, job)
    binding = delivery_binding(config, library, record)
    candidate = build_candidate(config, job, ffprobe, ffmpeg=ffmpeg,
                                reconstruct=True, piece_timing=True)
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
                     if candidate["schema"] == REFINED_SCHEMA else {})}, "binding_sha256")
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
        if executable is None:
            raise SynthesisError("FFprobe not found on PATH")
        config = read_config()
        with redirect_stdout(sys.stderr):
            library = authenticate(args.abs_url, args.source_id)
            result = bind_source(config, library, args.job_id, args.item_id, executable,
                                 model_directory=args.refine_model_directory)
        sys.stdout.write(canonical(result).decode("ascii") + "\n")
    except (OSError, ValueError, TypeError, KeyError, RecursionError, RuntimeError, SourceError, EOFError,
            GetPassWarning, OverflowError):
        print("Source binding blocked: verify local candidate, delivery, remote audio/EPUB and source identity.",
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
