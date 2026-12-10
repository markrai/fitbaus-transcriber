import argparse
import importlib.metadata
import inspect
import io
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
import time
import traceback
import wave

from .narrator_breeze import model_identity, MAX_RESEARCH_SEGMENTS
from .narrator_qualification import QualificationError, MAX_JSON_BYTES, canonical, is_digest, read_json, sha
from .narrator_reference import MAX_PROFILE_BYTES, MAX_WAV_BYTES, MAX_TEXT_BYTES, NarratorError, bounded_read, verify_reference
from .narrator_synthesis import MAX_REVIEW_BYTES, MAX_SEGMENT_CHARS, SynthesisError, audio_info, run_research_job, verify_plan


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_VOICE_DIR = ROOT / "assets" / "narrator" / "b1"
SCHEMA = "fitbaus.breeze-mlx-research-adapter/v1"
SETTINGS = {"mode": "voice_clone", "seed": 7, "cfg_scale": 1.0, "precision": "bf16",
            "voice": "S0", "max_tokens": 1500, "temperature": 0.9, "top_k": 50,
            "top_p": 1.0, "repetition_penalty": 1.1, "sample_rate": 24000,
            "stream": False, "split_pattern": None}


def require_platform():
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise SynthesisError("Native Breeze MLX requires Apple Silicon macOS.")


def checked_model(directory):
    directory = Path(directory).resolve(strict=True)
    config = read_json(directory / "config.json", MAX_JSON_BYTES)
    if (not isinstance(config, dict) or config.get("model_type") != "breeze_tts"
            or config.get("quantization") or config.get("quantization_config")):
        raise SynthesisError("Expected the unquantized local Breeze TTS 2 MLX checkpoint.")
    return directory


def identity(digest):
    packages = sorted((d.metadata.get("Name", ""), d.version)
                      for d in importlib.metadata.distributions())
    return sha(canonical({"schema": SCHEMA, "model_sha256": digest, "settings": SETTINGS,
                          "runtime": {"python": platform.python_version(),
                                      "platform": platform.platform(),
                                      "machine": platform.machine(), "packages": packages},
                          "adapter_source_sha256": sha(Path(__file__).read_bytes())}))


def encode_audio(audio):
    import numpy as np

    audio = np.asarray(audio, dtype=np.float32)
    if (audio.ndim != 1 or not 0 < len(audio) <= 120 * 24000
            or not np.isfinite(audio).all()):
        raise SynthesisError("Invalid Breeze MLX audio segment.")
    pcm = np.clip(np.floor(audio.astype(np.float64) * 32768.0), -32768, 32767).astype("<i2")
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(24000)
        stream.writeframes(pcm.tobytes())
    raw = output.getvalue()
    audio_info(raw)
    return raw


