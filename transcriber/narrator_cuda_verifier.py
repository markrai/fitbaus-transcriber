import argparse
import importlib.metadata
import os
from pathlib import Path
import platform
import sys
import tempfile

from . import narrator_edges, narrator_policy, narrator_verifier
from .gpu_ownership import GpuOwnershipError, supervise, verify_worker
from .narrator_cuda_generation import RECEIPT_SCHEMA, TARGET, attempt_settings
from .narrator_qualification import QualificationError, canonical, is_digest, sha
from .narrator_reference import NarratorError, bounded_read
from .narrator_synthesis import (
    MAX_SEGMENT_CHARS, SynthesisError, atomic_bytes, audio_info, bounded_audio,
    read_object,
)


SCHEMA = "fitbaus.narrator-cuda-verification-probe/v1"
MODEL = "whisper-large-v3-turbo"
PACKAGES = ("faster-whisper", "ctranslate2", "av", "numpy", "tokenizers")
OPTIONS = {
    "language": "en", "task": "transcribe", "temperature": 0.0,
    "beam_size": 1, "best_of": 1, "condition_on_previous_text": False,
    "vad_filter": False, "word_timestamps": False,
}


def checked_input(receipt, raw, spoken):
    if not isinstance(spoken, str) or not spoken.strip() or len(spoken) > MAX_SEGMENT_CHARS or "\x00" in spoken:
        raise SynthesisError("Invalid prepared spoken text")
    if (not isinstance(receipt, dict) or receipt.get("schema") != RECEIPT_SCHEMA
            or receipt.get("research_only") is not True or receipt.get("synthesis_qualified") is not False
            or not all(is_digest(receipt.get(key)) for key in
                       ("adapter_sha256", "model_sha256", "reference_profile_sha256"))
            or receipt.get("spoken_text_sha256") != sha(spoken.encode("utf-8"))):
        raise SynthesisError("CUDA generation receipt does not bind this passage")
    info = audio_info(raw)
    if any(receipt.get(key) != value for key, value in info.items()):
        raise SynthesisError("CUDA generation audio differs from its receipt")
    settings = receipt.get("settings")
    if not isinstance(settings, dict) or settings != attempt_settings(
            settings.get("content_class"), settings.get("attempt"), settings.get("rounds")):
        raise SynthesisError("CUDA generation settings differ from the target route")
    tokens = receipt.get("generated_tokens")
    if type(tokens) is not int or not 0 < tokens < settings["generation"]["max_tokens"]:
        raise SynthesisError("CUDA generation receipt contains an invalid token count")
    return settings, info


class TurboVerifier:
    def __init__(self, directory, expected_digest):
        import ctranslate2
        from faster_whisper import WhisperModel

        if not is_digest(expected_digest):
            raise SynthesisError("An operator-bound local Turbo checkpoint digest is required")
        directory = Path(directory).resolve(strict=True)
        if (not directory.is_dir() or not all((directory / name).is_file() for name in
                ("model.bin", "config.json", "tokenizer.json"))):
            raise SynthesisError("Expected an existing local CTranslate2 Turbo checkpoint")
        if narrator_verifier.directory_digest(directory) != expected_digest:
            raise SynthesisError("Verifier checkpoint does not match the operator-bound digest")
        if (ctranslate2.get_cuda_device_count() < 1
                or "float16" not in ctranslate2.get_supported_compute_types("cuda", 0)):
            raise SynthesisError("CUDA FP16 verifier unavailable; no fallback")
        self.identity = {
            "protocol": narrator_verifier.PROTOCOL, "engine": "faster-whisper-ctranslate2",
            "model": MODEL, "model_sha256": expected_digest, "model_family_operator_attested": True,
            "model_family_independently_verified": False, "python": platform.python_version(),
            "packages": {name: importlib.metadata.version(name) for name in PACKAGES},
            "decode": "faster_whisper.audio.decode_audio 16 kHz",
            "options": dict(OPTIONS), "device": "cuda:0", "compute_type": "float16",
        }
        self.model = WhisperModel(str(directory), device="cuda", device_index=0,
                                  compute_type="float16", local_files_only=True)

    def transcribe(self, path):
        from faster_whisper.audio import decode_audio

        segments, _ = self.model.transcribe(decode_audio(str(path), sampling_rate=16000), **OPTIONS)
        return "".join(segment.text for segment in segments).strip()


