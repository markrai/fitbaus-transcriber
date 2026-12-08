import argparse
import hashlib
import importlib.metadata
import io
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

from .narrator_qualification import (
    QualificationError, MAX_JSON_BYTES, canonical, is_digest, read_json, sha,
)
from .narrator_reference import (
    INFERENCE_REVISION, MODEL_REVISION, MAX_PROFILE_BYTES, MAX_WAV_BYTES, MAX_TEXT_BYTES,
    NarratorError, bounded_read, verify_reference,
)
from .narrator_synthesis import (
    MAX_REVIEW_BYTES, MAX_SEGMENT_CHARS, SynthesisError, audio_info, run_research_job, verify_plan,
)


ADAPTER_SCHEMA = "fitbaus.breeze-research-adapter/v1"
MAX_MODEL_FILES = 4096
MAX_MODEL_BYTES = 32 * 1024 * 1024 * 1024
MAX_NEW_TOKENS = 1500
MAX_SEQ_LEN = 2048
SEED = 7
CFG_SCALE = 1.0
MAX_RESEARCH_SEGMENTS = 16
SETTINGS = {"mode": "voice_clone", "seed": SEED, "cfg_scale": CFG_SCALE,
            "precision": "bfloat16", "attention": "eager", "fast_all": False,
            "max_new_tokens": MAX_NEW_TOKENS, "max_seq_len": MAX_SEQ_LEN,
            "repetition_penalty": 1.1, "sample_rate": 24000}


def model_identity(directory):
    directory = Path(directory).resolve(strict=True)
    if not directory.is_dir():
        raise SynthesisError("Expected a local Breeze checkpoint directory")
    entries = []
    total = 0
    for root, dirs, files in os.walk(directory, followlinks=False):
        root = Path(root)
        if any((root / name).is_symlink() for name in dirs):
            raise SynthesisError("Model directory links are unsupported")
        for name in sorted(files):
            path = root / name
            if not path.is_file() or len(entries) >= MAX_MODEL_FILES:
                raise SynthesisError("Invalid or oversized model inventory")
            digest = hashlib.sha256()
            size = 0
            with path.open("rb") as stream:
                while block := stream.read(1024 * 1024):
                    size += len(block)
                    total += len(block)
                    if total > MAX_MODEL_BYTES:
                        raise SynthesisError("Model exceeds inventory byte limit")
                    digest.update(block)
            if size != path.stat().st_size:
                raise SynthesisError("Model file changed during inventory")
            entries.append({"path": path.relative_to(directory).as_posix(),
                            "bytes": size, "sha256": digest.hexdigest()})
    if not entries or not (directory / "config.json").is_file() or not (directory / "audio_tokenizer").is_dir():
        raise SynthesisError("Incomplete local Breeze checkpoint")
    entries.sort(key=lambda row: row["path"])
    return sha(canonical(entries))


