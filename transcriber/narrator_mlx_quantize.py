import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from . import gpu_ownership, narrator_mlx, narrator_mlx_profile
from .narrator_breeze import model_identity
from .narrator_qualification import MAX_JSON_BYTES, canonical, read_json, sha
from .narrator_reference import (
    MAX_PROFILE_BYTES, MAX_TEXT_BYTES, MAX_WAV_BYTES, bounded_read, verify_reference,
)
from .narrator_synthesis import SynthesisError, atomic_bytes, audio_info, verify_plan
from .workbench import narrator


SCHEMA = "fitbaus.mlx-q8-experiment/v1"
GROUP_SIZE = 64
BITS = 8


def eligible_linear(module, linear_type):
    return (isinstance(module, linear_type)
            and len(module.weight.shape) == 2
            and module.weight.shape[-1] % GROUP_SIZE == 0)


def candidate_mode(bits):
    if type(bits) is not int or bits not in (4, 8):
        raise SynthesisError("Only affine 4-bit and 8-bit experiments are supported.")
    return f"q{bits}"


def quantize_transformers(model, nn, mx, bits=BITS):
    candidate_mode(bits)
    groups = {"backbone": model.backbone_model.layers,
              "depth_decoder": model.depth_decoder.model.layers}
    converted = {}
    for name, blocks in groups.items():
        paths = []
        for index, block in enumerate(blocks):
            def predicate(path, module):
                if eligible_linear(module, nn.Linear):
                    paths.append(f"{index}.{path}")
                    return True
                return False
            nn.quantize(block, group_size=GROUP_SIZE, bits=bits, mode="affine",
                        class_predicate=predicate)
            mx.eval(block.parameters())
            mx.clear_cache()
        if not paths:
            raise SynthesisError("No eligible transformer linear layers in " + name)
        converted[name] = paths
    return converted


def measure(renderer, segment, retained, mode, mx):
    mx.synchronize()
    mx.reset_peak_memory()
    active_before = mx.get_active_memory()
    previous = renderer.generation_s
    started = time.perf_counter()
    raw = renderer(segment["text"].strip(), segment["index"])
    mx.synchronize()
    elapsed = time.perf_counter() - started
    if elapsed <= 0:
        raise SynthesisError("Invalid experiment timing.")
    seconds = audio_info(raw)["frames"] / 24000
    return raw, {
        "mode": mode, "index": segment["index"],
        "characters": len(segment["text"].strip()),
        "render_s": elapsed, "generation_s": renderer.generation_s - previous,
        "audio_seconds": seconds, "audio_realtime_factor": seconds / elapsed,
        "active_before_bytes": active_before,
        "peak_mlx_bytes": mx.get_peak_memory(),
        "active_after_bytes": mx.get_active_memory(),
        "audio_sha256": sha(raw), "retained_audio_sha256": sha(retained),
        "identical_to_retained": raw == retained,
    }


def compare(bf16, candidate, bits=BITS):
    mode = candidate_mode(bits)
    if bf16["index"] != candidate["index"]:
        raise SynthesisError("Experiment sample indices differ.")
    return {
        "index": bf16["index"],
        "wall_speedup": bf16["render_s"] / candidate["render_s"],
        "audio_throughput_speedup": candidate["audio_realtime_factor"] / bf16["audio_realtime_factor"],
        "duration_ratio": candidate["audio_seconds"] / bf16["audio_seconds"],
        "peak_mlx_bytes_bf16": bf16["peak_mlx_bytes"],
        f"peak_mlx_bytes_{mode}": candidate["peak_mlx_bytes"],
    }


def private_output(path, workspace):
    path = Path(path).expanduser()
    if not path.is_absolute() or path.is_symlink():
        raise SynthesisError("Use a new absolute private experiment directory.")
    resolved = path.resolve()
    if (resolved.is_relative_to(narrator_mlx.ROOT)
            or resolved.is_relative_to(Path(workspace).resolve())):
        raise SynthesisError("Keep experiment output outside the checkout and production Narrator workspace.")
    resolved.mkdir(mode=0o700, parents=False, exist_ok=False)
    return resolved


def save_report(output, report):
    atomic_bytes(output / "report.json", canonical(report))
    print(json.dumps(report, sort_keys=True), flush=True)


