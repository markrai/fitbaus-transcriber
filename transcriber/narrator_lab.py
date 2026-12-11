import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from . import gpu_ownership, narrator_fidelity, narrator_lab_text as text_policy
from .narrator_qualification import MAX_JSON_BYTES, canonical, read_json, sha
from .narrator_segmentation import PRECISIONS, join_wavs, read_audio
from .narrator_synthesis import MAX_SEGMENT_CHARS, PLAN_SCHEMA, SynthesisError, atomic_bytes, audio_info, seal

SPEC_SCHEMA = "fitbaus.narrator-lab-spec/v1"
SCHEMA = "fitbaus.narrator-lab/v1"
SCORE_SCHEMA = "fitbaus.narrator-lab-fidelity/v1"
VERIFY_SCHEMA = "fitbaus.narrator-lab-verification/v1"
ENGINES = ("mlx-whisper", "faster-whisper-cpu")
GENERATION_KEYS = {"temperature": float, "top_k": int, "top_p": float,
                   "repetition_penalty": float, "max_tokens": int}
MAX_VARIANTS = 24
MAX_ATTEMPTS = 4


def checked_variant(row):
    if not isinstance(row, dict) or set(row) - {"name", "segmentation", "presentation", "seed",
                                                "generation", "guard"}:
        raise SynthesisError("Unexpected variant fields")
    name = row.get("name")
    if not isinstance(name, str) or not name or not all(c.isalnum() or c in "-_." for c in name):
        raise SynthesisError("Invalid variant name")
    if row.get("presentation", "raw") not in text_policy.PRESENTATIONS:
        raise SynthesisError("Unknown presentation")
    seed = row.get("seed", 7)
    if type(seed) is not int or not 0 <= seed < 2 ** 31:
        raise SynthesisError("Invalid seed")
    generation = row.get("generation", {})
    if not isinstance(generation, dict) or set(generation) - set(GENERATION_KEYS) or any(
            type(value) is not GENERATION_KEYS[key] and not (GENERATION_KEYS[key] is float and type(value) is int)
            for key, value in generation.items()):
        raise SynthesisError("Invalid generation overrides")
    if generation.get("max_tokens", 1) <= 0 or not 0 <= generation.get("temperature", 0.9) <= 2:
        raise SynthesisError("Invalid generation bounds")
    guard = row.get("guard")
    if guard is not None:
        retries = guard.get("retry_seeds") if isinstance(guard, dict) else None
        if (not {"max_duration_ratio", "retry_seeds"} <= set(guard) <= {"max_duration_ratio", "min_duration_ratio",
                                                                       "retry_seeds"}
                or not isinstance(retries, list) or not 1 <= len(retries) < MAX_ATTEMPTS
                or any(type(s) is not int or s == seed for s in retries)
                or not 1.5 <= float(guard["max_duration_ratio"]) <= 10
                or not 0 <= float(guard.get("min_duration_ratio", 0)) < 1.5):
            raise SynthesisError("Invalid generation guard")
    return {"name": name, "segmentation": row.get("segmentation", {"kind": "whole"}),
            "presentation": row.get("presentation", "raw"), "seed": seed,
            "generation": generation, "guard": guard}


def checked_spec(spec, plan):
    if not isinstance(spec, dict) or spec.get("schema") != SPEC_SCHEMA:
        raise SynthesisError("Expected a narrator lab specification")
    if spec.get("precision") not in PRECISIONS:
        raise SynthesisError("Unknown precision")
    indices = spec.get("indices")
    if (not isinstance(indices, list) or not indices or len(set(indices)) != len(indices)
            or any(type(i) is not int or not 0 <= i < plan["segment_count"] for i in indices)):
        raise SynthesisError("Invalid segment indices")
    variants = [checked_variant(row) for row in spec.get("variants", [])]
    if not 1 <= len(variants) <= MAX_VARIANTS or len({v["name"] for v in variants}) != len(variants):
        raise SynthesisError("Expected uniquely named variants")
    layouts = {}
    for variant in variants:
        for index in indices:
            source = plan["segments"][index]["text"]
            if not 0 < len(source) <= MAX_SEGMENT_CHARS:
                raise SynthesisError("Expected bounded source segments")
            spans = text_policy.segment(source, variant["segmentation"])
            for span in spans:
                text_policy.present(source[span["start"]:span["end"]], variant["presentation"])
            layouts[f"{variant['name']}/{index}"] = spans
    controls = spec.get("replay_controls", {})
    if not isinstance(controls, dict) or any(key not in layouts or not isinstance(value, str) or len(value) != 64
                                             for key, value in controls.items()):
        raise SynthesisError("Invalid replay controls")
    return {"precision": spec["precision"], "indices": indices, "variants": variants,
            "replay_controls": controls}, layouts


