"""Read-only source-text candidate for an admitted CUDA audiobook."""

import argparse
from pathlib import Path
import shutil
import sys

from . import narrator_cuda_completion as completion
from . import narrator_cuda_mastering as mastering
from .narrator_qualification import canonical, is_digest, sha
from .narrator_synthesis import SynthesisError, atomic_bytes, read_object, seal
from .workbench import audiobook_library, audiobook_projects
from .workbench.narrator_alignment import reconstruct_timeline, verify_decoded
from .workbench.narrator_piece_timing import piece_ranges, refinement_summary
from .workbench.narrator_timeline import MAX_TIMELINE_BYTES, TIMELINE_NAME, build_timeline
from .workbench.narrator_timing import PIECE_SCHEMA, candidate_windows, encoded_timing, probe_audio


def selected_ranges(base, overlay, job, plan, ledger, timeline, *, screen_evidence=None):
    ranges = []
    for segment, entry, row in zip(plan["segments"], ledger["segments"], timeline["segments"]):
        index = segment["index"]
        original = read_object(base / f"{index:06d}.json", completion.LIMIT)
        layout = original["layout"]
        parts = []
        for piece, selection in enumerate(entry["pieces"]):
            span = layout["pieces"][piece]
            _, raw, _ = completion.get_candidate(
                base, overlay / f"{index:06d}", job, segment, layout, selection["candidate"])
            parts.append((span["start"], span["end"], raw))
        ranges.extend(piece_ranges(segment, row, parts, screen_evidence=screen_evidence))
    return ranges


def build(root, plan_digest, job_id, project_id, book_id, handoff_digest, *, ffprobe, ffmpeg, screen_chunks=False):
    screen_evidence = [] if screen_chunks else None
    if not all(is_digest(v) for v in (plan_digest, job_id, project_id, book_id, handoff_digest)):
        raise SynthesisError("Invalid CUDA source candidate identity")
    with completion.opened(root, plan_digest, job_id) as (base, overlay, job, plan):
        ledger = mastering.checked_ledger(base, overlay, job, plan)
        directory = Path(root) / mastering.STORE / plan_digest
        config = {"work_dir": str(directory)}
        project, raw = audiobook_projects.read_project(config, project_id)
        source = mastering.source_epub(base, raw)
        handoff = mastering.checked_bundle(directory, job, plan, ledger, source, raw)
        if (handoff["handoff_sha256"] != handoff_digest or handoff["project_id"] != project_id
                or handoff["book_id"] != book_id or project["plan_sha256"] != plan_digest):
            raise SynthesisError("CUDA source candidate differs from native admission")
        record, audio = audiobook_library.record_for(config, job_id)
        def load(segment):
            return mastering.load_segment(base, overlay, job, plan, ledger, segment["index"])

        with audiobook_library.open_verified(config, job_id, record)[0]:
            timeline = read_object(audio.parent / TIMELINE_NAME, MAX_TIMELINE_BYTES)
            if (build_timeline(plan, record, timeline["segments"]) != timeline
                    or reconstruct_timeline(plan, record, load) != timeline):
                raise SynthesisError("CUDA source timeline does not reproduce accepted checkpoints")
            timing = encoded_timing(timeline, *probe_audio(ffprobe, audio))
            alignment = verify_decoded(ffmpeg, audio, plan, timeline, load)
            ranges = (selected_ranges(base, overlay, job, plan, ledger, timeline, screen_evidence=screen_evidence)
                      if screen_chunks else selected_ranges(base, overlay, job, plan, ledger, timeline))
        if (mastering.checked_bundle(directory, job, plan, ledger, source, raw) != handoff
                or mastering.checked_ledger(base, overlay, job, plan) != ledger
                or selected_ranges(base, overlay, job, plan, ledger, timeline) != ranges):
            raise SynthesisError("CUDA source evidence changed during candidate preparation")
        candidate = seal({
            "schema": PIECE_SCHEMA, "job_id": job_id, "book_id": book_id,
            "source_sha256": timeline["source_sha256"], "plan_sha256": plan_digest,
            "timeline_sha256": timeline["timeline_sha256"], "m4b_sha256": record["m4b_sha256"],
            "m4b_bytes": record["m4b_bytes"], "timing": timing,
            "timeline_origin": "captured", "alignment": alignment,
            "text_basis": "intended-source-text", "timing_granularity": "accepted-piece",
            "playback_qualified": False, "publication_authorized": False,
            "windows": candidate_windows(timeline, timing, ranges=ranges),
            "piece_ranges": ranges, "refinement": refinement_summary(ranges),
        }, "candidate_sha256")
        if len(canonical(candidate)) > MAX_TIMELINE_BYTES:
            raise SynthesisError("CUDA source candidate exceeds its size limit")
        if screen_chunks:
            from .workbench.narrator_screen_candidate import make_candidate
            return make_candidate(candidate, screen_evidence)
        return candidate


def main(argv=None):
    parser = argparse.ArgumentParser(description="Prepare a private CUDA source candidate without inference")
    parser.add_argument("--work-dir", type=Path, required=True)
    for name in ("plan-sha256", "job-id", "project-id", "book-id", "handoff-sha256"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--screen-chunks", action="store_true")
    args = parser.parse_args(argv)
    try:
        if sys.platform != "linux":
            raise SynthesisError("Run CUDA source preparation in WSL")
        if not args.output.is_absolute() or args.output.exists() or args.output.is_symlink():
            raise SynthesisError("Use a new private candidate report path")
        ffprobe, ffmpeg = shutil.which("ffprobe"), shutil.which("ffmpeg")
        if not ffprobe or not ffmpeg:
            raise SynthesisError("FFmpeg and FFprobe are required in WSL")
        result = build(args.work_dir, args.plan_sha256, args.job_id, args.project_id,
                       args.book_id, args.handoff_sha256, ffprobe=ffprobe, ffmpeg=ffmpeg, screen_chunks=args.screen_chunks)
        raw = canonical(result)
        atomic_bytes(args.output, raw)
        print(canonical({"job_id": args.job_id, "report_sha256": sha(raw)}).decode("ascii"), flush=True)
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError, RuntimeError, AttributeError):
        print("CUDA source preparation blocked: verify the original sealed job and mastered audio.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