class MlxBreezeRenderer:
    def __init__(self, model_dir, reference_audio, reference_text):
        self.model_dir = model_dir
        self.reference_audio = reference_audio
        self.reference_text = reference_text
        self.model = None
        self.model_load_s = 0.0
        self.generation_s = 0.0
        self.wav_encode_s = 0.0
        self.render_s = 0.0

    def load(self):
        import mlx.core as mx
        from mlx_audio.tts.utils import load
        if not mx.metal.is_available():
            raise SynthesisError("MLX Metal is unavailable; CPU fallback is disabled.")
        self.model = load(str(self.model_dir))
        required = {"text", "voice", "ref_audio", "ref_text", "cfg_scale", "max_tokens",
                    "temperature", "top_k", "top_p", "repetition_penalty", "seed",
                    "stream", "split_pattern"}
        if not required <= set(inspect.signature(self.model.generate).parameters):
            raise SynthesisError("Installed MLX-Audio Breeze API is incompatible.")
        if self.model.sample_rate != 24000:
            raise SynthesisError("Unexpected Breeze MLX sample rate.")

    def __call__(self, text, index):
        started = time.perf_counter()
        raw = self.render(text, index)
        self.render_s += time.perf_counter() - started
        return raw

    def render(self, text, index):
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_SEGMENT_CHARS:
            raise SynthesisError("Invalid research segment")
        if self.model is None:
            started = time.perf_counter()
            self.load()
            self.model_load_s += time.perf_counter() - started
        started = time.perf_counter()
        options = {k: v for k, v in SETTINGS.items() if k not in ("mode", "precision", "sample_rate")}
        iterator = self.model.generate(text=text, ref_audio=str(self.reference_audio),
                                       ref_text=self.reference_text, **options)
        try:
            result = next(iterator, None)
            if (result is None or result.sample_rate != 24000
                    or not 0 < result.token_count < SETTINGS["max_tokens"]
                    or not result.is_final_chunk or result.is_streaming_chunk):
                raise SynthesisError("Breeze MLX segment did not complete within its generation limit.")
            self.generation_s += time.perf_counter() - started
            encoding = time.perf_counter()
            raw = encode_audio(result.audio)
            self.wav_encode_s += time.perf_counter() - encoding
            started = time.perf_counter()
            if next(iterator, None) is not None:
                raise SynthesisError("Breeze MLX returned multiple results for one source span.")
            return raw
        finally:
            iterator.close()


def research_run(args):
    started = time.perf_counter()
    require_platform()
    if not args.accept_research_license or not 1 <= args.max_new <= MAX_RESEARCH_SEGMENTS:
        raise SynthesisError("Explicit research-license acknowledgement and bounded segment budget required.")
    model = checked_model(args.model)
    hashing = time.perf_counter()
    if not is_digest(args.model_sha256) or model_identity(model) != args.model_sha256:
        raise SynthesisError("Local checkpoint does not match operator-bound model identity")
    model_hash_s = time.perf_counter() - hashing
    source = read_json(args.source, MAX_JSON_BYTES)
    review = read_json(args.review, MAX_REVIEW_BYTES)
    plan = read_json(args.plan, MAX_JSON_BYTES)
    verify_plan(source, review, plan)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    adapter_id = identity(args.model_sha256)
    with tempfile.TemporaryDirectory(prefix="fitbaus-mlx-b1-") as temporary:
        directory = Path(temporary)
        profile, audio, text = (directory / name for name in ("profile.json", "b1.wav", "b1.txt"))
        for destination, original, limit in ((profile, args.profile, MAX_PROFILE_BYTES),
                                              (audio, args.reference_audio, MAX_WAV_BYTES),
                                              (text, args.reference_text, MAX_TEXT_BYTES)):
            destination.write_bytes(bounded_read(original, limit))
        verify_reference(profile, audio, text)
        renderer = MlxBreezeRenderer(model, audio, text.read_text(encoding="utf-8").strip())
        run_started = time.perf_counter()
        result = run_research_job(args.work_dir, source, review, plan, profile_path=profile,
                                  audio_path=audio, text_path=text, adapter_id=adapter_id,
                                  render=renderer, max_new=args.max_new)
        run_s = time.perf_counter() - run_started
        performance = {
            "worker_s": time.perf_counter() - started,
            "model_hash_s": model_hash_s,
            "model_load_s": renderer.model_load_s,
            "generation_s": renderer.generation_s,
            "wav_encode_s": renderer.wav_encode_s,
            "renderer_other_s": max(0.0, renderer.render_s - renderer.model_load_s
                                    - renderer.generation_s - renderer.wav_encode_s),
            "checkpoint_and_validation_s": max(0.0, run_s - renderer.render_s),
        }
        return {**result, "adapter_sha256": adapter_id, "model_sha256": args.model_sha256,
                "settings": SETTINGS, "research_only": True, "mlx_performance": performance}