def lab_renderer(base):
    from . import narrator_mlx

    class LabRenderer(base):
        def attempt(self, text, seed, generation):
            if not isinstance(text, str) or not text.strip() or len(text) > MAX_SEGMENT_CHARS:
                raise SynthesisError("Invalid lab piece")
            options = {k: v for k, v in narrator_mlx.SETTINGS.items()
                       if k not in ("mode", "precision", "sample_rate")}
            options.update(generation)
            options["seed"] = seed
            started = time.perf_counter()
            iterator = self.model.generate(text=text, ref_audio=str(self.reference_audio),
                                           ref_text=self.reference_text, **options)
            try:
                result = next(iterator, None)
                if (result is None or result.sample_rate != 24000 or not result.is_final_chunk
                        or result.is_streaming_chunk or next(iterator, None) is not None):
                    raise SynthesisError("Unexpected Breeze MLX generation result")
                limited = result.token_count >= options["max_tokens"]
                raw = narrator_mlx.encode_audio(result.audio)
                return raw, result.token_count, time.perf_counter() - started, limited
            finally:
                iterator.close()
    return LabRenderer


def render_piece(renderer, mx, spoken, source_text, variant, stem, output):
    seeds = [variant["seed"]] + (variant["guard"]["retry_seeds"] if variant["guard"] else [])
    limit = float(variant["guard"]["max_duration_ratio"]) if variant["guard"] else None
    floor = float(variant["guard"].get("min_duration_ratio", 0)) if variant["guard"] else 0.0

    def acceptable(a):
        return limit is None or (floor <= a["duration_ratio"] <= limit and not a["token_limited"])
    attempts = []
    for n, seed in enumerate(seeds):
        mx.synchronize()
        mx.reset_peak_memory()
        raw, tokens, elapsed, limited = renderer.attempt(spoken, seed, variant["generation"])
        mx.synchronize()
        frames = audio_info(raw)["frames"]
        ratio = text_policy.duration_ratio(source_text, frames / 24000)
        name = f"{stem}.wav" if n == 0 else f"{stem}-retry{n}.wav"
        atomic_bytes(output / name, raw)
        attempts.append({"seed": seed, "file": name, "audio_sha256": sha(raw), "frames": frames,
                         "tokens": tokens, "token_limited": limited, "render_s": elapsed,
                         "duration_ratio": ratio, "peak_mlx_bytes": mx.get_peak_memory()})
        if acceptable(attempts[-1]):
            break
    accepted = next((i for i, a in enumerate(attempts) if acceptable(a)), None)
    chosen = accepted if accepted is not None else min(
        range(len(attempts)), key=lambda i: max(attempts[i]["duration_ratio"] - (limit or 0),
                                                floor - attempts[i]["duration_ratio"]))
    return attempts, chosen, accepted is not None


def external_plan(directory):
    from .narrator_synthesis import verify_plan
    plan = read_json(directory / "plan.json", MAX_JSON_BYTES)
    verify_plan(read_json(directory / "source.json", MAX_JSON_BYTES),
                read_json(directory / "review.json", MAX_JSON_BYTES), plan)
    return plan


