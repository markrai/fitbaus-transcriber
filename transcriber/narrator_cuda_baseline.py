import argparse
import importlib.metadata
import platform
import sys
from pathlib import Path

from . import narrator_breeze, narrator_policy
from .narrator_qualification import QualificationError, canonical, is_digest, sha
from .narrator_reference import NarratorError, verify_reference, INFERENCE_REVISION, MODEL_REVISION
from .narrator_synthesis import SynthesisError


SCHEMA = "fitbaus.narrator-cuda-baseline/v1"
TARGET = "mlx-bf16-spoken-v4-r1"
PACKAGES = ("torch", "transformers", "numpy", "soundfile", "faster-whisper",
            "ctranslate2", "av", "huggingface-hub", "openai-whisper")


def target_mapping():
    policy = narrator_policy.registered(TARGET)
    return {
        "target_policy": TARGET,
        "target_policy_sha256": narrator_policy.policy_identity(policy),
        "target": {key: policy[key] for key in
                   ("voice", "precision", "presentation", "segmentation", "generation",
                    "seeds", "decode", "verification", "fallback")},
        "target_max_positions": policy["runtime"]["max_positions"],
        "legacy_cuda_settings": dict(narrator_breeze.SETTINGS),
        "mapping_to_confirm": [
            "effective temperature, top_k and top_p in the pinned CUDA sampler",
            "guidance and repetition penalty application across backbone and depth",
            "per-attempt seed propagation versus legacy fixed seed",
            "prompt width, generated token count and limit termination",
            "codec chunk size, left context, output length and finalization",
            "local Whisper large-v3-turbo verifier identity and decoding settings",
            "exclusive GPU residency and cleanup between synthesis and verification",
        ],
    }


def package_versions():
    found = {}
    for name in PACKAGES:
        try:
            found[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            found[name] = None
    return found


def probe_cuda():
    if sys.platform != "linux":
        raise SynthesisError("Run the baseline inside the existing Linux/WSL2 Breeze environment")
    import torch

    if not torch.cuda.is_available() or not torch.version.cuda:
        raise SynthesisError("NVIDIA CUDA is unavailable; no CPU fallback")
    device = torch.cuda.current_device()
    properties = torch.cuda.get_device_properties(device)
    if not torch.cuda.is_bf16_supported(including_emulation=False):
        raise SynthesisError("Native CUDA BF16 is unavailable")
    return {
        "python": platform.python_version(),
        "system": platform.system(),
        "machine": platform.machine(),
        "torch": str(torch.__version__),
        "cuda": torch.version.cuda,
        "device": torch.cuda.get_device_name(device),
        "compute_capability": list(torch.cuda.get_device_capability(device)),
        "total_vram_bytes": int(properties.total_memory),
        "native_bf16": True,
        "packages": package_versions(),
    }


def baseline(args):
    if not is_digest(args.model_sha256):
        raise SynthesisError("Expected an existing operator-bound model SHA-256")
    checkout = narrator_breeze.verify_checkout(args.breeze_checkout)
    if narrator_breeze.model_identity(args.model) != args.model_sha256:
        raise SynthesisError("Local checkpoint does not match operator-bound model identity")
    reference = verify_reference(args.profile, args.reference_audio, args.reference_text)
    runtime = probe_cuda()
    if not runtime["native_bf16"]:
        raise SynthesisError("Native CUDA BF16 is unavailable")
    return {
        "schema": SCHEMA,
        "status": "inventory_complete_mapping_unverified",
        "synthesis_qualified": False,
        "physical_generation_tested": False,
        "model_revision": MODEL_REVISION,
        "model_revision_attested": False,
        "model_sha256": args.model_sha256,
        "inference_revision": INFERENCE_REVISION,
        "upstream_runtime_sha256": sha((checkout / "breeze_infer" / "runtime.py").read_bytes()),
        "reference_profile_sha256": sha(canonical(reference)),
        "reference_audio_sha256": reference["reference_audio_sha256"],
        "reference_text_sha256": reference["reference_text_sha256"],
        "reference_frames": reference["reference_frames"],
        "runtime": runtime,
        "mapping": target_mapping(),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only CUDA Narrator baseline; no synthesis or model loading")
    for name in ("breeze-checkout", "model", "profile", "reference-audio", "reference-text"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--model-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        result = baseline(args)
    except (SynthesisError, NarratorError, QualificationError, OSError, ImportError,
            RuntimeError, TypeError, ValueError, AttributeError, RecursionError) as error:
        print(str(error) if isinstance(error, SynthesisError) else
              "CUDA baseline failed; check existing private assets and the pinned CUDA environment",
              file=sys.stderr)
        return 1
    print(canonical(result).decode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
