import gc
import hashlib
import importlib.metadata
import inspect
from pathlib import Path
import platform
import re
import subprocess
import time

from . import narrator_mlx, narrator_mlx_quantize
from .narrator_policy import PRECISIONS, checked_policy
from .narrator_qualification import canonical, sha
from .narrator_synthesis import MAX_SEGMENT_CHARS, SynthesisError, audio_info


SCHEMA = "fitbaus.breeze-mlx-policy-adapter/v1"
SOURCES = ("narrator_mlx.py", "narrator_mlx_quantize.py", "narrator_mlx_runtime.py", "narrator_presentation.py",
           "narrator_verifier.py", "narrator_lab_text.py", "narrator_fidelity.py", "narrator_segmentation.py",
           "narrator_policy.py", "narrator_n5.py")
QUALIFIED_CHUNKED_DECODE = "5b637fa83fdd6282a13b71c259f2fbbf1eca5ba348fa3f335d5ce17ee0d7f451"
FIXED_OPTIONS = {"voice": "S0", "stream": False, "split_pattern": None}
PAGE_BYTES = 16384


def source_digests(sources=SOURCES):
    directory = Path(__file__).resolve().parent
    return {name: sha((directory / name).read_bytes()) for name in sources}


def adapter_identity(model_sha256, verifier=None, sources=SOURCES):
    packages = sorted((d.metadata.get("Name", ""), d.version) for d in importlib.metadata.distributions())
    return sha(canonical({"schema": SCHEMA, "model_sha256": model_sha256,
                          "runtime": {"python": platform.python_version(), "platform": platform.platform(),
                                      "machine": platform.machine(), "packages": packages},
                          "sources": source_digests(sources), "verifier": verifier}))


def decoder_of(model):
    tokenizer = getattr(model, "audio_tokenizer", None)
    decoder = getattr(tokenizer, "decoder", None)
    method = getattr(type(decoder), "chunked_decode", None)
    if decoder is None or not callable(method) or type(getattr(decoder, "total_upsample", None)) is not int:
        raise SynthesisError("Installed Breeze codec decoder is incompatible.")
    digest = hashlib.sha256(inspect.getsource(method).encode("utf-8")).hexdigest()
    if digest != QUALIFIED_CHUNKED_DECODE:
        raise SynthesisError("Installed Breeze codec decoder differs from the qualified version.")
    return decoder


def bound_decode(model, decode, mx):
    decoder = decoder_of(model)
    if decode["name"] != "bounded-chunked-v1":
        raise SynthesisError("Unsupported codec decode policy")
    size, context = decode["chunk_frames"], decode["left_context_frames"]

    def chunked_decode(codes, chunk_size=300, left_context_size=25):
        if (chunk_size, left_context_size) != (size, context):
            raise SynthesisError("Codec decode called outside its qualified chunking")
        wavs, start = [], 0
        while start < codes.shape[-1]:
            end = min(start + size, codes.shape[-1])
            overlap = context if start - context > 0 else start
            chunk = decoder(codes[..., start - overlap:end])[..., overlap * decoder.total_upsample:]
            mx.eval(chunk)
            wavs.append(chunk)
            start = end
        return mx.concatenate(wavs, axis=-1)

    decoder.chunked_decode = chunked_decode
    return decoder


def swap_counters():
    try:
        text = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5, check=True).stdout
        usage = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True,
                               timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    page = re.search(r"page size of (\d+) bytes", text)
    values = {key: int(value) for key, value in re.findall(r"^\"?([A-Za-z -]+)\"?:\s+(\d+)\.", text, re.M)}
    used = re.search(r"used = ([0-9.]+)M", usage)
    if "Swapouts" not in values or "Swapins" not in values:
        return None
    size = int(page.group(1)) if page else PAGE_BYTES
    return {"swapouts_bytes": values["Swapouts"] * size, "swapins_bytes": values["Swapins"] * size,
            "swap_used_bytes": int(float(used.group(1)) * 1024 * 1024) if used else None}


def memory_pressure_free_percent():
    try:
        text = subprocess.run(["memory_pressure", "-Q"], capture_output=True, text=True, timeout=5,
                              check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"free percentage:\s*(\d+)%", text)
    return int(match.group(1)) if match else None