def evaluate(receipt, raw, spoken, verifier, scratch):
    settings, info = checked_input(receipt, raw, spoken)
    policy = narrator_policy.registered(TARGET)
    scratch = Path(scratch)
    primary = scratch / "primary.wav"
    atomic_bytes(primary, raw)
    transcript = verifier.transcribe(primary)
    if not isinstance(transcript, str):
        raise SynthesisError("Verifier did not return a transcript")
    limits = policy["verification"]["content"]

    def corroborate():
        path = scratch / "corroborate.wav"
        atomic_bytes(path, narrator_edges.corroboration_probe(raw, None, limits["context_s"], limits["pad_s"]))
        return {"transcript": verifier.transcribe(path), "context": "silence"}

    verdict = narrator_verifier.verdict(
        policy, settings["content_class"], spoken, transcript, raw,
        {"audio_s": info["frames"] / info["sample_rate"], "token_limited": False},
        {"inside": False, "context_text": "", "corroborate": corroborate},
    )
    return {
        "schema": SCHEMA, "research_only": True, "synthesis_qualified": False,
        "generation_receipt_sha256": sha(canonical(receipt)), "audio_sha256": info["audio_sha256"],
        "spoken_text_sha256": receipt["spoken_text_sha256"],
        "target_policy_sha256": settings["target_policy_sha256"],
        "verifier": verifier.identity, "context": "isolated-passage-silence", "verdict": verdict,
    }


def probe(args):
    if sys.platform != "linux":
        raise SynthesisError("Run the Turbo verifier inside the existing Linux/WSL2 environment")
    if args.output.exists() or args.output.is_symlink():
        raise SynthesisError("Verification output directory must be new")
    if args.generation.is_symlink() or not args.generation.is_dir():
        raise SynthesisError("Expected a local CUDA generation probe directory")
    receipt = read_object(args.generation / "receipt.json", 65536)
    raw = bounded_audio(args.generation / "passage.wav")
    spoken = bounded_read(args.spoken_text, MAX_SEGMENT_CHARS * 4).decode("utf-8")
    checked_input(receipt, raw, spoken)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    verifier = TurboVerifier(args.verifier_model, args.verifier_sha256)
    with tempfile.TemporaryDirectory(prefix="fitbaus-cp3a-verify-") as scratch:
        result = evaluate(receipt, raw, spoken, verifier, scratch)
    args.output.mkdir(mode=0o700)
    atomic_bytes(args.output / "verification.json", canonical(result))
    return {"schema": SCHEMA, "research_only": True, "synthesis_qualified": False,
            "verification_sha256": sha(canonical(result)), "disposition": result["verdict"]["disposition"]}


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="Isolated CUDA Turbo verification of a CP.2 passage")
    for name in ("generation", "spoken-text", "verifier-model", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--verifier-sha256", required=True)
    parser.add_argument("--confirm-turbo-checkpoint", action="store_true", required=True)
    args = parser.parse_args(arguments)
    try:
        if os.environ.get("FITBAUS_GPU_OWNER_TOKEN") is None:
            if sys.platform != "linux":
                raise SynthesisError("Run the Turbo verifier in Linux/WSL2")
            return supervise("narrator", [sys.executable, "-B", "-m",
                                          "transcriber.narrator_cuda_verifier", *arguments])
        verify_worker("narrator")
        print(canonical(probe(args)).decode("ascii"))
        return 0
    except KeyboardInterrupt:
        return 130
    except (SynthesisError, NarratorError, QualificationError, GpuOwnershipError, OSError,
            ImportError, RuntimeError, ValueError, TypeError, AttributeError, RecursionError) as error:
        print(str(error) if isinstance(error, (SynthesisError, GpuOwnershipError)) else
              "CUDA verification failed; check the local Turbo checkpoint and runtime", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
