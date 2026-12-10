import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

from . import gpu_ownership, narrator_mlx
from .narrator_breeze import model_identity
from .narrator_qualification import canonical, is_digest, read_json, sha, MAX_JSON_BYTES
from .narrator_reference import bounded_read, verify_reference, MAX_PROFILE_BYTES, MAX_WAV_BYTES, MAX_TEXT_BYTES
from .narrator_synthesis import JOB_SCHEMA, SynthesisError, audio_info, seal, verify_plan
from .workbench import narrator


def sample_indices(plan, eligible):
    ranked = sorted(set(eligible), key=lambda index: (len(plan["segments"][index]["text"]), index))
    if not ranked:
        raise SynthesisError("No measured completed segments are available.")
    return sorted({ranked[len(ranked) * numerator // 4] for numerator in (1, 2, 3)})


def inspect_job(config, job_id):
    if not is_digest(job_id):
        raise SynthesisError("Expected an exact job identity.")
    root = Path(config["work_dir"])
    directory = root / "narrator-research" / job_id
    job = read_json(directory / "job.json", 16384)
    if (job.get("schema") != JOB_SCHEMA or job.get("job_id") != job_id
            or seal({k: v for k, v in job.items() if k != "job_id"}, "job_id") != job
            or not is_digest(job.get("plan_sha256"))):
        raise SynthesisError("Invalid narration job identity.")
    inputs = root / "inputs" / job["plan_sha256"]
    plan = read_json(inputs / "plan.json", MAX_JSON_BYTES)
    if (plan.get("plan_sha256") != job["plan_sha256"]
            or seal({k: v for k, v in plan.items() if k != "plan_sha256"}, "plan_sha256") != plan
            or plan["segment_count"] != job["segment_count"]
            or len(plan["segments"]) != job["segment_count"]):
        raise SynthesisError("Invalid retained narration plan.")
    eligible = set()
    batches = []
    for path in sorted(inputs.glob("mlx-performance-" + job_id + "-*.json")):
        row = read_json(path, 16384)
        first, end, count = (row.get(key) for key in ("first_segment", "completed_segments", "generated_segments"))
        if (row.get("schema") != "fitbaus.mlx-performance/v1" or row.get("job_id") != job_id
                or any(type(v) is not int for v in (first, end, count))
                or not 0 <= first < end <= plan["segment_count"] or end - first != count
                or eligible.intersection(range(first, end))):
            raise SynthesisError("Invalid or overlapping baseline timing reports.")
        eligible.update(range(first, end))
        batches.append(row)
    indices = sample_indices(plan, eligible)
    summary = {"job_id": job_id, "plan_sha256": job["plan_sha256"],
               "planned_segments": plan["segment_count"], "measured_segments": len(eligible),
               "batches": len(batches), "subprocess_s": sum(r["subprocess_s"] for r in batches),
               "generation_s": sum(r["generation_s"] for r in batches),
               "sample_indices": indices}
    return root, job, inputs, plan, eligible, summary


def profile_renderer(renderer, text, index, evaluate):
    model = renderer.model
    timings = {}
    calls = {}
    original_methods = {}
    for name in ("_encode_reference", "_prompt_embeddings", "_decode_codes"):
        method = getattr(type(model), name, None)
        if not callable(method):
            raise SynthesisError("Installed Breeze lacks the expected profiling hooks: " + name)
        original_methods[name] = method

    def wrapper(name, method):
        def timed(instance, *args, **kwargs):
            if instance is not model:
                return method(instance, *args, **kwargs)
            started = time.perf_counter()
            result = method(instance, *args, **kwargs)
            evaluate(result)
            timings[name] = timings.get(name, 0.0) + time.perf_counter() - started
            calls[name] = calls.get(name, 0) + 1
            return result
        return timed

    previous_generation = renderer.generation_s
    with ExitStack() as stack:
        for name, method in original_methods.items():
            stack.enter_context(patch.object(type(model), name, wrapper(name, method)))
        started = time.perf_counter()
        raw = renderer(text, index)
        elapsed = time.perf_counter() - started
    if any(calls.get(name, 0) != 1 for name in original_methods):
        raise SynthesisError("Unexpected Breeze profiling hook counts.")
    reference = timings["_encode_reference"]
    prompt = timings["_prompt_embeddings"]
    decode = timings["_decode_codes"]
    generation = renderer.generation_s - previous_generation
    return raw, {"render_s": elapsed, "generation_s": generation,
                 "reference_encode_s": reference, "prompt_other_s": max(0.0, prompt - reference),
                 "audio_decode_s": decode,
                 "prefill_autoregressive_and_other_s": max(0.0, generation - prompt - decode),
                 "hook_calls": calls}


def run_profile(config, job_id, requested):
    narrator_mlx.require_platform()
    root, job, inputs, plan, eligible, summary = inspect_job(config, job_id)
    indices = requested or summary["sample_indices"]
    if not 1 <= len(indices) <= 3 or len(set(indices)) != len(indices) or not set(indices) <= eligible:
        raise SynthesisError("Choose one to three distinct measured segment indices.")
    source = read_json(inputs / "source.json", MAX_JSON_BYTES)
    review = read_json(inputs / "review.json", narrator_mlx.MAX_REVIEW_BYTES)
    verify_plan(source, review, plan)
    model = narrator_mlx.checked_model(config["model"])
    if model_identity(model) != config["model_sha256"] or narrator_mlx.identity(config["model_sha256"]) != job["adapter_sha256"]:
        raise SynthesisError("Baseline adapter/model/runtime differs; restore the exact baseline environment.")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import mlx.core as mx
    with tempfile.TemporaryDirectory(prefix="fitbaus-mlx-profile-") as temporary:
        directory = Path(temporary)
        profile, audio, text = (directory / name for name in ("profile.json", "b1.wav", "b1.txt"))
        for path, key, limit in ((profile, "profile", MAX_PROFILE_BYTES),
                                 (audio, "reference_audio", MAX_WAV_BYTES),
                                 (text, "reference_text", MAX_TEXT_BYTES)):
            path.write_bytes(bounded_read(config[key], limit))
        bound = verify_reference(profile, audio, text)
        if sha(canonical(bound)) != job["reference_profile_sha256"]:
            raise SynthesisError("Baseline B1 reference differs.")
        renderer = narrator_mlx.MlxBreezeRenderer(model, audio, text.read_text(encoding="utf-8").strip())
        renderer.load()
        rows = []
        for index in indices:
            retained = narrator.verified_audio(root, plan, {"job_id": job_id,
                "completed_segments": index + 1, "adapter_sha256": job["adapter_sha256"]}, index)
            raw, timing = profile_renderer(renderer, plan["segments"][index]["text"].strip(), index, mx.eval)
            row = {"index": index, "characters": len(plan["segments"][index]["text"].strip()),
                   "baseline_audio_sha256": sha(retained), "profile_audio_sha256": sha(raw),
                   "identical_wav": raw == retained, "audio_seconds": audio_info(raw)["frames"] / 24000,
                   **timing}
            rows.append(row)
            print(json.dumps(row, sort_keys=True), flush=True)
        print(json.dumps({"schema": "fitbaus.mlx-stage-profile/v1", "job_id": job_id,
                          "indices": indices, "all_wav_identical": all(r["identical_wav"] for r in rows),
                          "samples": rows, "forced_eval": True}, sort_keys=True), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read the N1 baseline or replay up to three measured segments privately.")
    parser.add_argument("action", choices=("inspect", "profile"))
    parser.add_argument("--job", required=True)
    parser.add_argument("--indices", nargs="+", type=int)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.action == "inspect":
            if args.worker or args.indices:
                parser.error("inspect does not accept worker or indices")
            print(json.dumps(inspect_job(narrator.read_config(), args.job)[-1], indent=2, sort_keys=True))
            return 0
        if not args.worker:
            command = [sys.executable, "-B", "-m", __name__ if __name__ != "__main__" else "transcriber.narrator_mlx_profile",
                       "profile", "--job", args.job, "--worker"]
            if args.indices:
                command += ["--indices", *map(str, args.indices)]
            return gpu_ownership.supervise("narrator", command)
        gpu_ownership.verify_worker("narrator")
        run_profile(narrator.read_config(), args.job, args.indices)
        return 0
    except (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