class PolicyRenderer:
    def __init__(self, model_dir, reference_audio, reference_text, policy):
        self.policy = checked_policy(policy)
        self.model_dir = model_dir
        self.reference_audio = reference_audio
        self.reference_text = reference_text
        self.precision = None
        self.base = None
        self.model_load_s = 0.0
        self.loads = 0
        self.releases = 0
        self.release_s = 0.0
        self.last_release = None
        self.verification_active = False
        self.reference_positions = None

    def release(self):
        import mlx.core as mx

        started = time.perf_counter()
        mx.synchronize()
        had_model = self.base is not None
        self.base = None
        self.precision = None
        gc.collect()
        mx.clear_cache()
        mx.synchronize()
        elapsed = time.perf_counter() - started
        self.releases += int(had_model)
        self.release_s += elapsed
        self.last_release = {"had_model": had_model, "release_s": elapsed,
                             "active_mlx_bytes": mx.get_active_memory(),
                             "cache_mlx_bytes": mx.get_cache_memory()}
        return dict(self.last_release)

    def begin_verification(self):
        if self.verification_active:
            raise SynthesisError("An exclusive verification window is already active")
        self.release()
        self.verification_active = True

    def end_verification(self):
        if not self.verification_active:
            raise SynthesisError("No exclusive verification window is active")
        self.verification_active = False

    def load(self, precision):
        import mlx.core as mx
        import mlx.nn as nn

        if self.verification_active:
            raise SynthesisError("Cannot load Breeze during an exclusive verification window")
        if precision["name"] not in PRECISIONS:
            raise SynthesisError("Unsupported precision")
        if self.precision == precision["name"]:
            return self.base.model
        started = time.perf_counter()
        self.base = None
        mx.clear_cache()
        mx.set_cache_limit(self.policy["runtime"]["mlx_cache_limit_bytes"])
        base = narrator_mlx.MlxBreezeRenderer(self.model_dir, self.reference_audio, self.reference_text)
        base.load()
        bits = PRECISIONS[precision["name"]]
        if bits is not None:
            narrator_mlx_quantize.quantize_transformers(base.model, nn, mx, *bits)
        bound_decode(base.model, self.policy["decode"], mx)
        mx.eval(base.model.parameters())
        mx.synchronize()
        self.base, self.precision = base, precision["name"]
        self.model_load_s += time.perf_counter() - started
        self.loads += 1
        return base.model

    def prompt_positions(self, model, text):
        """Sequence positions the installed wrapper's prompt takes: the reference text, its codec frames and one end
        frame, and the text to speak. Only shapes are read, so nothing is encoded twice."""
        speaker = "[" + FIXED_OPTIONS["voice"] + "]"
        try:
            if self.reference_positions is None:
                codes = model._encode_reference(str(self.reference_audio))
                self.reference_positions = model._text_ids(speaker + self.reference_text).size + codes.shape[1] + 1
            return self.reference_positions + model._text_ids(speaker + text).size
        except (AttributeError, IndexError):
            raise SynthesisError("Installed Breeze wrapper cannot report its prompt length.") from None

    def attempt(self, text, route):
        import mlx.core as mx

        if not isinstance(text, str) or not text.strip() or len(text) > MAX_SEGMENT_CHARS:
            raise SynthesisError("Invalid narration piece")
        model = self.load(route["precision"])
        options = {**FIXED_OPTIONS, **route["generation"], "seed": route["seed"]}
        limit = self.policy["runtime"].get("max_positions")
        if limit is not None:
            prompt = self.prompt_positions(model, text)
            # As in the official implementation, the sequence ends one position before its limit.
            options["max_tokens"] = min(options["max_tokens"], limit - 1 - prompt)
            if options["max_tokens"] < 1:
                raise SynthesisError("Narration piece leaves no room for speech in the model's sequence")
        swap_before = swap_counters()
        mx.synchronize()
        mx.reset_peak_memory()
        started = time.perf_counter()
        iterator = model.generate(text=text, ref_audio=str(self.reference_audio),
                                  ref_text=self.reference_text, **options)
        try:
            result = next(iterator, None)
            if (result is None or result.sample_rate != 24000 or not result.is_final_chunk
                    or result.is_streaming_chunk or next(iterator, None) is not None):
                raise SynthesisError("Unexpected Breeze MLX generation result")
            raw = narrator_mlx.encode_audio(result.audio)
        finally:
            iterator.close()
        mx.synchronize()
        elapsed = time.perf_counter() - started
        swap_after = swap_counters()
        render = {"render_s": elapsed, "tokens": result.token_count,
                  "token_limited": result.token_count >= options["max_tokens"],
                  "audio_s": audio_info(raw)["frames"] / 24000,
                  "peak_mlx_bytes": mx.get_peak_memory(), "active_mlx_bytes": mx.get_active_memory(),
                  "cache_mlx_bytes": mx.get_cache_memory(),
                  "swapout_delta_bytes": (swap_after["swapouts_bytes"] - swap_before["swapouts_bytes"]
                                          if swap_before and swap_after else None)}
        if limit is not None:
            render.update(prompt_positions=prompt, max_tokens=options["max_tokens"])
        mx.clear_cache()
        return raw, render
