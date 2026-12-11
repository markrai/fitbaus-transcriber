import argparse
import importlib.metadata
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import wave

from . import gpu_ownership, narrator_fidelity
from .narrator_qualification import MAX_JSON_BYTES, canonical, read_json, sha
from .narrator_synthesis import MAX_SEGMENT_CHARS, SynthesisError, atomic_bytes, audio_info, verify_plan

SCHEMA = "fitbaus.mlx-segmentation/v1"
SCORE_SCHEMA = "fitbaus.mlx-segmentation-fidelity/v1"
PRECISIONS = {"bf16": None, "q8": (8, 8), "b4d8": (4, 8), "b8d4": (8, 4)}
STRATEGIES = ("s0", "s1", "s2", "s3")
MAX_PIECES = 32
MAX_JOIN_FRAMES = 24000 * 240
MAX_JOIN_BYTES = MAX_JOIN_FRAMES * 2 + 1024


def bounded_spans(text, limit):
    start = 0
    spans = []
    while start < len(text):
        end = min(start + limit, len(text))
        if end < len(text):
            window = text[start:end]
            preferred = list(re.finditer(r"""(?:[.!?]["'”’)]*\s+|\n\n+)""", window))
            if preferred and preferred[-1].end() >= limit // 2:
                end = start + preferred[-1].end()
            elif not (text[end - 1].isspace() or text[end].isspace()):
                spaces = list(re.finditer(r"\s+", window))
                if not spaces:
                    raise SynthesisError("Cannot split without dividing a word")
                end = start + spaces[-1].end()
        spans.append((start, end))
        start = end
    return spans


def catalogue_spans(text):
    ends = [match.end() for match in re.finditer(r"(?m)^[ \t]*[0-9]+[ \t]*(?:\n[ \t]*)*", text)]
    if not ends or text[ends[-1]:].strip():
        raise SynthesisError("Expected catalogue entries ending in isolated page numbers")
    ends[-1] = len(text)
    spans = list(zip([0] + ends[:-1], ends))
    for i, (start, end) in enumerate(spans):
        blocks = [part.strip() for part in re.split(r"\n\s*\n", text[start:end].strip()) if part.strip()]
        if len(blocks) not in ((2, 3) if i == 0 else (3,)) or not blocks[-1].isdigit():
            raise SynthesisError("Unexpected catalogue entry structure")
    return spans


def strategies(text):
    if not isinstance(text, str) or not 0 < len(text) <= MAX_SEGMENT_CHARS or not text.strip():
        raise SynthesisError("Expected one bounded source segment")
    layouts = {"s0": [(0, len(text))], "s1": bounded_spans(text, 400),
               "s2": bounded_spans(text, 200), "s3": catalogue_spans(text)}
    result = {}
    for key, spans in layouts.items():
        rows = [{"start": start, "end": end, "text_sha256": sha(text[start:end].encode("utf-8"))}
                for start, end in spans]
        if (not 1 <= len(rows) <= MAX_PIECES or
                any(not text[a:b].strip() for a, b in spans) or
                "".join(text[a:b] for a, b in spans) != text):
            raise SynthesisError("Invalid lossless segmentation")
        result[key] = rows
    return result


def join_wavs(parts):
    if not 1 <= len(parts) <= MAX_PIECES:
        raise SynthesisError("Invalid WAV piece count")
    frames = sum(audio_info(raw)["frames"] for raw in parts)
    if frames > MAX_JOIN_FRAMES:
        raise SynthesisError("Joined audio exceeds four minutes")
    if len(parts) == 1:
        return parts[0], frames
    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(24000)
        for raw in parts:
            with wave.open(io.BytesIO(raw), "rb") as reader:
                writer.writeframes(reader.readframes(reader.getnframes()))
    return output.getvalue(), frames


def read_audio(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_JOIN_BYTES + 1)
    if len(raw) > MAX_JOIN_BYTES:
        raise SynthesisError("Oversized experiment audio")
    return raw