def run(config, job_id, indices, output, bits=BITS):
    candidate = candidate_mode(bits)
    narrator_mlx.require_platform()
    root, job, inputs, plan, eligible, _ = narrator_mlx_profile.inspect_job(config, job_id)
    if not 1 <= len(indices) <= 3 or len(set(indices)) != len(indices) or not set(indices) <= eligible:
        raise SynthesisError("Choose one to three distinct measured segment indices.")
    verify_plan(read_json(inputs / "source.json", MAX_JSON_BYTES),
                read_json(inputs / "review.json", narrator_mlx.MAX_REVIEW_BYTES), plan)
    model = narrator_mlx.checked_model(config["model"])
    if (model_identity(model) != config["model_sha256"]
            or narrator_mlx.identity(config["model_sha256"]) != job["adapter_sha256"]):
        raise SynthesisError("Baseline adapter/model/runtime differs; restore the exact baseline environment.")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import mlx.core as mx
    import mlx.nn as nn

    with tempfile.TemporaryDirectory(prefix=f"fitbaus-mlx-{candidate}-") as temporary:
        directory = Path(temporary)
        profile, audio, text = (directory / name for name in ("profile.json", "b1.wav", "b1.txt"))
        for path, key, limit in ((profile, "profile", MAX_PROFILE_BYTES),
                                 (audio, "reference_audio", MAX_WAV_BYTES),
                                 (text, "reference_text", MAX_TEXT_BYTES)):
            path.write_bytes(bounded_read(config[key], limit))
        if sha(canonical(verify_reference(profile, audio, text))) != job["reference_profile_sha256"]:
            raise SynthesisError("Baseline B1 reference differs.")
        output = private_output(output, root)
        report = {
            "schema": f"fitbaus.mlx-{candidate}-experiment/v1", "job_id": job_id, "plan_sha256": job["plan_sha256"],
            "model_sha256": config["model_sha256"], "adapter_sha256": job["adapter_sha256"],
            "reference_profile_sha256": job["reference_profile_sha256"],
            "indices": indices, "bits": bits, "group_size": GROUP_SIZE, "mode": "affine",
            "scope": "backbone and depth-decoder transformer linear layers",
            "status": "running", "bf16": [], candidate: [], "comparisons": [],
        }
        save_report(output, report)
        try:
            retained = {
                index: narrator.verified_audio(root, plan, {"job_id": job_id,
                    "completed_segments": index + 1, "adapter_sha256": job["adapter_sha256"]}, index)
                for index in indices
            }
            renderer = narrator_mlx.MlxBreezeRenderer(model, audio, text.read_text(encoding="utf-8").strip())
            started = time.perf_counter()
            renderer.load()
            mx.eval(renderer.model.parameters())
            mx.synchronize()
            report["model_load_s"] = time.perf_counter() - started
            for mode in ("bf16", candidate):
                if mode == candidate:
                    mx.reset_peak_memory()
                    started = time.perf_counter()
                    report["quantized_layers"] = quantize_transformers(renderer.model, nn, mx, bits)
                    mx.synchronize()
                    report["quantize_s"] = time.perf_counter() - started
                    report["quantize_peak_mlx_bytes"] = mx.get_peak_memory()
                    save_report(output, report)
                for index in indices:
                    raw, row = measure(renderer, plan["segments"][index], retained[index], mode, mx)
                    atomic_bytes(output / f"{index:06d}-{mode}.wav", raw)
                    report[mode].append(row)
                    if mode == candidate:
                        report["comparisons"].append(compare(
                            next(item for item in report["bf16"] if item["index"] == index), row, bits))
                    save_report(output, report)
                    if mode == "bf16" and not row["identical_to_retained"]:
                        raise SynthesisError("BF16 replay differs from retained audio; refusing unmatched quantized comparison.")
            baseline = report["bf16"]
            candidate_rows = report[candidate]
            base_wall = sum(row["render_s"] for row in baseline)
            candidate_wall = sum(row["render_s"] for row in candidate_rows)
            base_audio = sum(row["audio_seconds"] for row in baseline)
            candidate_audio = sum(row["audio_seconds"] for row in candidate_rows)
            report["aggregate"] = {
                "wall_speedup": base_wall / candidate_wall,
                "audio_throughput_speedup": (candidate_audio / candidate_wall) / (base_audio / base_wall),
                "bf16_render_s": base_wall, f"{candidate}_render_s": candidate_wall,
                "bf16_audio_seconds": base_audio, f"{candidate}_audio_seconds": candidate_audio,
            }
            report["status"] = "listening_review_required"
            save_report(output, report)
        except BaseException as error:
            report["status"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
            report["error_type"] = type(error).__name__
            save_report(output, report)
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Isolated BF16 versus mixed Q8 or Q4 Breeze experiment.")
    parser.add_argument("--job", required=True)
    parser.add_argument("--indices", nargs="+", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bits", type=int, choices=(4, 8), default=BITS)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if not args.worker:
            return gpu_ownership.supervise("narrator", [
                sys.executable, "-B", "-m", "transcriber.narrator_mlx_quantize",
                "--job", args.job, "--indices", *map(str, args.indices),
                "--output", str(args.output.expanduser().absolute()), "--bits", str(args.bits), "--worker",
            ])
        gpu_ownership.verify_worker("narrator")
        run(narrator.read_config(), args.job, args.indices, args.output, args.bits)
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, ImportError, AttributeError, TypeError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
