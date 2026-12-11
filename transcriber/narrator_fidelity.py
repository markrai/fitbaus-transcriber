import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unicodedata

from . import gpu_ownership
from .narrator_qualification import canonical, edit_distance, is_digest, read_json, sha
from .narrator_synthesis import MAX_AUDIO_BYTES, MAX_SEGMENT_CHARS, PLAN_SCHEMA, atomic_bytes, audio_info, seal

SCHEMA = "fitbaus.narrator-fidelity/v1"
MAX_SEGMENTS = 16
MAX_INPUT_JSON = 4 * 1024 * 1024
MODES = ("q8", "q4", "b8d4", "b4d8")


def normalized_words(text):
    text = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    text = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text)
    return re.findall(r"[^\W_]+(?:'[^\W_]+)*", text, flags=re.UNICODE)


def align_words(expected, actual):
    if len(expected) > 2000 or len(actual) > 2000:
        raise ValueError("Transcript exceeds bounded word alignment")
    n, m = len(expected), len(actual)
    dp = [list(range(m + 1))]
    for i in range(1, n + 1):
        row = [i]
        previous = dp[-1]
        for j in range(1, m + 1):
            row.append(min(previous[j] + 1, row[j - 1] + 1,
                           previous[j - 1] + (expected[i - 1] != actual[j - 1])))
        dp.append(row)
    changes = []
    i, j = n, m
    while i or j:
        if i and j and expected[i - 1] == actual[j - 1] and dp[i][j] == dp[i - 1][j - 1]:
            i, j = i - 1, j - 1
        elif i and j and dp[i][j] == dp[i - 1][j - 1] + 1:
            changes.append({"op": "substitution", "reference_index": i - 1,
                            "expected": expected[i - 1], "actual": actual[j - 1]})
            i, j = i - 1, j - 1
        elif i and dp[i][j] == dp[i - 1][j] + 1:
            changes.append({"op": "deletion", "reference_index": i - 1, "expected": expected[i - 1]})
            i -= 1
        else:
            changes.append({"op": "insertion", "reference_index": i, "actual": actual[j - 1]})
            j -= 1
    return list(reversed(changes))


def score(expected, actual):
    ref, hyp = normalized_words(expected), normalized_words(actual)
    if not ref:
        raise ValueError("Reference contains no scorable words")
    changes = align_words(ref, hyp)
    counts = {op: sum(row["op"] == op for row in changes)
              for op in ("substitution", "deletion", "insertion")}
    ref_chars, hyp_chars = " ".join(ref), " ".join(hyp)
    char_edits = edit_distance(ref_chars, hyp_chars)
    tail = ref[-8:]
    return {"reference_words": len(ref), "transcript_words": len(hyp),
            "word_edits": len(changes), "word_error_rate": len(changes) / len(ref),
            "reference_chars": len(ref_chars), "character_edits": char_edits,
            "character_error_rate": char_edits / len(ref_chars), **counts,
            "expected_ending": " ".join(tail), "transcript_ending": " ".join(hyp[-len(tail):]),
            "ending_exact": hyp[-len(tail):] == tail, "changes": changes}


def aggregate(rows):
    totals = {key: sum(row["score"][key] for row in rows) for key in
              ("reference_words", "word_edits", "reference_chars", "character_edits",
               "substitution", "deletion", "insertion")}
    return {**totals, "word_error_rate": totals["word_edits"] / totals["reference_words"],
            "character_error_rate": totals["character_edits"] / totals["reference_chars"],
            "exact_endings": sum(row["score"]["ending_exact"] for row in rows),
            "segments": len(rows)}


def checked_inputs(plan, report):
    if (plan.get("schema") != PLAN_SCHEMA or not is_digest(plan.get("plan_sha256"))
            or seal({k: v for k, v in plan.items() if k != "plan_sha256"}, "plan_sha256") != plan
            or type(plan.get("segment_count")) is not int
            or plan["segment_count"] != len(plan["segments"])):
        raise ValueError("Invalid sealed narration plan")
    if (report.get("plan_sha256") != plan["plan_sha256"]
            or not is_digest(report.get("job_id"))
            or report.get("status") != "listening_review_required"):
        raise ValueError("Experiment is incomplete or refers to another plan")
    modes = [mode for mode in MODES if mode in report]
    if len(modes) != 1 or report.get("schema") != f"fitbaus.mlx-{modes[0]}-experiment/v1":
        raise ValueError("Unsupported experiment mode")
    mode = modes[0]
    indices = report["indices"]
    if (not isinstance(indices, list) or not 1 <= len(indices) <= MAX_SEGMENTS
            or any(type(i) is not int or not 0 <= i < plan["segment_count"] for i in indices)
            or len(set(indices)) != len(indices)):
        raise ValueError("Invalid experiment indices")
    for index in indices:
        row = plan["segments"][index]
        if (row["index"] != index or not isinstance(row["text"], str)
                or not 0 < len(row["text"]) <= MAX_SEGMENT_CHARS
                or sha(row["text"].encode("utf-8")) != row["text_sha256"]):
            raise ValueError("Segment text identity mismatch")
    for key in ("bf16", mode):
        rows = report[key]
        if [row["index"] for row in rows] != indices:
            raise ValueError("Missing, duplicate or unordered experiment audio")
        for row in rows:
            if (row["mode"] != key or not is_digest(row["audio_sha256"])
                    or not is_digest(row["retained_audio_sha256"])):
                raise ValueError("Invalid audio identity")
    for baseline, candidate in zip(report["bf16"], report[mode]):
        if (baseline["identical_to_retained"] is not True
                or baseline["audio_sha256"] != baseline["retained_audio_sha256"]
                or candidate["retained_audio_sha256"] != baseline["audio_sha256"]):
            raise ValueError("Baseline audio identity or replay parity differs")
    return mode, indices


