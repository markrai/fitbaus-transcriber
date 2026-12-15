import hashlib
import inspect
import io
import sys
import types
import unittest
import weakref
from unittest.mock import patch
import wave

from transcriber import narrator_mlx, narrator_mlx_runtime as runtime, narrator_policy as policies
from transcriber.narrator_synthesis import SynthesisError


class Seq:
    def __init__(self, values):
        self.values = list(values)
        self.shape = (len(self.values),)

    def __getitem__(self, key):
        if isinstance(key, tuple):
            key = key[-1]
        return Seq(self.values[key])


class UpstreamDecoder:
    total_upsample = 3

    def __call__(self, codes):
        first = codes.values[0]
        return Seq(v * 10 + k + first * 1000 for v in codes.values for k in range(self.total_upsample))

    def chunked_decode(
        self,
        codes,
        chunk_size: int = 300,
        left_context_size: int = 25,
    ):
        wavs = []
        start_index = 0

        while start_index < codes.shape[-1]:
            end_index = min(start_index + chunk_size, codes.shape[-1])
            context_size = (
                left_context_size
                if start_index - left_context_size > 0
                else start_index
            )
            codes_chunk = codes[..., start_index - context_size : end_index]
            wav_chunk = self(codes_chunk)
            wavs.append(wav_chunk[..., context_size * self.total_upsample :])
            start_index = end_index

        return concatenate(wavs, axis=-1)


def concatenate(parts, axis=-1):
    return Seq(v for part in parts for v in part.values)


UPSTREAM = hashlib.sha256(inspect.getsource(UpstreamDecoder.chunked_decode).encode("utf-8")).hexdigest()


def fake_model():
    return types.SimpleNamespace(audio_tokenizer=types.SimpleNamespace(decoder=UpstreamDecoder()))


