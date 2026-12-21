import argparse
import io
import os
from pathlib import Path
import sys
import tempfile

from . import narrator_breeze, narrator_policy
from .gpu_ownership import GpuOwnershipError, supervise, verify_worker
from .narrator_cuda_baseline import TARGET, probe_cuda
from .narrator_qualification import QualificationError, canonical, is_digest, sha
from .narrator_reference import (
    INFERENCE_REVISION, MODEL_REVISION, MAX_PROFILE_BYTES, MAX_WAV_BYTES,
    MAX_TEXT_BYTES, NarratorError, bounded_read, verify_reference,
)
from .narrator_synthesis import (
    MAX_SEGMENT_CHARS, SynthesisError, atomic_bytes, audio_info,
)


ADAPTER_SCHEMA = "fitbaus.narrator-cuda-generation-adapter/v1"
RECEIPT_SCHEMA = "fitbaus.narrator-cuda-generation-probe/v1"
CODEC = "cuda-eager-streaming-2frames-v1"


def attempt_settings(content_class, attempt, rounds=0):
    policy = narrator_policy.registered(TARGET)
    route = narrator_policy.route(policy, content_class, attempt, rounds)
    if route is None or route["route"] != "primary" or route["precision"]["name"] != "bf16":
        raise SynthesisError("Attempt outside the CUDA BF16 target route")
    return {
        "target_policy_sha256": narrator_policy.policy_identity(policy),
        "content_class": content_class,
        "attempt": attempt,
        "rounds": rounds,
        "seed": route["seed"],
        "generation": dict(route["generation"]),
        "max_positions": policy["runtime"]["max_positions"],
        "codec": CODEC,
    }


def sampling_settings(settings):
    g = settings["generation"]
    values = {"temperature": g["temperature"], "top_k": g["top_k"],
              "top_p": g["top_p"], "do_sample": True}
    return {**values, **{"depth_decoder_" + key: value for key, value in values.items()},
            "max_new_tokens": g["max_tokens"]}


def runtime_settings(settings):
    g = settings["generation"]
    return {"max_new_tokens": g["max_tokens"], "max_seq_len": settings["max_positions"],
            "fast_all": False, "temperature": g["temperature"], "top_k": g["top_k"],
            "top_p": g["top_p"], "do_sample": True, "repetition_penalty": g["repetition_penalty"]}


def adapter_identity(model_digest, reference_digest, runtime, settings):
    if not is_digest(model_digest) or not is_digest(reference_digest):
        raise SynthesisError("Invalid CUDA asset identity")
    return sha(canonical({
        "schema": ADAPTER_SCHEMA, "model_revision": MODEL_REVISION,
        "inference_revision": INFERENCE_REVISION, "model_sha256": model_digest,
        "reference_profile_sha256": reference_digest, "runtime": runtime,
        "settings": settings, "adapter_source_sha256": sha(Path(__file__).read_bytes()),
        "legacy_helpers_sha256": sha(Path(narrator_breeze.__file__).read_bytes()),
    }))


class TokenBudget:
    def __init__(self, limit):
        self.limit = limit
        self.steps = 0

    def observe(self, _frame):
        self.steps += 1
        if self.steps >= self.limit:
            raise SynthesisError("CUDA generation reached a token/context limit")

    def finish(self):
        if not 0 < self.steps < self.limit:
            raise SynthesisError("CUDA generation did not finish below its token/context limit")


def render(model_dir, reference_audio, reference_text, text, settings):
    import numpy as np
    import soundfile as sf
    import torch
    from breeze_infer.runtime import (
        load_runtime, resolve_device, set_all_seeds, update_generation_config_for_breeze,
    )
    from breeze_infer.templates import get_template, prepare_inputs, select_template_name
    from models.fast_streaming import FastBreezeStreamingRuntime, FastStreamingConfig

    if not isinstance(text, str) or not text.strip() or len(text) > MAX_SEGMENT_CHARS or "\x00" in text:
        raise SynthesisError("Invalid prepared CUDA passage")
    device = resolve_device()
    if not device.startswith("cuda:"):
        raise SynthesisError("CUDA eager inference is required")
    torch.cuda.set_device(device)
    hardware = probe_cuda()
    tokenizer, model, audio_tokenizer = load_runtime(
        model_dir, device=device, attn_implementation="eager")
    update_generation_config_for_breeze(model, sampling_settings(settings))
    runtime = FastBreezeStreamingRuntime(
        model, audio_tokenizer, FastStreamingConfig(**runtime_settings(settings)), tokenizer=tokenizer)
    if (runtime.fast_enabled or runtime.sample_rate != 24000 or runtime.codec_chunk_frames != 2
            or runtime.dtype != torch.bfloat16 or runtime.device.type != "cuda"):
        raise SynthesisError("Unexpected CUDA eager BF16 runtime")
    request = {"id": "fitbaus-cp2", "text": text, "speaker": "S0",
               "ref_audio_path": str(reference_audio), "ref_text": reference_text}
    with torch.inference_mode():
        set_all_seeds(settings["seed"])
        inputs = prepare_inputs(
            tokenizer, audio_tokenizer, model, [request],
            get_template(select_template_name(request)),
            guidance_scale=settings["generation"]["cfg_scale"],
            guidance_scale_ref=None, guidance_scale_ins=None)
        budget = TokenBudget(narrator_breeze.generation_budget(inputs))
        frames = 0
        output = io.BytesIO()
        with sf.SoundFile(output, mode="w", format="WAV", samplerate=24000,
                          channels=1, subtype="PCM_16") as stream:
            iterator = runtime.iter_audio_chunks(inputs, request_id=request["id"],
                                                 seed=settings["seed"], token_observer=budget.observe)
            try:
                for chunk in iterator:
                    samples = np.asarray(chunk.audio)
                    if (chunk.sample_rate != 24000 or samples.ndim != 1
                            or not np.isfinite(samples).all()):
                        raise SynthesisError("Invalid CUDA audio chunk")
                    frames += len(samples)
                    if frames > 120 * 24000:
                        raise SynthesisError("CUDA audio exceeds passage duration bound")
                    stream.write(samples)
            finally:
                iterator.close()
        budget.finish()
    raw = output.getvalue()
    audio_info(raw)
    return raw, hardware, budget.steps