def reference_row(plan, reference, precision, index):
    mode, indices = narrator_fidelity.checked_inputs(plan, reference)
    if index not in indices or (precision != "bf16" and mode != precision):
        raise SynthesisError("Reference experiment does not contain this precision and index")
    return reference[precision][indices.index(index)]


def render(config, job_id, index, precision, baseline, output):
    from . import narrator_mlx, narrator_mlx_profile, narrator_mlx_quantize
    from .narrator_breeze import model_identity
    from .narrator_reference import (
        MAX_PROFILE_BYTES, MAX_TEXT_BYTES, MAX_WAV_BYTES, bounded_read, verify_reference,
    )
    from .workbench import narrator

    narrator_mlx.require_platform()
    root, job, inputs, plan, eligible, _ = narrator_mlx_profile.inspect_job(config, job_id)
    if index not in eligible:
        raise SynthesisError("Source segment has no measured baseline")
    verify_plan(read_json(inputs / "source.json", MAX_JSON_BYTES),
                read_json(inputs / "review.json", narrator_mlx.MAX_REVIEW_BYTES), plan)
    source = plan["segments"][index]["text"]
    layouts = strategies(source)
    reference = read_json(baseline / "report.json", narrator_fidelity.MAX_INPUT_JSON)
    if any(reference.get(key) != job.get(key) for key in ("job_id", "plan_sha256",
                    "adapter_sha256", "reference_profile_sha256")) or reference.get("model_sha256") != config["model_sha256"]:
        raise SynthesisError("Reference experiment identity mismatch")
    row = reference_row(plan, reference, precision, index)
    original = narrator_fidelity.verified_wav(baseline, row)
    retained = narrator.verified_audio(root, plan, {"job_id": job_id,
                "completed_segments": index + 1, "adapter_sha256": job["adapter_sha256"]}, index)
    if sha(retained) != row["retained_audio_sha256"]:
        raise SynthesisError("Retained audio identity mismatch")
    model = narrator_mlx.checked_model(config["model"])
    if (model_identity(model) != config["model_sha256"] or
            narrator_mlx.identity(config["model_sha256"]) != job["adapter_sha256"]):
        raise SynthesisError("Restore the exact baseline model and runtime")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import mlx.core as mx
    import mlx.nn as nn

    with tempfile.TemporaryDirectory(prefix="fitbaus-mlx-segmentation-") as temp:
        profile, audio, text = (Path(temp) / name for name in ("profile.json", "b1.wav", "b1.txt"))
        for destination, key, limit in ((profile, "profile", MAX_PROFILE_BYTES),
                    (audio, "reference_audio", MAX_WAV_BYTES), (text, "reference_text", MAX_TEXT_BYTES)):
            destination.write_bytes(bounded_read(config[key], limit))
        if sha(canonical(verify_reference(profile, audio, text))) != job["reference_profile_sha256"]:
            raise SynthesisError("Reference voice differs")
        output = narrator_mlx_quantize.private_output(output, root)
        report = {"schema": SCHEMA, "status": "running", "precision": precision, "index": index,
                  "job_id": job_id, "plan_sha256": job["plan_sha256"],
                  "model_sha256": config["model_sha256"], "adapter_sha256": job["adapter_sha256"],
                  "reference_profile_sha256": job["reference_profile_sha256"],
                  "baseline_report_sha256": sha(canonical(reference)), "s0_expected_sha256": sha(original),
                  "source_sha256": sha(source.encode("utf-8")), "layouts": layouts, "results": [],
                  "join_policy": "PCM concatenation, no added silence or mastering",
                  "render_policy": "exact source spans; existing renderer strip and fixed seed per call"}
        def save():
            atomic_bytes(output / "report.json", canonical(report))
        save()
        try:
            renderer = narrator_mlx.MlxBreezeRenderer(model, audio, text.read_text(encoding="utf-8").strip())
            started = time.perf_counter()
            renderer.load()
            mx.eval(renderer.model.parameters())
            mx.synchronize()
            report["model_load_s"] = time.perf_counter() - started
            bits = PRECISIONS[precision]
            if bits:
                started = time.perf_counter()
                report["quantized_layers"] = narrator_mlx_quantize.quantize_transformers(renderer.model, nn, mx, *bits)
                mx.synchronize()
                report["quantize_s"] = time.perf_counter() - started
            save()
            for strategy in STRATEGIES:
                raw_parts, pieces = [], []
                for i, span in enumerate(layouts[strategy]):
                    mx.synchronize()
                    mx.reset_peak_memory()
                    started = time.perf_counter()
                    raw = renderer(source[span["start"]:span["end"]].strip(), index)
                    mx.synchronize()
                    elapsed = time.perf_counter() - started
                    frames = audio_info(raw)["frames"]
                    name = f"{strategy}-{i:02d}.wav"
                    atomic_bytes(output / name, raw)
                    raw_parts.append(raw)
                    pieces.append({"piece": i, "audio_sha256": sha(raw), "frames": frames,
                                   "render_s": elapsed, "peak_mlx_bytes": mx.get_peak_memory()})
                    print(f"{precision} {strategy} {i + 1}/{len(layouts[strategy])}: {elapsed:.1f}s", flush=True)
                joined, frames = join_wavs(raw_parts)
                if strategy == "s0" and joined != original:
                    raise SynthesisError("S0 replay differs from reference experiment; refusing unmatched comparison")
                atomic_bytes(output / f"{strategy}.wav", joined)
                elapsed = sum(p["render_s"] for p in pieces)
                report["results"].append({"strategy": strategy, "pieces": pieces, "audio_sha256": sha(joined),
                    "audio_seconds": frames / 24000, "render_s": elapsed,
                    "audio_realtime_factor": frames / 24000 / elapsed,
                    "peak_mlx_bytes": max(p["peak_mlx_bytes"] for p in pieces)})
                save()
            report["status"] = "listening_review_required"
            save()
        except BaseException as error:
            report["status"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
            report["error_type"] = type(error).__name__
            save()
            raise


def verified_results(plan, report, directory):
    from .narrator_synthesis import PLAN_SCHEMA, seal
    if (plan.get("schema") != PLAN_SCHEMA or
            seal({k: v for k, v in plan.items() if k != "plan_sha256"}, "plan_sha256") != plan
            or report.get("plan_sha256") != plan["plan_sha256"] or report.get("schema") != SCHEMA
            or report.get("status") != "listening_review_required"
            or report.get("precision") not in PRECISIONS):
        raise SynthesisError("Invalid or incomplete experiment and plan")
    index = report["index"]
    if type(index) is not int or not 0 <= index < len(plan["segments"]):
        raise SynthesisError("Invalid segment index")
    segment = plan["segments"][index]
    source = segment["text"]
    if (segment["index"] != index or segment["text_sha256"] != sha(source.encode("utf-8"))
            or report["source_sha256"] != segment["text_sha256"] or report["layouts"] != strategies(source)
            or [row["strategy"] for row in report["results"]] != list(STRATEGIES)):
        raise SynthesisError("Source or strategy identity mismatch")
    verified = []
    for row in report["results"]:
        key = row["strategy"]
        if [p["piece"] for p in row["pieces"]] != list(range(len(report["layouts"][key]))):
            raise SynthesisError("Missing or unordered pieces")
        parts = []
        for p in row["pieces"]:
            raw = read_audio(directory / f"{key}-{p['piece']:02d}.wav")
            if sha(raw) != p["audio_sha256"] or audio_info(raw)["frames"] != p["frames"]:
                raise SynthesisError("Piece audio identity mismatch")
            parts.append(raw)
        joined, frames = join_wavs(parts)
        if (sha(joined) != row["audio_sha256"] or read_audio(directory / f"{key}.wav") != joined
                or row["audio_seconds"] != frames / 24000 or
                (key == "s0" and sha(joined) != report["s0_expected_sha256"])):
            raise SynthesisError("Joined audio identity mismatch")
        verified.append((row, joined))
    return source, verified


def score(plan_path, experiment, output, model_name):
    plan = read_json(plan_path, narrator_fidelity.MAX_INPUT_JSON)
    report = read_json(experiment / "report.json", narrator_fidelity.MAX_INPUT_JSON)
    source, recordings = verified_results(plan, report, experiment)
    if output.resolve().is_relative_to(experiment.resolve()):
        raise SynthesisError("Keep reports outside the experiment directory")
    output.mkdir(parents=False, exist_ok=False)
    result = {"schema": SCORE_SCHEMA, "status": "running", "precision": report["precision"],
              "job_id": report["job_id"], "index": report["index"], "plan_sha256": plan["plan_sha256"],
              "experiment_report_sha256": sha(canonical(report)), "model": model_name,
              "settings": {"device": "cuda", "compute_type": "float16", "language": "en",
                           "beam_size": 5, "temperature": 0.0, "condition_on_previous_text": False,
                           "vad_filter": False, "local_files_only": True}, "expected": source, "results": []}
    def save():
        atomic_bytes(output / "report.json", canonical(result))
    save()
    try:
        os.environ["HF_HUB_OFFLINE"] = "1"
        from faster_whisper import WhisperModel
        result["versions"] = {name: importlib.metadata.version(name)
                              for name in ("faster-whisper", "ctranslate2", "av")}
        model = WhisperModel(model_name, device="cuda", compute_type="float16", local_files_only=True)
        with tempfile.TemporaryDirectory(prefix="fitbaus-segmentation-asr-") as temp:
            for row, raw in recordings:
                transcript, timestamps = narrator_fidelity.transcribe(model, raw, Path(temp))
                metrics = narrator_fidelity.score(source, transcript)
                result["results"].append({"strategy": row["strategy"], "audio_sha256": row["audio_sha256"],
                    "pieces": len(row["pieces"]), "render_s": row["render_s"],
                    "audio_seconds": row["audio_seconds"], "peak_mlx_bytes": row["peak_mlx_bytes"],
                    "transcript": transcript, "asr_segments": timestamps, "score": metrics})
                save()
                print(f"{report['precision']} {row['strategy']}: {len(row['pieces'])} pieces, "
                      f"WER {metrics['word_error_rate']:.1%}, ending {metrics['ending_exact']}, "
                      f"render {row['render_s']:.1f}s", flush=True)
        result["status"] = "review_required"
        save()
    except BaseException as error:
        result["status"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
        result["error_type"] = type(error).__name__
        save()
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Isolated catalogue segmentation qualification")
    sub = parser.add_subparsers(dest="action", required=True)
    synth = sub.add_parser("render")
    synth.add_argument("--job", required=True)
    synth.add_argument("--index", required=True, type=int)
    synth.add_argument("--precision", required=True, choices=tuple(PRECISIONS))
    synth.add_argument("--baseline-experiment", required=True, type=Path)
    asr = sub.add_parser("score")
    asr.add_argument("--plan", required=True, type=Path)
    asr.add_argument("--experiment", required=True, type=Path)
    asr.add_argument("--model", default="large-v3")
    for command in (synth, asr):
        command.add_argument("--output", required=True, type=Path)
        command.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    role = "narrator" if args.action == "render" else "heavy"
    try:
        if not args.worker:
            command = [sys.executable, "-B", "-m", "transcriber.narrator_segmentation", args.action,
                       "--output", str(args.output.absolute()), "--worker"]
            if args.action == "render":
                command += ["--job", args.job, "--index", str(args.index), "--precision", args.precision,
                            "--baseline-experiment", str(args.baseline_experiment.absolute())]
            else:
                command += ["--plan", str(args.plan.absolute()), "--experiment", str(args.experiment.absolute()),
                            "--model", args.model]
            return gpu_ownership.supervise(role, command)
        gpu_ownership.verify_worker(role)
        if args.action == "render":
            from .workbench import narrator
            render(narrator.read_config(), args.job, args.index, args.precision,
                   args.baseline_experiment, args.output)
        else:
            score(args.plan, args.experiment, args.output, args.model)
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, ImportError, AttributeError, TypeError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