def render(config, job_id, spec_path, output, plan_dir=None):
    from . import narrator_mlx, narrator_mlx_profile, narrator_mlx_quantize
    from .narrator_breeze import model_identity
    from .narrator_reference import MAX_PROFILE_BYTES, MAX_TEXT_BYTES, MAX_WAV_BYTES, bounded_read, verify_reference
    from .narrator_synthesis import verify_plan

    narrator_mlx.require_platform()
    root, job, inputs, plan, _, _ = narrator_mlx_profile.inspect_job(config, job_id)
    verify_plan(read_json(inputs / "source.json", MAX_JSON_BYTES),
                read_json(inputs / "review.json", narrator_mlx.MAX_REVIEW_BYTES), plan)
    if plan_dir is not None:
        plan = external_plan(plan_dir)
    raw_spec = read_json(spec_path, MAX_JSON_BYTES)
    spec, layouts = checked_spec(raw_spec, plan)
    model = narrator_mlx.checked_model(config["model"])
    if (model_identity(model) != config["model_sha256"] or
            narrator_mlx.identity(config["model_sha256"]) != job["adapter_sha256"]):
        raise SynthesisError("Restore the exact baseline model and runtime")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import mlx.core as mx
    import mlx.nn as nn

    commit = subprocess.run(["git", "-C", str(narrator_mlx.ROOT), "rev-parse", "HEAD"],
                            capture_output=True, text=True, check=False).stdout.strip()
    with tempfile.TemporaryDirectory(prefix="fitbaus-narrator-lab-") as temp:
        profile, audio, ref_text = (Path(temp) / name for name in ("profile.json", "b1.wav", "b1.txt"))
        for destination, key, limit in ((profile, "profile", MAX_PROFILE_BYTES),
                    (audio, "reference_audio", MAX_WAV_BYTES), (ref_text, "reference_text", MAX_TEXT_BYTES)):
            destination.write_bytes(bounded_read(config[key], limit))
        if sha(canonical(verify_reference(profile, audio, ref_text))) != job["reference_profile_sha256"]:
            raise SynthesisError("Reference voice differs")
        output = narrator_mlx_quantize.private_output(output, root)
        report = {"schema": SCHEMA, "status": "running", "job_id": job_id,
                  "plan_sha256": plan["plan_sha256"], "identity_plan_sha256": job["plan_sha256"], "model_sha256": config["model_sha256"],
                  "adapter_sha256": job["adapter_sha256"],
                  "reference_profile_sha256": job["reference_profile_sha256"],
                  "repository_commit": commit, "spec": raw_spec, "spec_sha256": sha(canonical(raw_spec)),
                  "precision": spec["precision"], "indices": spec["indices"],
                  "production_settings": narrator_mlx.SETTINGS,
                  "join_policy": "PCM concatenation, no added silence or mastering",
                  "layouts": layouts, "results": []}
        def save():
            atomic_bytes(output / "report.json", canonical(report))
        save()
        try:
            renderer = lab_renderer(narrator_mlx.MlxBreezeRenderer)(
                model, audio, ref_text.read_text(encoding="utf-8").strip())
            started = time.perf_counter()
            renderer.load()
            mx.eval(renderer.model.parameters())
            mx.synchronize()
            report["model_load_s"] = time.perf_counter() - started
            bits = PRECISIONS[spec["precision"]]
            if bits:
                started = time.perf_counter()
                report["quantized_layers"] = narrator_mlx_quantize.quantize_transformers(
                    renderer.model, nn, mx, *bits)
                mx.synchronize()
                report["quantize_s"] = time.perf_counter() - started
            save()
            for variant in spec["variants"]:
                (output / variant["name"]).mkdir(mode=0o700)
                for index in spec["indices"]:
                    source = plan["segments"][index]["text"]
                    pieces, parts = [], []
                    for i, span in enumerate(layouts[f"{variant['name']}/{index}"]):
                        source_text = source[span["start"]:span["end"]]
                        spoken, edits = text_policy.present(source_text, variant["presentation"])
                        stem = f"{variant['name']}/{index:02d}-{i:02d}"
                        attempts, chosen, passed = render_piece(renderer, mx, spoken, source_text,
                                                                variant, stem, output)
                        parts.append(read_audio(output / attempts[chosen]["file"]))
                        pieces.append({"piece": i, "spoken_sha256": sha(spoken.encode("utf-8")),
                                       "presentation_edits": edits, "attempts": attempts,
                                       "chosen": chosen, "guard_passed": passed})
                        print(f"{variant['name']} {index} {i + 1}/{len(layouts[variant['name'] + '/' + str(index)])}: "
                              f"{sum(a['render_s'] for a in attempts):.1f}s ratio "
                              f"{attempts[chosen]['duration_ratio']:.2f} attempts {len(attempts)}", flush=True)
                    joined, frames = join_wavs(parts)
                    name = f"{variant['name']}/{index:02d}.wav"
                    atomic_bytes(output / name, joined)
                    control = spec["replay_controls"].get(f"{variant['name']}/{index}")
                    if control is not None and control != sha(joined):
                        raise SynthesisError("Replay control differs from retained evidence")
                    render_s = sum(a["render_s"] for p in pieces for a in p["attempts"])
                    report["results"].append({
                        "variant": variant["name"], "index": index, "file": name, "pieces": pieces,
                        "audio_sha256": sha(joined), "replay_control": control, "audio_seconds": frames / 24000, "render_s": render_s,
                        "source_words": len(narrator_fidelity.normalized_words(source)),
                        "source_words_per_s": len(narrator_fidelity.normalized_words(source)) / render_s,
                        "audio_realtime_factor": frames / 24000 / render_s,
                        "retries": sum(len(p["attempts"]) - 1 for p in pieces),
                        "guard_failures": sum(not p["guard_passed"] for p in pieces),
                        "peak_mlx_bytes": max(a["peak_mlx_bytes"] for p in pieces for a in p["attempts"])})
                    save()
            report["status"] = "listening_review_required"
            save()
        except BaseException as error:
            report["status"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
            report["error_type"] = type(error).__name__
            report["error"] = str(error)[:500]
            save()
            raise


def verified_results(plan, report, directory):
    if (plan.get("schema") != PLAN_SCHEMA or
            seal({k: v for k, v in plan.items() if k != "plan_sha256"}, "plan_sha256") != plan
            or report.get("schema") != SCHEMA or report.get("plan_sha256") != plan["plan_sha256"]
            or report.get("status") != "listening_review_required"):
        raise SynthesisError("Invalid or incomplete lab experiment")
    spec, layouts = checked_spec(report["spec"], plan)
    if layouts != report["layouts"] or sha(canonical(report["spec"])) != report["spec_sha256"]:
        raise SynthesisError("Lab layout identity mismatch")
    expected = [(v["name"], i) for v in spec["variants"] for i in spec["indices"]]
    if [(r["variant"], r["index"]) for r in report["results"]] != expected:
        raise SynthesisError("Missing or unordered lab results")
    verified = []
    for row in report["results"]:
        parts = []
        for p in row["pieces"]:
            for attempt in p["attempts"]:
                raw = read_audio(directory / attempt["file"])
                if sha(raw) != attempt["audio_sha256"] or audio_info(raw)["frames"] != attempt["frames"]:
                    raise SynthesisError("Piece audio identity mismatch")
            parts.append(read_audio(directory / p["attempts"][p["chosen"]]["file"]))
        joined, frames = join_wavs(parts)
        if sha(joined) != row["audio_sha256"] or read_audio(directory / row["file"]) != joined:
            raise SynthesisError("Joined audio identity mismatch")
        verified.append((row, joined, parts))
    return verified


def score(plan_path, experiment, output, model_name, pieces):
    plan = read_json(plan_path, narrator_fidelity.MAX_INPUT_JSON)
    report = read_json(experiment / "report.json", narrator_fidelity.MAX_INPUT_JSON)
    recordings = verified_results(plan, report, experiment)
    if output.resolve().is_relative_to(experiment.resolve()):
        raise SynthesisError("Keep reports outside the experiment directory")
    output.mkdir(parents=False, exist_ok=False)
    result = {"schema": SCORE_SCHEMA, "status": "running", "precision": report["precision"],
              "job_id": report["job_id"], "plan_sha256": plan["plan_sha256"],
              "experiment_report_sha256": sha(canonical(report)), "model": model_name,
              "settings": {"device": "cuda", "compute_type": "float16", "language": "en",
                           "beam_size": 5, "temperature": 0.0, "condition_on_previous_text": False,
                           "vad_filter": False, "local_files_only": True},
              "primary": "whole recording against original source, narrator_fidelity normalization",
              "supplementary": [text_policy.EQUIVALENCE] + (["per-piece ASR"] if pieces else []),
              "results": []}
    def save():
        atomic_bytes(output / "report.json", canonical(result))
    save()
    try:
        os.environ["HF_HUB_OFFLINE"] = "1"
        from faster_whisper import WhisperModel
        result["versions"] = {name: importlib.metadata.version(name)
                              for name in ("faster-whisper", "ctranslate2", "av")}
        model = WhisperModel(model_name, device="cuda", compute_type="float16", local_files_only=True)
        with tempfile.TemporaryDirectory(prefix="fitbaus-lab-asr-") as temp:
            for row, raw, parts in recordings:
                source = plan["segments"][row["index"]]["text"]
                transcript, timestamps = narrator_fidelity.transcribe(model, raw, Path(temp))
                entry = {"variant": row["variant"], "index": row["index"], "audio_sha256": row["audio_sha256"],
                         "render_s": row["render_s"], "audio_seconds": row["audio_seconds"],
                         "source_words_per_s": row["source_words_per_s"], "retries": row["retries"],
                         "guard_failures": row["guard_failures"], "peak_mlx_bytes": row["peak_mlx_bytes"],
                         "max_duration_ratio": max(p["attempts"][p["chosen"]]["duration_ratio"]
                                                   for p in row["pieces"]),
                         "transcript": transcript, "asr_segments": timestamps,
                         "score": narrator_fidelity.score(source, transcript),
                         "equivalence": text_policy.equivalence_score(source, transcript)}
                if pieces:
                    spans = report["layouts"][f"{row['variant']}/{row['index']}"]
                    entry["pieces"] = []
                    for span, part in zip(spans, parts):
                        piece_text, _ = narrator_fidelity.transcribe(model, part, Path(temp))
                        piece_source = source[span["start"]:span["end"]]
                        entry["pieces"].append({"transcript": piece_text,
                            "equivalence": text_policy.equivalence_score(piece_source, piece_text)})
                result["results"].append(entry)
                save()
                print(f"{row['variant']} {row['index']}: WER {entry['score']['word_error_rate']:.1%} "
                      f"equiv {entry['equivalence']['word_error_rate']:.1%} ending "
                      f"{entry['score']['ending_exact']} render {row['render_s']:.1f}s", flush=True)
        result["status"] = "review_required"
        save()
    except BaseException as error:
        result["status"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
        result["error_type"] = type(error).__name__
        save()
        raise


def recognizer(engine, model_name):
    from faster_whisper.audio import decode_audio
    if engine == "mlx-whisper":
        import mlx_whisper

        def run(path):
            return mlx_whisper.transcribe(decode_audio(str(path), sampling_rate=16000), path_or_hf_repo=model_name,
                                          language="en", temperature=0.0,
                                          condition_on_previous_text=False)["text"].strip()
        return run
    from faster_whisper import WhisperModel
    model = WhisperModel(model_name, device="cpu", compute_type="int8")

    def run(path):
        segments, _ = model.transcribe(decode_audio(str(path), sampling_rate=16000), language="en", beam_size=1,
                                       temperature=0.0, condition_on_previous_text=False, vad_filter=False)
        return " ".join(segment.text.strip() for segment in segments).strip()
    return run


def peak_rss_bytes():
    try:
        import resource
    except ImportError:
        return None
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value if sys.platform == "darwin" else value * 1024


def verify(plan_path, experiment, output, engine, model_name):
    plan = read_json(plan_path, narrator_fidelity.MAX_INPUT_JSON)
    report = read_json(experiment / "report.json", narrator_fidelity.MAX_INPUT_JSON)
    verified_results(plan, report, experiment)
    if output.resolve().is_relative_to(experiment.resolve()):
        raise SynthesisError("Keep verification outside the experiment directory")
    output.mkdir(parents=False, exist_ok=False)
    result = {"schema": VERIFY_SCHEMA, "status": "running", "engine": engine, "model": model_name,
              "experiment_report_sha256": sha(canonical(report)), "plan_sha256": plan["plan_sha256"],
              "verdict": text_policy.NAME_EQUIVALENCE, "pieces": []}
    def save():
        atomic_bytes(output / "report.json", canonical(result))
    save()
    try:
        started = time.perf_counter()
        run = recognizer(engine, model_name)
        result["load_s"] = time.perf_counter() - started
        for row in report["results"]:
            source = plan["segments"][row["index"]]["text"]
            for span, piece in zip(report["layouts"][f"{row['variant']}/{row['index']}"], row["pieces"]):
                expected = source[span["start"]:span["end"]]
                for attempt in piece["attempts"]:
                    started = time.perf_counter()
                    transcript = run(experiment / attempt["file"])
                    elapsed = time.perf_counter() - started
                    verdict = text_policy.piece_verdict(text_policy.equivalence_score(expected, transcript))
                    result["pieces"].append({"variant": row["variant"], "index": row["index"],
                                             "piece": piece["piece"], "file": attempt["file"],
                                             "audio_s": attempt["frames"] / 24000, "verify_s": elapsed,
                                             "transcript": transcript, **verdict})
            save()
        result["peak_rss_bytes"] = peak_rss_bytes()
        result["status"] = "complete"
        save()
    except BaseException as error:
        result["status"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
        result["error_type"] = type(error).__name__
        save()
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Isolated narrator presentation, segmentation and seed experiments")
    sub = parser.add_subparsers(dest="action", required=True)
    synth = sub.add_parser("render")
    synth.add_argument("--job", required=True)
    synth.add_argument("--spec", required=True, type=Path)
    synth.add_argument("--plan-dir", type=Path)
    asr = sub.add_parser("score")
    asr.add_argument("--plan", required=True, type=Path)
    asr.add_argument("--experiment", required=True, type=Path)
    asr.add_argument("--model", default="large-v3")
    asr.add_argument("--pieces", action="store_true")
    check = sub.add_parser("verify")
    check.add_argument("--plan", required=True, type=Path)
    check.add_argument("--experiment", required=True, type=Path)
    check.add_argument("--engine", required=True, choices=ENGINES)
    check.add_argument("--model", required=True)
    for command in (synth, asr, check):
        command.add_argument("--output", required=True, type=Path)
        command.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    role = "heavy" if args.action == "score" else "narrator"
    try:
        if not args.worker:
            command = [sys.executable, "-B", "-m", "transcriber.narrator_lab", args.action,
                       "--output", str(args.output.absolute()), "--worker"]
            if args.action == "render":
                command += ["--job", args.job, "--spec", str(args.spec.absolute())]
                if args.plan_dir:
                    command += ["--plan-dir", str(args.plan_dir.absolute())]
            elif args.action == "verify":
                command += ["--plan", str(args.plan.absolute()), "--experiment", str(args.experiment.absolute()),
                            "--engine", args.engine, "--model", args.model]
            else:
                command += ["--plan", str(args.plan.absolute()), "--experiment", str(args.experiment.absolute()),
                            "--model", args.model] + (["--pieces"] if args.pieces else [])
            return gpu_ownership.supervise(role, command)
        gpu_ownership.verify_worker(role)
        if args.action == "render":
            from .workbench import narrator
            render(narrator.read_config(), args.job, args.spec, args.output, args.plan_dir)
        elif args.action == "verify":
            verify(args.plan, args.experiment, args.output, args.engine, args.model)
        else:
            score(args.plan, args.experiment, args.output, args.model, args.pieces)
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, ImportError, AttributeError, TypeError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
