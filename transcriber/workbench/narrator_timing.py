"""Read-only qualification of local encoded timing and source-text window candidates."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

from transcriber.contract import Cue, MAX_CUES, MAX_WINDOW_MS
from transcriber.narrator_synthesis import (
    MAX_JSON_BYTES, PLANNERS, SAMPLE_RATE, SynthesisError, canonical, read_object, seal, verify_plan,
)
from .audiobook_library import open_verified, record_for
from .narrator_timeline import MAX_TIMELINE_BYTES, TIMELINE_NAME, build_timeline
from .narrator_alignment import checkpoint_reader, reconstruct_timeline, verify_decoded
from .narrator_piece_timing import collect_ranges, refinement_summary

SCHEMA = "fitbaus.narrator-source-window-candidate/v2"
PIECE_SCHEMA = "fitbaus.narrator-source-window-candidate/v3"
MAX_PROBE_BYTES = 65536
AAC_PRIMING_FRAMES = 1024
MAX_DURATION_DELTA_FRAMES = 24


def probe_json(executable, path, options):
    command = [executable, "-v", "error", "-protocol_whitelist", "file,pipe",
               "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2", *options,
               "-of", "json", "-i", str(path)]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=30, check=True)
        if len(result.stdout) > MAX_PROBE_BYTES:
            raise SynthesisError("Encoded timing probe exceeded its output limit")
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise SynthesisError("Encoded timing probe failed") from None


def probe_audio(executable, path):
    streams = probe_json(executable, path, [
        "-select_streams", "a", "-show_entries",
        "stream=codec_name,profile,sample_rate,channels,time_base,start_pts,duration_ts",
    ])
    first = probe_json(executable, path, [
        "-select_streams", "a:0", "-read_intervals", "%+#1", "-show_packets",
        "-show_entries", "packet=pts,duration:packet_side_data=side_data_type,skip_samples,discard_padding",
    ])
    return streams, first


def encoded_timing(timeline, streams, first):
    if not isinstance(streams, dict) or not isinstance(first, dict):
        raise SynthesisError("Invalid encoded timing probe response")
    audio = streams.get("streams")
    if not isinstance(audio, list) or len(audio) != 1 or not isinstance(audio[0], dict):
        raise SynthesisError("Expected exactly one encoded audio stream")
    stream = audio[0]
    duration = stream.get("duration_ts")
    if (stream.get("codec_name") != "aac" or stream.get("profile") != "LC"
            or stream.get("sample_rate") != str(SAMPLE_RATE) or stream.get("channels") != 1
            or stream.get("time_base") != "1/" + str(SAMPLE_RATE)
            or type(stream.get("start_pts")) is not int or stream["start_pts"] != 0
            or type(duration) is not int or duration <= 0
            or abs(duration - timeline["program_frames"]) > MAX_DURATION_DELTA_FRAMES):
        raise SynthesisError("Encoded AAC stream does not match the expected PCM timing")
    packets = first.get("packets")
    if not isinstance(packets, list) or len(packets) != 1 or not isinstance(packets[0], dict):
        raise SynthesisError("Missing first AAC packet timing")
    packet = packets[0]
    side = packet.get("side_data_list")
    if (packet.get("pts") != -AAC_PRIMING_FRAMES or packet.get("duration") != AAC_PRIMING_FRAMES
            or not isinstance(side, list) or len(side) != 1 or not isinstance(side[0], dict)
            or side[0].get("side_data_type") != "Skip Samples"
            or side[0].get("skip_samples") != AAC_PRIMING_FRAMES
            or side[0].get("discard_padding") != 0):
        raise SynthesisError("AAC priming is missing or differs from the expected edit-list timing")
    return {"sample_rate": SAMPLE_RATE, "start_frame": 0, "duration_frames": duration,
            "priming_frames": AAC_PRIMING_FRAMES,
            "duration_delta_frames": duration - timeline["program_frames"],
            "basis": "aac-stream-metadata-and-first-packet"}


def milliseconds(frames):
    return (frames * 1000 + SAMPLE_RATE // 2) // SAMPLE_RATE


def candidate_windows(timeline, timing, *, ranges=None):
    end_ms = milliseconds(timing["duration_frames"])
    if end_ms <= 0:
        raise SynthesisError("Encoded duration is too short for a transcript candidate")
    windows = [{"start_ms": start, "end_ms": min(start + MAX_WINDOW_MS, end_ms), "cues": []}
               for start in range(0, end_ms, MAX_WINDOW_MS)]
    previous = 0
    for row in timeline["segments"] if ranges is None else ranges:
        start = milliseconds(row["start_frame"])
        end = min(milliseconds(row["end_frame"]), end_ms)
        if start < previous or end <= start:
            raise SynthesisError("Segment cannot be represented by a nonempty millisecond interval")
        previous = end
        for index in range(start // MAX_WINDOW_MS, (end - 1) // MAX_WINDOW_MS + 1):
            window = windows[index]
            cue = Cue(max(start, window["start_ms"]), min(end, window["end_ms"]), row["source_text"])
            if len(window["cues"]) >= MAX_CUES:
                raise SynthesisError("Narration candidate exceeds the window cue limit")
            value = {"start_ms": cue.start_ms, "end_ms": cue.end_ms,
                     "text": cue.text, "segment_index": row["segment_index"]}
            if ranges is not None:
                value["piece_index"] = row["piece_index"]
            window["cues"].append(value)
    return windows


def checked_plan(config, record, directory):
    root = Path(config["work_dir"])
    inputs = root / "inputs"
    selected = inputs / record["plan_sha256"]
    if any(path.is_symlink() or getattr(path, "is_junction", lambda: False)()
           for path in (root, inputs, selected, directory)):
        raise SynthesisError("Invalid retained narration input directory")
    source = read_object(selected / "source.json", MAX_JSON_BYTES)
    review = read_object(selected / "review.json", MAX_JSON_BYTES)
    plan = read_object(selected / "plan.json", MAX_JSON_BYTES)
    verify_plan(source, review, plan, planners=PLANNERS)
    if plan["plan_sha256"] != record["plan_sha256"]:
        raise SynthesisError("Retained plan does not match mastered book")
    return plan


def checked_timeline(directory, record, plan, rebuilt, *, reconstruct=False):
    path = directory / TIMELINE_NAME
    if not path.exists() and not path.is_symlink():
        if not reconstruct:
            raise SynthesisError("No retained source timeline; use --reconstruct with intact checkpoints")
        return rebuilt, "reconstructed"
    timeline = read_object(path, MAX_TIMELINE_BYTES)
    if not isinstance(timeline, dict) or not isinstance(timeline.get("segments"), list):
        raise SynthesisError("Invalid retained source timeline")
    if build_timeline(plan, record, timeline["segments"]) != timeline or rebuilt != timeline:
        raise SynthesisError("Retained timeline disagrees with verified checkpoints")
    return timeline, "captured"


def build_candidate(config, job, executable, *, ffmpeg=None, reconstruct=False, piece_timing=False, screen_chunks=False):
    if screen_chunks and not piece_timing:
        raise SynthesisError("Screen chunks require accepted piece timing")
    screen_evidence = [] if screen_chunks else None
    ffmpeg = ffmpeg or shutil.which("ffmpeg")
    if not ffmpeg:
        raise SynthesisError("FFmpeg not found on PATH")
    record, path = record_for(config, job)
    with open_verified(config, job, record)[0]:
        plan = checked_plan(config, record, path.parent)
        retained_job, load = checkpoint_reader(config, record, plan)
        rebuilt = reconstruct_timeline(plan, record, load)
        timeline, origin = checked_timeline(path.parent, record, plan, rebuilt, reconstruct=reconstruct)
        timing = encoded_timing(timeline, *probe_audio(executable, path))
        alignment = verify_decoded(ffmpeg, path, plan, timeline, load)
        ranges = (collect_ranges(config, retained_job, plan, timeline, screen_evidence=screen_evidence)
                  if screen_chunks else collect_ranges(config, retained_job, plan, timeline) if piece_timing else None)
    with open_verified(config, job, record)[0]:
        if checked_plan(config, record, path.parent) != plan:
            raise SynthesisError("Narration inputs changed during timing validation")
        current_job, current_load = checkpoint_reader(config, record, plan)
        if current_job != retained_job or reconstruct_timeline(plan, record, current_load) != rebuilt:
            raise SynthesisError("Retained checkpoints changed during timing validation")
        if checked_timeline(path.parent, record, plan, rebuilt, reconstruct=reconstruct) != (timeline, origin):
            raise SynthesisError("Source timeline changed during timing validation")
        if piece_timing and collect_ranges(config, current_job, plan, timeline) != ranges:
            raise SynthesisError("Retained piece timing changed during validation")
    candidate = seal({
        "schema": PIECE_SCHEMA if piece_timing else SCHEMA, "job_id": job, "book_id": record["book_id"],
        "source_sha256": timeline["source_sha256"], "plan_sha256": record["plan_sha256"],
        "timeline_sha256": timeline["timeline_sha256"], "m4b_sha256": record["m4b_sha256"],
        "m4b_bytes": record["m4b_bytes"], "timing": timing,
        "timeline_origin": origin, "alignment": alignment,
        "text_basis": "intended-source-text",
        "timing_granularity": "accepted-piece" if piece_timing else "segment",
        "playback_qualified": False, "publication_authorized": False,
        "windows": candidate_windows(timeline, timing, ranges=ranges),
        **({"piece_ranges": ranges, "refinement": refinement_summary(ranges)} if piece_timing else {}),
    }, "candidate_sha256")
    if len(canonical(candidate)) > MAX_TIMELINE_BYTES:
        raise SynthesisError("Narration window candidate exceeds its size limit")
    if screen_chunks:
        from .narrator_screen_candidate import make_candidate
        return make_candidate(candidate, screen_evidence)
    return candidate


def main(argv=None):
    parser = argparse.ArgumentParser(description="Generate a private, unqualified source-window candidate")
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--reconstruct", action="store_true", help="Rebuild a missing timeline from verified checkpoints; never replace an existing timeline")
    parser.add_argument("--piece-timing", action="store_true", help="Reuse accepted synthesis piece timing and digital silence edges")
    parser.add_argument("--screen-chunks", action="store_true", help="Prepare an unqualified acoustic screen-chunk candidate")
    args = parser.parse_args(argv)
    from .narrator import read_config

    try:
        executable = shutil.which("ffprobe")
        if executable is None:
            raise SynthesisError("FFprobe not found on PATH")
        candidate = build_candidate(read_config(), args.job_id, executable, reconstruct=args.reconstruct,
                                    piece_timing=args.piece_timing or args.screen_chunks, screen_chunks=args.screen_chunks)
        sys.stdout.write(canonical(candidate).decode("ascii") + "\n")
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        message = str(exc) if isinstance(exc, SynthesisError) else "Invalid or unavailable retained audiobook inputs"
        print("Timing candidate blocked: " + message, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