class BoundedDecodeTests(unittest.TestCase):
    def test_bounded_decode_matches_upstream_chunking_and_evaluates_each_chunk(self):
        policy = policies.registered("mlx-b8d4-pause-v1-r1")
        for length in (1, 25, 26, 299, 300, 301, 600, 1175):
            with self.subTest(length=length):
                expected = UpstreamDecoder().chunked_decode(Seq(range(length))).values
                evaluated = []
                mx = types.SimpleNamespace(eval=evaluated.append, concatenate=concatenate)
                model = fake_model()
                with patch.object(runtime, "QUALIFIED_CHUNKED_DECODE", UPSTREAM):
                    decoder = runtime.bound_decode(model, policy["decode"], mx)
                self.assertEqual(decoder.chunked_decode(Seq(range(length))).values, expected)
                self.assertEqual(len(evaluated), -(-length // 300))
                with self.assertRaises(SynthesisError):
                    decoder.chunked_decode(Seq(range(length)), chunk_size=200)

    def test_unqualified_decoder_source_is_refused(self):
        policy = policies.registered("mlx-b8d4-pause-v1-r1")
        with self.assertRaisesRegex(SynthesisError, "differs from the qualified"):
            runtime.bound_decode(fake_model(), policy["decode"], types.SimpleNamespace())
        with self.assertRaisesRegex(SynthesisError, "incompatible"):
            runtime.decoder_of(types.SimpleNamespace(audio_tokenizer=None))

    def test_decode_component_is_registered_as_implemented(self):
        policy = policies.registered("mlx-b8d4-pause-v1-r1")
        self.assertNotIn("decode:bounded-chunked-v1", policies.missing_components(policy))


class IdentityAndTelemetryTests(unittest.TestCase):
    def test_policy_adapter_identity_binds_model_and_sources(self):
        base = runtime.adapter_identity("a" * 64)
        self.assertEqual(base, runtime.adapter_identity("a" * 64))
        self.assertNotEqual(base, runtime.adapter_identity("b" * 64))
        self.assertNotEqual(base, narrator_mlx.identity("a" * 64))
        digests = runtime.source_digests()
        self.assertEqual(set(digests), set(runtime.SOURCES))
        with patch.object(runtime, "source_digests", return_value={**digests, "narrator_mlx_runtime.py": "0" * 64}):
            self.assertNotEqual(base, runtime.adapter_identity("a" * 64))

    def test_swap_counters_parse_vm_stat(self):
        vm_stat = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
                   "Pages free:                               1000.\n"
                   "Swapins:                                    10.\n"
                   "Swapouts:                                   20.\n")
        outputs = iter([vm_stat, "total = 2048.00M  used = 512.50M  free = 1535.50M  (encrypted)\n"])
        with patch.object(runtime.subprocess, "run",
                          side_effect=lambda *a, **k: types.SimpleNamespace(stdout=next(outputs))):
            self.assertEqual(runtime.swap_counters(), {"swapouts_bytes": 20 * 16384, "swapins_bytes": 10 * 16384,
                                                       "swap_used_bytes": int(512.5 * 1024 * 1024)})
        with patch.object(runtime.subprocess, "run", side_effect=OSError):
            self.assertIsNone(runtime.swap_counters())
            self.assertIsNone(runtime.memory_pressure_free_percent())


class FakeModel:
    def __init__(self, tokens):
        self.tokens = tokens
        self.calls = []

    def generate(self, **options):
        self.calls.append(options)
        yield types.SimpleNamespace(sample_rate=24000, is_final_chunk=True, is_streaming_chunk=False,
                                    token_count=self.tokens, audio=[0.1] * 2400)


class RendererTests(unittest.TestCase):
    def setUp(self):
        core = types.SimpleNamespace(synchronize=lambda: None, reset_peak_memory=lambda: None,
                                     get_peak_memory=lambda: 7, get_active_memory=lambda: 5,
                                     get_cache_memory=lambda: 1, clear_cache=lambda: None,
                                     set_cache_limit=self.limits.append if hasattr(self, "limits") else None,
                                     eval=lambda *a: None)
        self.limits = []
        core.set_cache_limit = self.limits.append
        package = types.ModuleType("mlx")
        package.core = core
        package.nn = types.SimpleNamespace()
        patcher = patch.dict(sys.modules, {"mlx": package, "mlx.core": core, "mlx.nn": package.nn})
        patcher.start()
        self.addCleanup(patcher.stop)

    def renderer(self, tokens):
        policy = policies.registered("mlx-b8d4-pause-v1-r1")
        model = FakeModel(tokens)
        model.parameters = lambda: {}
        base = types.SimpleNamespace(model=model, load=lambda: None)
        quantized = []
        with patch.object(narrator_mlx, "MlxBreezeRenderer", return_value=base), \
                patch.object(runtime.narrator_mlx_quantize, "quantize_transformers",
                             side_effect=lambda m, nn, mx, *bits: quantized.append(bits)), \
                patch.object(runtime, "bound_decode"), \
                patch.object(runtime, "swap_counters", return_value=None), \
                patch.object(runtime.narrator_mlx, "encode_audio", side_effect=lambda audio: self.wav()):
            renderer = runtime.PolicyRenderer("model", "ref.wav", "Reference.", policy)
            route = policies.route(policy, "structured", 1)
            raw, render = renderer.attempt("Index entry. 42.", route)
            renderer.attempt("Again.", route)
            fallback = policies.route(policy, "prose", 3)
            renderer.attempt("Fallback.", fallback)
        return renderer, model, quantized, render, raw

    def wav(self):
        stream = io.BytesIO()
        with wave.open(stream, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(24000)
            audio.writeframes(b"\x01\x00" * 2400)
        return stream.getvalue()

    def test_attempt_uses_route_generation_seed_and_fixed_options(self):
        renderer, model, quantized, render, _ = self.renderer(tokens=100)
        first = model.calls[0]
        self.assertEqual(first["seed"], 1007)
        self.assertEqual(first["temperature"], 0.6)
        self.assertEqual((first["voice"], first["stream"], first["split_pattern"]), ("S0", False, None))
        self.assertEqual(first["ref_text"], "Reference.")
        self.assertEqual(quantized, [(8, 4), (8, 8)])
        self.assertEqual(renderer.loads, 2)
        self.assertEqual(self.limits, [1 << 30, 1 << 30])
        self.assertFalse(render["token_limited"])
        self.assertEqual((render["peak_mlx_bytes"], render["cache_mlx_bytes"]), (7, 1))

    def test_release_discards_cyclic_model_and_blocks_load_until_verification_ends(self):
        policy = policies.registered("mlx-b8d4-pause-v1-r1")
        renderer = runtime.PolicyRenderer("model", "ref.wav", "Reference.", policy)
        model = FakeModel(100)
        model.cycle = lambda owner=model: owner
        reference = weakref.ref(model)
        renderer.base = types.SimpleNamespace(model=model)
        renderer.precision = "b8d4"
        del model
        renderer.begin_verification()
        self.assertTrue(renderer.verification_active)
        self.assertIsNone(renderer.base)
        self.assertIsNone(renderer.precision)
        self.assertIsNone(reference())
        self.assertEqual(renderer.releases, 1)
        self.assertEqual(renderer.last_release["active_mlx_bytes"], 5)
        self.assertEqual(renderer.last_release["cache_mlx_bytes"], 1)
        with self.assertRaisesRegex(SynthesisError, "exclusive verification window"):
            renderer.load(policies.precision("b8d4"))
        with self.assertRaisesRegex(SynthesisError, "already active"):
            renderer.begin_verification()
        renderer.end_verification()
        self.assertFalse(renderer.verification_active)
        self.assertFalse(renderer.release()["had_model"])
        self.assertEqual(renderer.releases, 1)

    def test_release_forces_a_fresh_load_at_the_same_precision(self):
        renderer, _, _, _, _ = self.renderer(tokens=100)
        renderer.begin_verification()
        renderer.end_verification()
        model = FakeModel(100)
        model.parameters = lambda: {}
        base = types.SimpleNamespace(model=model, load=lambda: None)
        with patch.object(narrator_mlx, "MlxBreezeRenderer", return_value=base) as loader, \
                patch.object(runtime.narrator_mlx_quantize, "quantize_transformers"), \
                patch.object(runtime, "bound_decode"):
            self.assertIs(renderer.load(policies.precision("q8")), model)
            self.assertIs(renderer.load(policies.precision("q8")), model)
            loader.assert_called_once()
        self.assertEqual(renderer.loads, 3)

    def test_token_limit_is_reported_not_hidden(self):
        _, _, _, render, _ = self.renderer(tokens=1500)
        self.assertTrue(render["token_limited"])


if __name__ == "__main__":
    unittest.main()