def reference_paths(args):
    explicit = (args.profile, args.reference_audio, args.reference_text)
    if all(path is None for path in explicit):
        directory = DEFAULT_VOICE_DIR
        return (directory / "B1-profile.json", directory / "B1_mature_british_male.wav",
                directory / "B1-reference.txt")
    if any(path is None for path in explicit):
        raise SynthesisError("Supply all three B1 reference paths, or omit all three for the repository B1 voice bundle.")
    return explicit


def configure(args):
    require_platform()
    if sys.version_info[:2] != (3, 12):
        raise SynthesisError("Configure Narrator using Python 3.12.")
    model = checked_model(args.model)
    profile, audio, text = (p.expanduser().resolve(strict=True) for p in
                            reference_paths(args))
    verify_reference(profile, audio, text)
    work = args.work_dir.expanduser().resolve()
    path = args.config.expanduser().resolve()
    if any(p.is_relative_to(ROOT) for p in (path, work, model)):
        raise SynthesisError("Keep model, configuration and work files outside the checkout.")
    default_paths = (DEFAULT_VOICE_DIR / "B1-profile.json",
                     DEFAULT_VOICE_DIR / "B1_mature_british_male.wav",
                     DEFAULT_VOICE_DIR / "B1-reference.txt")
    if any(p.is_relative_to(ROOT) and p != default for p, default in
           zip((profile, audio, text), default_paths)):
        raise SynthesisError("Only the designated B1 reference assets may be inside the checkout.")
    value = {"backend": "mlx", "python": sys.executable, "model": str(model),
             "model_sha256": model_identity(model), "profile": str(profile),
             "reference_audio": str(audio), "reference_text": str(text), "work_dir": str(work)}
    path.parent.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w",
                   encoding="utf-8") as output:
        json.dump(value, output, indent=2)
        output.write("\n")
    return {"configured": True, "config": str(path), "model_sha256": value["model_sha256"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Native Apple Silicon Breeze B1 research adapter")
    sub = parser.add_subparsers(dest="action", required=True)
    setup = sub.add_parser("configure")
    setup.add_argument("--config", type=Path,
                       default=Path.home() / "Library" / "Application Support" / "FitBaus" / "narrator.json")
    run = sub.add_parser("research-run")
    for name in ("model", "work-dir"):
        for command in (setup, run):
            command.add_argument("--" + name, type=Path, required=True)
    for name in ("profile", "reference-audio", "reference-text"):
        setup.add_argument("--" + name, type=Path)
        run.add_argument("--" + name, type=Path, required=True)
    for name in ("source", "review", "plan"):
        run.add_argument("--" + name, type=Path, required=True)
    run.add_argument("--model-sha256", required=True)
    run.add_argument("--max-new", type=int, required=True)
    run.add_argument("--accept-research-license", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = configure(args) if args.action == "configure" else research_run(args)
    except KeyboardInterrupt:
        print("Research run interrupted; committed checkpoints retained", file=sys.stderr)
        return 130
    except FileNotFoundError:
        if args.action == "research-run":
            traceback.print_exc(file=sys.stderr)
        else:
            print("Required model, B1 reference or configuration path not found. Check assets/narrator/b1 and the supplied paths.", file=sys.stderr)
        return 1
    except (SynthesisError, NarratorError, QualificationError, OSError, ImportError,
            RuntimeError, ValueError, RecursionError, AttributeError, TypeError) as error:
        if args.action == "research-run":
            traceback.print_exc(file=sys.stderr)
        else:
            print(str(error) if isinstance(error, SynthesisError) else
                  "Breeze MLX configuration failed: " + type(error).__name__, file=sys.stderr)
        return 1
    print(canonical(result).decode("ascii"))
    return 0


def launch_cli(argv=None):
    from .gpu_ownership import launch
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == "research-run" and not any(a in ("-h", "--help") for a in arguments):
        return launch("narrator", ["mlx", *arguments])
    return main(arguments)


if __name__ == "__main__":
    raise SystemExit(launch_cli())