def git_output(directory, *arguments):
    try:
        result = subprocess.run(["git", "-C", str(directory), *arguments],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        raise SynthesisError("Cannot verify the local Breeze checkout") from None
    return result.stdout


def verify_checkout(directory):
    directory = Path(directory).resolve(strict=True)
    if git_output(directory, "rev-parse", "HEAD").decode("ascii").strip() != INFERENCE_REVISION:
        raise SynthesisError("Breeze inference revision differs from B1 audition")
    if git_output(directory, "status", "--porcelain", "--untracked-files=all"):
        raise SynthesisError("Breeze checkout must be clean")
    if not (directory / "infer.py").is_file() or not (directory / "breeze_infer" / "runtime.py").is_file():
        raise SynthesisError("Breeze inference checkout is incomplete")
    return directory


def adapter_identity(model_digest, runtime_identity):
    if not is_digest(model_digest):
        raise SynthesisError("Invalid model content identity")
    return sha(canonical({"schema": ADAPTER_SCHEMA, "model_revision": MODEL_REVISION,
                          "inference_revision": INFERENCE_REVISION, "model_sha256": model_digest,
                          "settings": SETTINGS, "runtime": runtime_identity,
                          "adapter_source_sha256": sha(Path(__file__).read_bytes())}))


def runtime_identity(torch):
    if not torch.cuda.is_available():
        raise SynthesisError("Breeze research requires CUDA; CPU fallback is disabled")
    device = torch.cuda.current_device()
    distributions = sorted((dist.metadata.get("Name", ""), dist.version)
                           for dist in importlib.metadata.distributions())
    return {"python": platform.python_version(), "platform": platform.platform(),
            "packages": distributions, "torch": torch.__version__, "cuda": torch.version.cuda,
            "device": torch.cuda.get_device_name(device),
            "capability": list(torch.cuda.get_device_capability(device))}


def generation_budget(inputs):
    widths = []
    for key in ("input_ids", "cfg_negative_prompt_ids"):
        value = inputs.get(key)
        if value is not None:
            shape = value.shape
            if len(shape) != 2 or shape[0] != 1 or not 0 < shape[1] < MAX_SEQ_LEN:
                raise SynthesisError("Unsupported Breeze prompt shape")
            widths.append(shape[1])
    if not widths or inputs.get("input_ids") is None:
        raise SynthesisError("Missing Breeze prompt")
    budget = min(MAX_NEW_TOKENS, MAX_SEQ_LEN - max(widths) - 1)
    if budget <= 1:
        raise SynthesisError("B1 reference and text exhaust the generation context")
    return budget


class BreezeRenderer:
    def __init__(self, model_dir, reference_audio, reference_text):
        self.model_dir = Path(model_dir)
        self.reference_audio = Path(reference_audio)
        self.reference_text = reference_text
        self.runtime = None

    def load(self):
        from breeze_infer.runtime import load_runtime, resolve_device, update_generation_config_for_breeze
        from models.fast_streaming import FastBreezeStreamingRuntime, FastStreamingConfig

        device = resolve_device()
        if not device.startswith("cuda:"):
            raise SynthesisError("CUDA eager inference is required")
        self.tokenizer, self.model, self.audio_tokenizer = load_runtime(
            self.model_dir, device=device, attn_implementation="eager")
        update_generation_config_for_breeze(self.model)
        self.runtime = FastBreezeStreamingRuntime(
            self.model, self.audio_tokenizer,
            FastStreamingConfig(max_new_tokens=MAX_NEW_TOKENS, max_seq_len=MAX_SEQ_LEN,
                                fast_all=False, repetition_penalty=1.1),
            tokenizer=self.tokenizer)
        if self.runtime.fast_enabled or self.runtime.sample_rate != 24000:
            raise SynthesisError("Unexpected Breeze runtime settings")

    def __call__(self, text, index):
        import numpy as np
        import soundfile as sf
        import torch
        from breeze_infer.runtime import set_all_seeds
        from breeze_infer.templates import get_template, prepare_inputs, select_template_name

        if not isinstance(text, str) or not text.strip() or len(text) > MAX_SEGMENT_CHARS:
            raise SynthesisError("Invalid research segment")
        if self.runtime is None:
            self.load()
        request = {"id": f"fitbaus-{index}", "text": text, "speaker": "S0",
                   "ref_audio_path": str(self.reference_audio), "ref_text": self.reference_text}
        with torch.inference_mode():
            set_all_seeds(SEED)
            inputs = prepare_inputs(self.tokenizer, self.audio_tokenizer, self.model, [request],
                                    get_template(select_template_name(request)),
                                    guidance_scale=CFG_SCALE, guidance_scale_ref=None,
                                    guidance_scale_ins=None)
            budget = generation_budget(inputs)
            steps = 0
            frames = 0

            def observe(_frame):
                nonlocal steps
                steps += 1

            output = io.BytesIO()
            with sf.SoundFile(output, mode="w", format="WAV", samplerate=24000,
                              channels=1, subtype="PCM_16") as stream:
                iterator = self.runtime.iter_audio_chunks(inputs, request_id=request["id"],
                                                          seed=SEED, token_observer=observe)
                try:
                    for chunk in iterator:
                        samples = np.asarray(chunk.audio)
                        if (chunk.sample_rate != 24000 or samples.ndim != 1
                                or not np.isfinite(samples).all()):
                            raise SynthesisError("Invalid Breeze audio chunk")
                        frames += len(samples)
                        if frames > 120 * 24000 or steps >= budget:
                            raise SynthesisError("Breeze reached a generation limit; segment not committed")
                        stream.write(samples)
                finally:
                    iterator.close()
            if not 0 < steps < budget:
                raise SynthesisError("Breeze generation ended at an unsupported token limit")
        raw = output.getvalue()
        audio_info(raw)
        return raw


def research_run(args):
    if sys.platform != "linux":
        raise SynthesisError("Breeze research adapter requires Linux or WSL2")
    if not args.accept_research_license or not 1 <= args.max_new <= MAX_RESEARCH_SEGMENTS:
        raise SynthesisError("Explicit research-license acknowledgement and bounded segment budget required")
    checkout = verify_checkout(args.breeze_checkout)
    model = args.model.resolve(strict=True)
    if not is_digest(args.model_sha256) or model_identity(model) != args.model_sha256:
        raise SynthesisError("Local checkpoint does not match operator-bound model identity")
    source = read_json(args.source, MAX_JSON_BYTES)
    review = read_json(args.review, MAX_REVIEW_BYTES)
    plan = read_json(args.plan, MAX_JSON_BYTES)
    verify_plan(source, review, plan)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    sys.path.insert(0, str(checkout))
    try:
        import torch

        identity = adapter_identity(args.model_sha256, runtime_identity(torch))
        with tempfile.TemporaryDirectory(prefix="fitbaus-b1-reference-") as temporary:
            directory = Path(temporary)
            profile = directory / "profile.json"
            audio = directory / "b1.wav"
            text = directory / "b1.txt"
            for destination, original, limit in (
                (profile, args.profile, MAX_PROFILE_BYTES),
                (audio, args.reference_audio, MAX_WAV_BYTES),
                (text, args.reference_text, MAX_TEXT_BYTES),
            ):
                destination.write_bytes(bounded_read(original, limit))
            verify_reference(profile, audio, text)
            renderer = BreezeRenderer(model, audio, text.read_text(encoding="utf-8").strip())
            result = run_research_job(args.work_dir, source, review, plan,
                                      profile_path=profile, audio_path=audio, text_path=text,
                                      adapter_id=identity, render=renderer, max_new=args.max_new)
            return {**result, "adapter_sha256": identity, "model_sha256": args.model_sha256,
                    "settings": SETTINGS, "research_only": True}
    finally:
        sys.path.remove(str(checkout))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Private Breeze B1 research adapter")
    sub = parser.add_subparsers(dest="action", required=True)
    inventory = sub.add_parser("model-identity")
    inventory.add_argument("model", type=Path)
    run = sub.add_parser("research-run")
    for name in ("source", "review", "plan", "profile", "reference-audio", "reference-text",
                 "breeze-checkout", "model", "work-dir"):
        run.add_argument("--" + name, type=Path, required=True)
    run.add_argument("--model-sha256", required=True)
    run.add_argument("--max-new", type=int, required=True)
    run.add_argument("--accept-research-license", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = ({"model_sha256": model_identity(args.model), "model_revision": MODEL_REVISION,
                   "revision_attested": False} if args.action == "model-identity" else research_run(args))
    except KeyboardInterrupt:
        print("Research run interrupted; committed checkpoints retained", file=sys.stderr)
        return 130
    except (SynthesisError, NarratorError, QualificationError, OSError, ImportError,
            RuntimeError, ValueError, RecursionError) as error:
        print(str(error) if isinstance(error, SynthesisError) else
              "Breeze research failed; check local model, reference and isolated CUDA environment",
              file=sys.stderr)
        return 1
    print(canonical(result).decode("ascii"))
    return 0


def launch_cli(argv=None):
    from .gpu_ownership import launch

    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == "research-run" and not any(
            arg in ("-h", "--help") for arg in arguments):
        return launch("narrator", arguments)
    return main(arguments)


if __name__ == "__main__":
    raise SystemExit(launch_cli())