def probe(args):
    if sys.platform != "linux" or not args.accept_research_license:
        raise SynthesisError("Linux/WSL2 and explicit research-license acknowledgement required")
    if not is_digest(args.model_sha256) or not is_digest(args.reference_profile_sha256):
        raise SynthesisError("Existing operator-bound model and B1 profile identities required")
    settings = attempt_settings(args.content_class, args.attempt, args.rounds)
    checkout = narrator_breeze.verify_checkout(args.breeze_checkout)
    model = args.model.resolve(strict=True)
    if narrator_breeze.model_identity(model) != args.model_sha256:
        raise SynthesisError("Local checkpoint does not match operator-bound model identity")
    if args.output.exists() or args.output.is_symlink():
        raise SynthesisError("CUDA probe output directory must be new")
    text = bounded_read(args.spoken_text, MAX_SEGMENT_CHARS * 4).decode("utf-8")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    sys.path.insert(0, str(checkout))
    try:
        with tempfile.TemporaryDirectory(prefix="fitbaus-cp2-reference-") as temporary:
            root = Path(temporary)
            profile, audio, transcript = root / "profile.json", root / "b1.wav", root / "b1.txt"
            for destination, original, limit in (
                (profile, args.profile, MAX_PROFILE_BYTES),
                (audio, args.reference_audio, MAX_WAV_BYTES),
                (transcript, args.reference_text, MAX_TEXT_BYTES),
            ):
                destination.write_bytes(bounded_read(original, limit))
            reference = verify_reference(profile, audio, transcript)
            reference_digest = sha(canonical(reference))
            if reference_digest != args.reference_profile_sha256:
                raise SynthesisError("B1 profile differs from operator-bound identity")
            raw, hardware, steps = render(model, audio, transcript.read_text(encoding="utf-8").strip(),
                                          text, settings)
        receipt = {
            "schema": RECEIPT_SCHEMA, "research_only": True, "synthesis_qualified": False,
            "adapter_sha256": adapter_identity(args.model_sha256, reference_digest, hardware, settings),
            "model_sha256": args.model_sha256, "reference_profile_sha256": reference_digest,
            "spoken_text_sha256": sha(text.encode("utf-8")), "runtime": hardware,
            "settings": settings, "generated_tokens": steps, **audio_info(raw),
        }
        args.output.mkdir(mode=0o700)
        atomic_bytes(args.output / "passage.wav", raw)
        atomic_bytes(args.output / "receipt.json", canonical(receipt))
        return receipt
    finally:
        sys.path.remove(str(checkout))


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="One-passage, research-only CUDA generation probe")
    for name in ("breeze-checkout", "model", "profile", "reference-audio", "reference-text",
                 "spoken-text", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--model-sha256", required=True)
    parser.add_argument("--reference-profile-sha256", required=True)
    parser.add_argument("--content-class", choices=narrator_policy.CONTENT_CLASSES, required=True)
    parser.add_argument("--attempt", type=int, default=0)
    parser.add_argument("--rounds", type=int, default=0)
    parser.add_argument("--accept-research-license", action="store_true", required=True)
    args = parser.parse_args(arguments)
    try:
        if os.environ.get("FITBAUS_GPU_OWNER_TOKEN") is None:
            if sys.platform != "linux":
                raise SynthesisError("Run the CUDA probe in the existing Linux/WSL2 Breeze environment")
            return supervise("narrator", [sys.executable, "-B", "-m",
                                          "transcriber.narrator_cuda_generation", *arguments])
        verify_worker("narrator")
        print(canonical(probe(args)).decode("ascii"))
        return 0
    except KeyboardInterrupt:
        return 130
    except (SynthesisError, NarratorError, QualificationError, GpuOwnershipError, OSError,
            ImportError, RuntimeError, ValueError, TypeError, AttributeError, RecursionError) as error:
        print(str(error) if isinstance(error, (SynthesisError, GpuOwnershipError)) else
              "CUDA probe failed; inspect private assets and pinned runtime", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
