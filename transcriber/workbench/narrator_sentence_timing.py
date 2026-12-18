"""Bounded offline pilot for measured source-sentence alignment."""

import argparse
import hashlib
import importlib.metadata
import io
from pathlib import Path
import shutil
import sys
import tempfile
import time
import wave

from transcriber.model import MODEL_FILES, model_present
from transcriber.narrator_fidelity import normalized_words
from transcriber.narrator_planner import sentence_starts
from transcriber.narrator_synthesis import SAMPLE_RATE, SynthesisError, audio_info, canonical, read_object, seal, sha
from .audiobook_library import open_verified, record_for
from .narrator_alignment import checkpoint_reader, reconstruct_timeline
from .narrator_piece_timing import collect_ranges
from . import narrator_pause_timing as pause_timing
from .narrator_word_evidence import finite_real
from .narrator_timing import build_candidate, checked_plan, checked_timeline

SCHEMA = "fitbaus.narrator-sentence-timing-pilot/v1"
BOUNDARY_SCHEMA = "fitbaus.narrator-pause-timing-pilot/v1"
MAX_PILOT_BYTES = 64 * 1024 * 1024
MAX_PIECES = 12
MIN_CUE_FRAMES = 15 * SAMPLE_RATE
MAX_WORDS = 2000
MIN_PROBABILITY = 0.6
MAX_MODEL_BYTES = 2 * 1024 ** 3


def sentence_spans(text):
    cuts = [0, *sorted(sentence_starts(text)), len(text)]
    return [(a, b) for a, b in zip(cuts, cuts[1:]) if text[a:b].strip()]


