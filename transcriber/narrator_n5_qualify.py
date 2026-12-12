import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from . import gpu_ownership, narrator_mlx, narrator_mlx_profile, narrator_mlx_quantize, narrator_mlx_runtime
from .narrator_breeze import model_identity
from .narrator_policy import precision, registered
from .narrator_qualification import MAX_JSON_BYTES, canonical, read_json, sha
from .narrator_reference import MAX_PROFILE_BYTES, MAX_TEXT_BYTES, MAX_WAV_BYTES, bounded_read, verify_reference
from .narrator_synthesis import SynthesisError, atomic_bytes, audio_info, verify_plan


SCHEMA = "fitbaus.narrator-n5-decode-qualification/v1"
PRODUCTION_ROUTE = {"attempt": 0, "route": "primary", "seed": narrator_mlx.SETTINGS["seed"],
                    "content_class": "prose",
                    "generation": {key: narrator_mlx.SETTINGS[key] for key in
                                   ("temperature", "top_k", "top_p", "repetition_penalty", "max_tokens",
                                    "cfg_scale")}}


def run(config, job_id, indices, output, controls):
    narrator_mlx.require_platform()
    root, job, inputs, plan, eligible, _ = narrator_mlx_profile.inspect_job(config, job_id)
    if not indices or len(set(indices)) != len(indices) or not set(indices) <= eligible:
        raise SynthesisError("Choose distinct measured segments with retained audio.")
    verify_plan(read_json(inputs / "source.json", MAX_JSON_BYTES),
                read_json(inputs / "review.json", narrator_mlx.MAX_REVIEW_BYTES), plan)
    model = narrator_mlx.checked_model(config["model"])
    if (model_identity(model) != config["model_sha256"]
            or narrator_mlx.identity(config["model_sha256"]) != job["adapter_sha256"]):
        raise SynthesisError("Restore the exact baseline model and runtime")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    from .workbench import narrator
    policy = registered("mlx-b8d4-pause-v1-r1")
    output = narrator_mlx_quantize.private_output(output, root)
    report = {"schema": SCHEMA, "status": "running", "job_id": job_id, "indices": indices,
              "model_sha256": config["model_sha256"], "adapter_sha256": job["adapter_sha256"],
              "policy_decode": policy["decode"], "policy_runtime": policy["runtime"],
              "runtime_sources": narrator_mlx_runtime.source_digests(), "passes": []}

    def save():
        atomic_bytes(output / "report.json", canonical(report))
    save()
    with tempfile.TemporaryDirectory(prefix="fitbaus-n5-decode-") as temporary:
        directory = Path(temporary)
        profile, audio, text = (directory / n for n in ("profile.json", "b1.wav", "b1.txt"))
        for path, key, limit in ((profile, "profile", MAX_PROFILE_BYTES), (audio, "reference_audio", MAX_WAV_BYTES),
                                 (text, "reference_text", MAX_TEXT_BYTES)):
            path.write_bytes(bounded_read(config[key], limit))
        if sha(canonical(verify_reference(profile, audio, text))) != job["reference_profile_sha256"]:
            raise SynthesisError("Reference voice differs")
        reference_text = text.read_text(encoding="utf-8").strip()
        retained = {index: narrator.verified_audio(root, plan, {"job_id": job_id, "completed_segments": index + 1,
                                                                 "adapter_sha256": job["adapter_sha256"]}, index)
                    for index in indices}
        passes = [("bf16-bounded", "bf16", True)]
        if controls:
            passes += [("b8d4-unbounded", "b8d4", False)]
        passes += [("b8d4-bounded", "b8d4", True)]
        try:
            for name, precision_name, bounded in passes:
                renderer = narrator_mlx_runtime.PolicyRenderer(model, audio, reference_text, policy)
                original = narrator_mlx_runtime.bound_decode
                if not bounded:
                    narrator_mlx_runtime.bound_decode = lambda m, d, mx: narrator_mlx_runtime.decoder_of(m)
                try:
                    route = {**PRODUCTION_ROUTE, "precision": precision(precision_name)}
                    started = time.perf_counter()
                    renderer.load(route["precision"])
                    load_s = time.perf_counter() - started
                    rows = []
                    for index in indices:
                        raw, render = renderer.attempt(plan["segments"][index]["text"].strip(), route)
                        atomic_bytes(output / f"{index:06d}-{name}.wav", raw)
                        rows.append({"index": index, "audio_sha256": sha(raw),
                                     "retained_audio_sha256": sha(retained[index]),
                                     "identical_to_retained": raw == retained[index],
                                     "frames": audio_info(raw)["frames"],
                                     "memory_pressure_free_percent":
                                         narrator_mlx_runtime.memory_pressure_free_percent(), **render})
                        print(json.dumps({"pass": name, **rows[-1]}, sort_keys=True), flush=True)
                    report["passes"].append({"name": name, "precision": precision_name, "bounded_decode": bounded,
                                             "load_s": load_s, "rows": rows})
                    save()
                finally:
                    narrator_mlx_runtime.bound_decode = original
                    renderer.base = None
            by_name = {row["name"]: row for row in report["passes"]}
            summary = {"bf16_bounded_identical_to_production":
                           all(r["identical_to_retained"] for r in by_name["bf16-bounded"]["rows"]),
                       "b8d4_bounded_peak_mlx_bytes": max(r["peak_mlx_bytes"] for r in by_name["b8d4-bounded"]["rows"]),
                       "b8d4_bounded_swapout_bytes": sum(r["swapout_delta_bytes"] or 0
                                                         for r in by_name["b8d4-bounded"]["rows"])}
            if "b8d4-unbounded" in by_name:
                summary["b8d4_bounded_identical_to_unbounded"] = all(
                    a["audio_sha256"] == b["audio_sha256"]
                    for a, b in zip(by_name["b8d4-unbounded"]["rows"], by_name["b8d4-bounded"]["rows"]))
                summary["b8d4_unbounded_peak_mlx_bytes"] = max(
                    r["peak_mlx_bytes"] for r in by_name["b8d4-unbounded"]["rows"])
            report["summary"] = summary
            report["status"] = "complete"
            save()
        except BaseException as error:
            report["status"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
            report["error"] = f"{type(error).__name__}: {str(error)[:300]}"
            save()
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Qualify bounded codec decoding against retained production audio")
    parser.add_argument("--job", required=True)
    parser.add_argument("--indices", nargs="+", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--controls", action="store_true")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if not args.worker:
            command = [sys.executable, "-B", "-m", "transcriber.narrator_n5_qualify", "--job", args.job,
                       "--output", str(args.output.expanduser().absolute()), "--worker",
                       "--indices", *map(str, args.indices)] + (["--controls"] if args.controls else [])
            return gpu_ownership.supervise("narrator", command)
        gpu_ownership.verify_worker("narrator")
        from .workbench import narrator
        run(narrator.read_config(), args.job, args.indices, args.output, args.controls)
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, ImportError, AttributeError, TypeError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