def verified_wav(directory, row):
    path = directory / f"{row['index']:06d}-{row['mode']}.wav"
    with path.open("rb") as stream:
        raw = stream.read(MAX_AUDIO_BYTES + 1)
    if len(raw) > MAX_AUDIO_BYTES or sha(raw) != row["audio_sha256"]:
        raise ValueError(f"Audio hash mismatch: {path.name}")
    audio_info(raw)
    return raw


def transcribe(model, raw, directory):
    path = directory / "sample.wav"
    path.write_bytes(raw)
    segments, _ = model.transcribe(str(path), language="en", beam_size=5, temperature=0.0,
                                   condition_on_previous_text=False, vad_filter=False)
    parts = [{"start": segment.start, "end": segment.end, "text": segment.text}
             for segment in segments]
    return " ".join(part["text"].strip() for part in parts).strip(), parts


def run(plan_path, experiment, output, model_name):
    plan = read_json(plan_path, MAX_INPUT_JSON)
    report = read_json(experiment / "report.json", MAX_INPUT_JSON)
    mode, indices = checked_inputs(plan, report)
    if output.resolve().is_relative_to(experiment.resolve()):
        raise ValueError("Keep fidelity reports outside original experiment evidence")
    for key in ("bf16", mode):
        for row in report[key]:
            verified_wav(experiment, row)
    output.mkdir(parents=False, exist_ok=False)
    result = {"schema": SCHEMA, "status": "running", "job_id": report["job_id"],
              "plan_sha256": plan["plan_sha256"], "experiment_report_sha256": sha(canonical(report)),
              "candidate": mode, "indices": indices, "model": model_name,
              "settings": {"device": "cuda", "compute_type": "float16", "language": "en",
                           "beam_size": 5, "temperature": 0.0,
                           "condition_on_previous_text": False, "vad_filter": False,
                           "local_files_only": True},
              "normalization": "NFKC, casefold, punctuation tokenization, comma-grouped digits; no number-word equivalence",
              "bf16": [], mode: [], "comparisons": []}
    def save():
        atomic_bytes(output / "report.json", canonical(result))
    save()
    try:
        os.environ["HF_HUB_OFFLINE"] = "1"
        from faster_whisper import WhisperModel
        result["versions"] = {name: importlib.metadata.version(name)
                              for name in ("faster-whisper", "ctranslate2", "av")}
        model = WhisperModel(model_name, device="cuda", compute_type="float16",
                             local_files_only=True)
        with tempfile.TemporaryDirectory(prefix="fitbaus-narrator-fidelity-") as temp:
            for position, index in enumerate(indices):
                expected = plan["segments"][index]["text"]
                for key in ("bf16", mode):
                    row = report[key][position]
                    raw = verified_wav(experiment, row)
                    transcript, timestamps = transcribe(model, raw, Path(temp))
                    result[key].append({"index": index, "audio_sha256": row["audio_sha256"],
                                        "expected": expected, "transcript": transcript,
                                        "asr_segments": timestamps, "score": score(expected, transcript)})
                    save()
                baseline, candidate = result["bf16"][-1]["score"], result[mode][-1]["score"]
                result["comparisons"].append({"index": index,
                    "bf16_wer": baseline["word_error_rate"], "candidate_wer": candidate["word_error_rate"],
                    "wer_delta": candidate["word_error_rate"] - baseline["word_error_rate"],
                    "bf16_ending_exact": baseline["ending_exact"], "candidate_ending_exact": candidate["ending_exact"]})
                save()
                print(f"Segment {index}: BF16 WER {baseline['word_error_rate']:.1%}, "
                      f"{mode} WER {candidate['word_error_rate']:.1%}, "
                      f"ending exact {baseline['ending_exact']}/{candidate['ending_exact']}", flush=True)
        result["aggregate"] = {key: aggregate(result[key]) for key in ("bf16", mode)}
        result["status"] = "review_required"
        save()
        print(json.dumps(result["aggregate"], indent=2), flush=True)
    except BaseException as error:
        result["status"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
        result["error_type"] = type(error).__name__
        save()
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline CUDA ASR qualification of retained MLX experiment WAVs")
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--experiment", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--model", default="large-v3")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if not args.worker:
            return gpu_ownership.supervise("heavy", [sys.executable, "-B", "-m",
                "transcriber.narrator_fidelity", "--plan", str(args.plan.absolute()),
                "--experiment", str(args.experiment.absolute()), "--output", str(args.output.absolute()),
                "--model", args.model, "--worker"])
        gpu_ownership.verify_worker("heavy")
        run(args.plan, args.experiment, args.output, args.model)
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, ImportError, KeyError, TypeError, AttributeError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