def select_pieces(ranges, count, *, excluded=()):
    if type(count) is not int or not 1 <= count <= MAX_PIECES:
        raise SynthesisError("Select between one and twelve pilot pieces")
    excluded = set(excluded)
    eligible = [row for row in ranges if (row["segment_index"], row["piece_index"]) not in excluded
                and row["end_frame"] - row["start_frame"] > MIN_CUE_FRAMES
                and len(sentence_spans(row["source_text"])) > 1]
    if len(eligible) <= count:
        return eligible, len(eligible)
    return [eligible[(2 * i + 1) * len(eligible) // (2 * count)] for i in range(count)], len(eligible)


def measure_sentences(row, words):
    text = row["source_text"]
    spans = sentence_spans(text)
    tokens = [normalized_words(text[a:b]) for a, b in spans]
    expected = [word for group in tokens for word in group]
    if len(spans) < 2 or not all(tokens) or not 0 < len(expected) <= MAX_WORDS:
        return None, "unsupported_source_spans"
    if not isinstance(words, list) or len(words) != len(expected):
        return None, "word_count_mismatch"
    duration = row["untrimmed_end_frame"] - row["untrimmed_start_frame"]
    previous = 0
    measured = []
    for token, word in zip(expected, words):
        if not isinstance(word, dict) or not isinstance(word.get("text"), str):
            return None, "invalid_word_evidence"
        if normalized_words(word["text"]) != [token]:
            return None, "word_mismatch"
        start, end, probability = (finite_real(word.get(key)) for key in ("start_s", "end_s", "probability"))
        if (any(v is None for v in (start, end, probability))
                or not MIN_PROBABILITY <= probability <= 1):
            return None, "uncertain_word"
        start_frame, end_frame = round(start * SAMPLE_RATE), round(end * SAMPLE_RATE)
        if not 0 <= previous <= start_frame < end_frame <= duration:
            return None, "invalid_word_timing"
        measured.append((start_frame, end_frame))
        previous = end_frame
    result = []
    index = 0
    for sentence_index, ((a, b), group) in enumerate(zip(spans, tokens)):
        start = row["untrimmed_start_frame"] + measured[index][0]
        end = row["untrimmed_start_frame"] + measured[index + len(group) - 1][1]
        if end <= row["start_frame"] or start >= row["end_frame"]:
            return None, "word_outside_piece_cue"
        start, end = max(start, row["start_frame"]), min(end, row["end_frame"])
        if end <= start:
            return None, "collapsed_sentence"
        result.append({"sentence_index": sentence_index, "text": text[a:b],
                       "source_start_char": row["source_start_char"] + a,
                       "source_end_char": row["source_start_char"] + b,
                       "start_frame": start, "end_frame": end})
        index += len(group)
    if "".join(cue["text"] for cue in result) != text:
        return None, "source_coverage_mismatch"
    return result, None


def piece_audio(raw, segment_row, piece):
    info = audio_info(raw)
    if info["audio_sha256"] != segment_row["checkpoint_audio_sha256"]:
        raise SynthesisError("Checkpoint changed during pilot")
    start = piece["untrimmed_start_frame"] - segment_row["start_frame"]
    end = piece["untrimmed_end_frame"] - segment_row["start_frame"]
    if not 0 <= start < end <= info["frames"]:
        raise SynthesisError("Pilot piece exceeds checkpoint")
    if start == 0 and end == info["frames"]:
        return raw
    with wave.open(io.BytesIO(raw), "rb") as source:
        source.setpos(start)
        data = source.readframes(end - start)
    if len(data) != (end - start) * 2:
        raise SynthesisError("Pilot PCM slice is truncated")
    output = io.BytesIO()
    with wave.open(output, "wb") as destination:
        destination.setparams((1, 2, SAMPLE_RATE, end - start, "NONE", "not compressed"))
        destination.writeframes(data)
    return output.getvalue()


def model_identity(path):
    if (not path.is_dir() or path.is_symlink() or not model_present(path)
            or {entry.name for entry in path.iterdir()} != set(MODEL_FILES)):
        raise SynthesisError("Select an existing prepared four-file Whisper model directory")
    total, rows = 0, []
    for name in sorted(MODEL_FILES):
        item = path / name
        if item.is_symlink() or not item.is_file():
            raise SynthesisError("Invalid local model file")
        digest = hashlib.sha256()
        size = 0
        with item.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                total += len(chunk)
                if total > MAX_MODEL_BYTES:
                    raise SynthesisError("Local pilot model exceeds the size limit")
                digest.update(chunk)
        if size != item.stat().st_size:
            raise SynthesisError("Local model changed during verification")
        rows.append({"name": name, "bytes": size, "sha256": digest.hexdigest()})
    return sha(canonical(rows))


class OfflineWords:
    def __init__(self, path):
        self.path = path
        self.digest = model_identity(path)
        self.versions = {name: importlib.metadata.version(name)
                         for name in ("faster-whisper", "ctranslate2", "av")}
        if self.versions["faster-whisper"] != "1.2.1":
            raise SynthesisError("Pilot requires Faster-Whisper 1.2.1")
        self.model = None

    def __call__(self, raw):
        if self.model is None:
            from faster_whisper import WhisperModel
            self.model = WhisperModel(str(self.path), device="cpu", compute_type="int8",
                                      cpu_threads=2, num_workers=1, local_files_only=True)
        with tempfile.TemporaryDirectory(prefix="fitbaus-sentence-pilot-") as temporary:
            wav = Path(temporary) / "piece.wav"
            wav.write_bytes(raw)
            segments, _ = self.model.transcribe(str(wav), language="en", task="transcribe",
                                                beam_size=1, best_of=1, temperature=0.0,
                                                condition_on_previous_text=False, vad_filter=False,
                                                word_timestamps=True)
            words = []
            for segment in segments:
                for word in segment.words or ():
                    if len(words) >= MAX_WORDS:
                        raise SynthesisError("Pilot recognition exceeds word limit")
                    words.append({"text": word.word, "start_s": finite_real(word.start),
                                  "end_s": finite_real(word.end),
                                  "probability": finite_real(word.probability)})
        return words


def development_exclusions(report, candidate, ranges):
    if (not isinstance(report, dict) or report.get("schema") not in (SCHEMA, BOUNDARY_SCHEMA)
            or any(report.get(key) != candidate[key] for key in
                   ("job_id", "book_id", "m4b_sha256", "timeline_sha256"))
            or seal({k: v for k, v in report.items() if k != "pilot_sha256"}, "pilot_sha256") != report):
        raise SynthesisError("Development report does not match the exact retained book")
    results = report.get("results")
    if (not isinstance(results, list) or not 1 <= len(results) <= MAX_PIECES
            or report.get("sampled_pieces") != len(results)):
        raise SynthesisError("Invalid development sample inventory")
    known = {(row["segment_index"], row["piece_index"]): row for row in ranges}
    excluded = set()
    for result in results:
        key = (result["segment_index"], result["piece_index"])
        row = known.get(key)
        if (row is None or key in excluded or result.get("source_text_sha256") != row["source_text_sha256"]
                or result.get("piece_start_frame") != row["untrimmed_start_frame"]
                or result.get("piece_end_frame") != row["untrimmed_end_frame"]):
            raise SynthesisError("Development piece identity changed")
        excluded.add(key)
    return excluded


def exclusion_history(reports, candidate, ranges):
    if not reports or reports[0].get("schema") != SCHEMA:
        raise SynthesisError("Supply the original strict pilot first")
    excluded, digests = set(), []
    for report in reports:
        if report.get("schema") == BOUNDARY_SCHEMA:
            parents = report.get("development_pilot_sha256s",
                                 [report.get("development_pilot_sha256")])
            if (parents != digests or report.get("excluded_pieces") !=
                    [list(key) for key in sorted(excluded)]):
                raise SynthesisError("Prior pause pilot exclusion history is incomplete or changed")
        elif digests:
            raise SynthesisError("Only one original strict pilot is supported")
        keys = development_exclusions(report, candidate, ranges)
        if keys & excluded or report["pilot_sha256"] in digests:
            raise SynthesisError("Prior pilot samples overlap")
        if (report.get("model_sha256") != reports[0].get("model_sha256")
                or report.get("versions") != reports[0].get("versions")):
            raise SynthesisError("Prior pilot model or runtime differs")
        excluded.update(keys)
        digests.append(report["pilot_sha256"])
    return excluded, digests


def run_pilot(config, job, ffprobe, model_path, count, *, development_report=None, prior_reports=()):
    candidate = build_candidate(config, job, ffprobe, reconstruct=True, piece_timing=True)
    record, path = record_for(config, job)
    with open_verified(config, job, record)[0]:
        plan = checked_plan(config, record, path.parent)
        retained, load = checkpoint_reader(config, record, plan)
        timeline = reconstruct_timeline(plan, record, load)
        ranges = collect_ranges(config, retained, plan, timeline)
        if (record["book_id"] != candidate["book_id"] or timeline["timeline_sha256"] != candidate["timeline_sha256"]
                or ranges != candidate["piece_ranges"]):
            raise SynthesisError("Pilot inputs differ from verified source candidate")
        reports = [development_report, *prior_reports] if development_report is not None else []
        if prior_reports and not reports:
            raise SynthesisError("Original strict pilot required")
        excluded, digests = exclusion_history(reports, candidate, ranges) if reports else (set(), [])
        selected, eligible = select_pieces(ranges, count, excluded=excluded)
        if development_report is not None and len(selected) != count:
            raise SynthesisError("Not enough fresh eligible pieces for the frozen pilot")
        reader = OfflineWords(model_path)
        if development_report is not None and (reader.digest != development_report.get("model_sha256")
                or reader.versions != development_report.get("versions")):
            raise SynthesisError("Use the same prepared model and verifier environment as the development pilot")
        results = []
        for row in selected:
            segment_index = row["segment_index"]
            raw = piece_audio(load(plan["segments"][segment_index]), timeline["segments"][segment_index], row)
            started = time.perf_counter()
            words = reader(raw)
            inference_s = round(time.perf_counter() - started, 3)
            if development_report is None:
                cues, reason = measure_sentences(row, words)
                evidence = None
            else:
                cues, reason, evidence = pause_timing.measure_boundaries(row, words, raw)
            results.append({"segment_index": segment_index, "piece_index": row["piece_index"],
                            "checkpoint_audio_sha256": timeline["segments"][segment_index]["checkpoint_audio_sha256"],
                            "probe_audio_sha256": sha(raw), "source_text_sha256": row["source_text_sha256"],
                            "piece_start_frame": row["untrimmed_start_frame"],
                            "piece_end_frame": row["untrimmed_end_frame"], "words": words,
                            "inference_s": inference_s,
                            "original_cue_frames": row["end_frame"] - row["start_frame"],
                            "state": "measured_candidate" if cues is not None else "retain_piece",
                            "reason": reason, "sentences": cues or [],
                            **({"boundaries": evidence} if evidence is not None else {})})
    with open_verified(config, job, record)[0]:
        if checked_plan(config, record, path.parent) != plan:
            raise SynthesisError("Source plan changed during pilot")
        current, current_load = checkpoint_reader(config, record, plan)
        if current != retained or reconstruct_timeline(plan, record, current_load) != timeline:
            raise SynthesisError("Checkpoint identity changed during pilot")
        checked_timeline(path.parent, record, plan, timeline, reconstruct=True)
        if collect_ranges(config, current, plan, timeline) != ranges:
            raise SynthesisError("Piece ranges changed during pilot")
        if model_identity(model_path) != reader.digest:
            raise SynthesisError("Pilot model changed during measurement")
    before = [row["original_cue_frames"] for row in results]
    after = [frames for row in results for frames in (
        [cue["end_frame"] - cue["start_frame"] for cue in row["sentences"]]
        or [row["original_cue_frames"]])]
    report = seal({"schema": BOUNDARY_SCHEMA if development_report is not None else SCHEMA,
                 "job_id": job, "book_id": record["book_id"],
                 "m4b_sha256": record["m4b_sha256"], "timeline_sha256": timeline["timeline_sha256"],
                 "candidate_sha256": candidate["candidate_sha256"],
                 "model_sha256": reader.digest, "versions": reader.versions,
                 "settings": {"device": "cpu", "compute_type": "int8", "cpu_threads": 2,
                              "language": "en", "beam_size": 1, "vad_filter": False,
                              "word_timestamps": True, "minimum_word_probability": MIN_PROBABILITY},
                 "eligible_pieces": eligible, "sampled_pieces": len(results),
                 "measured_pieces": sum(row["state"] == "measured_candidate" for row in results),
                 "sample_audio_s": round(sum(row["piece_end_frame"] - row["piece_start_frame"]
                                             for row in results) / SAMPLE_RATE, 3),
                 "inference_s": round(sum(row["inference_s"] for row in results), 3),
                 "mean_original_cue_s": round(sum(before) / len(before) / SAMPLE_RATE, 3) if before else None,
                 "mean_refined_cue_s": round(sum(after) / len(after) / SAMPLE_RATE, 3) if after else None,
                 "max_refined_cue_s": round(max(after) / SAMPLE_RATE, 3) if after else None,
                 "publication_authorized": False, "playback_qualified": False,
                 "results": results,
                 **({"boundary_policy": pause_timing.settings(),
                     "development_pilot_sha256": development_report["pilot_sha256"],
                     "development_pilot_sha256s": digests,
                     "excluded_pieces": [list(key) for key in sorted(excluded)],
                     "accepted_boundaries": sum(b["state"] == "accepted" for row in results for b in row["boundaries"]),
                     "total_boundaries": sum(len(row["boundaries"]) for row in results),
                     "original_cues_over_15s": sum(frames > MIN_CUE_FRAMES for frames in before),
                     "refined_cues_over_15s": sum(frames > MIN_CUE_FRAMES for frames in after),
                     "refined_cue_count": len(after)}
                    if development_report is not None else {})}, "pilot_sha256")
    if len(canonical(report)) > MAX_PILOT_BYTES:
        raise SynthesisError("Private pilot report exceeds size limit")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Private bounded CPU sentence timing pilot")
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--model-directory", type=Path, required=True)
    parser.add_argument("--sample-count", type=int, default=8, choices=range(1, MAX_PIECES + 1))
    parser.add_argument("--exclude-pilot", type=Path, action="append", default=[],
                        help="Repeat in chronological order: original strict pilot, then every examined pause pilot")
    args = parser.parse_args(argv)
    from .narrator import read_config

    try:
        executable = shutil.which("ffprobe")
        if executable is None:
            raise SynthesisError("FFprobe not found on PATH")
        if len(args.exclude_pilot) > 16:
            raise SynthesisError("Too many prior pilot reports")
        reports = [read_object(path, MAX_PILOT_BYTES) for path in args.exclude_pilot]
        if any(not isinstance(report, dict) for report in reports):
            raise SynthesisError("Invalid development report")
        result = run_pilot(read_config(), args.job_id, executable,
                           args.model_directory.resolve(strict=True), args.sample_count,
                           development_report=reports[0] if reports else None, prior_reports=reports[1:])
        sys.stdout.write(canonical(result).decode("ascii") + "\n")
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, ImportError):
        print("Sentence timing pilot blocked: check retained inputs, decoded integrity and local model.",
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
