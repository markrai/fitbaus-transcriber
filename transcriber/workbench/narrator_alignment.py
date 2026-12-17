"""Bounded, read-only PCM alignment checks for retained narration."""

from array import array
import math
from pathlib import Path
import subprocess
import sys
import tempfile

from transcriber.narrator_synthesis import SAMPLE_RATE, SynthesisError, audio_info, read_object
from transcriber.narrator_jobs import sealed_job, verified_segment, VERSIONED_JOB_SCHEMAS
from . import narrator_routes
from .narrator_timeline import PAUSE_FRAMES, build_timeline, segment_range
from .audiobook import MAX_FFMPEG_BYTES, read_wav

BLOCK_FRAMES = SAMPLE_RATE
STRIDE = 4
MIN_CORRELATION = 0.90
QUIET_REFERENCE_RMS = 32
QUIET_DECODED_RMS = 128
MAX_TAIL_FRAMES = 1048
MAX_SHORT_FRAMES = 24
DECODE_TIMEOUT = 3600


def safe_directory(path):
    if (not path.is_dir() or path.is_symlink()
            or getattr(path, "is_junction", lambda: False)()):
        raise SynthesisError("Invalid retained checkpoint directory")


def checkpoint_reader(config, record, plan):
    root = Path(config["work_dir"])
    store = root / "narrator-research"
    directory = store / record["job_id"]
    for path in (root, store, directory):
        safe_directory(path)
    job = sealed_job(read_object(directory / "job.json", 16384), record["job_id"])
    if (job["plan_sha256"] != record["plan_sha256"] or job["segment_count"] != plan["segment_count"]):
        raise SynthesisError("Retained job does not match mastered plan")
    if job["schema"] in VERSIONED_JOB_SCHEMAS:
        narrator_routes.retained_policy(directory, job)

    def load(segment):
        found = verified_segment(directory, job, segment)
        if found is None:
            raise SynthesisError("Every retained narration checkpoint is required")
        return found[0]

    return job, load


def reconstruct_timeline(plan, record, load):
    ranges = []
    cursor, prior = 0, None
    for segment in plan["segments"]:
        if prior is not None and prior != segment["section_index"]:
            cursor += PAUSE_FRAMES
        info = audio_info(load(segment))
        row = segment_range(segment, cursor, info["frames"], info["audio_sha256"])
        ranges.append(row)
        cursor = row["end_frame"]
        prior = segment["section_index"]
    return build_timeline(plan, record, ranges)


def samples(raw):
    values = array("h")
    if len(raw) % 2:
        raise SynthesisError("Decoded audio is not complete PCM16")
    values.frombytes(raw)
    if sys.byteorder != "little":
        values.byteswap()
    return values


def compare_block(reference, decoded):
    if len(reference) != len(decoded) or not reference:
        raise SynthesisError("Decoded audio is shorter than the retained program")
    a, b = reference[::STRIDE], decoded[::STRIDE]
    energy_a = sum(x * x for x in a)
    energy_b = sum(x * x for x in b)
    if energy_a <= len(a) * QUIET_REFERENCE_RMS ** 2:
        if energy_b > len(b) * QUIET_DECODED_RMS ** 2:
            raise SynthesisError("Unexpected decoded sound in a quiet reference block")
        return None
    if not energy_b:
        raise SynthesisError("Decoded speech block is silent")
    correlation = sum(x * y for x, y in zip(a, b)) / math.sqrt(energy_a * energy_b)
    if correlation < MIN_CORRELATION:
        raise SynthesisError("Decoded audio does not align with retained checkpoint samples")
    return min(1.0, correlation)


def compare_program(stream, plan, timeline, load, decoded_frames):
    expected = timeline["program_frames"]
    if not expected - MAX_SHORT_FRAMES <= decoded_frames <= expected + MAX_TAIL_FRAMES:
        raise SynthesisError("Decoded length does not match retained narration")
    cursor = 0
    checked, quiet = 0, 0
    minimum = 1.0
    for segment, row in zip(plan["segments"], timeline["segments"]):
        gap = row["start_frame"] - cursor
        if gap:
            if gap != PAUSE_FRAMES:
                raise SynthesisError("Invalid chapter gap")
            block = samples(stream.read(gap * 2))
            if compare_block([0] * gap, block) is not None:
                raise SynthesisError("Invalid chapter gap evidence")
            quiet += 1
        raw = load(segment)
        info = audio_info(raw)
        if (info["audio_sha256"] != row["checkpoint_audio_sha256"]
                or info["frames"] != row["end_frame"] - row["start_frame"]):
            raise SynthesisError("Checkpoint changed during alignment")
        reference = read_wav(raw)
        available = min(len(reference), decoded_frames - row["start_frame"])
        if available <= 0 or (available != len(reference) and row["end_frame"] != expected):
            raise SynthesisError("Decoded segment is truncated")
        for start in range(0, available, BLOCK_FRAMES):
            count = min(BLOCK_FRAMES, available - start)
            score = compare_block(reference[start:start + count], samples(stream.read(count * 2)))
            if score is None:
                quiet += 1
            else:
                minimum = min(minimum, score)
                checked += 1
        cursor = row["end_frame"]
    if cursor != expected or not checked:
        raise SynthesisError("No usable decoded alignment evidence")
    tail = max(0, decoded_frames - expected)
    if len(stream.read(tail * 2)) != tail * 2 or stream.read(1):
        raise SynthesisError("Decoded PCM size changed")
    return {"basis": "checkpoint-pcm-vs-decoded-aac/v1", "decoded_frames": decoded_frames,
            "checked_blocks": checked, "quiet_blocks": quiet,
            "min_correlation": round(minimum, 6), "block_frames": BLOCK_FRAMES,
            "stride": STRIDE, "min_required_correlation": MIN_CORRELATION,
            "tail_delta_frames": decoded_frames - expected}


def verify_decoded(executable, path, plan, timeline, load):
    limit = (timeline["program_frames"] + MAX_TAIL_FRAMES + 4096) * 2
    if limit > MAX_FFMPEG_BYTES + 16384:
        raise SynthesisError("Decoded audio exceeds alignment size limit")
    with tempfile.TemporaryDirectory(prefix="fitbaus-alignment-") as temporary:
        pcm = Path(temporary) / "decoded.pcm"
        command = [executable, "-nostdin", "-v", "error", "-xerror",
                   "-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2",
                   "-threads", "1", "-i", str(path), "-map", "0:a:0", "-vn", "-sn", "-dn",
                   "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le",
                   "-f", "s16le", "-fs", str(limit), str(pcm)]
        try:
            subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=True, timeout=DECODE_TIMEOUT)
        except (OSError, subprocess.SubprocessError):
            raise SynthesisError("Bounded audiobook decode failed") from None
        size = pcm.stat().st_size
        if size % 2 or size > limit:
            raise SynthesisError("Invalid decoded PCM size")
        with pcm.open("rb") as stream:
            return compare_program(stream, plan, timeline, load, size // 2)
