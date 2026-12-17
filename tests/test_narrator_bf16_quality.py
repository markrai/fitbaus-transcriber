import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from tests import test_narrator_note_policy as notes
from tests.test_narrator_contract import PACKAGE, build
from tests.test_narrator_n5 import CATALOGUE, FakeRenderer, book, fixture_context, wav
from tests.test_narrator_risk_v3 import ProbeVerifier
from transcriber import narrator_contract as contracts, narrator_jobs as jobs, narrator_mlx
from transcriber import narrator_mlx_runtime as runtime, narrator_n5, narrator_policy as policies
from transcriber.narrator_qualification import sha
from transcriber.narrator_synthesis import PLANNER_V2, SynthesisError
from transcriber.workbench import narrator_routes


KEY, NOTES_KEY = "mlx-bf16-spoken-v3-r1", "mlx-bf16-spoken-notes-v3-r1"
OFFICIAL = {"temperature": 0.9, "top_k": 50, "top_p": 1.0, "repetition_penalty": 1.1, "max_tokens": 1500, "cfg_scale": 1.0}


class QualityPolicyTests(unittest.TestCase):
    def test_both_profiles_use_bf16_and_the_official_sampling_for_every_class(self):
        for key, presentation in ((KEY, "spoken-v3"), (NOTES_KEY, "spoken-notes-v3")):
            policy = policies.require_runnable(policies.registered(key))
            self.assertEqual(policy["precision"], {"name": "bf16", "scope": "transformer-linear-v1"})
            self.assertEqual(policy["generation"], {"prose": OFFICIAL, "structured": OFFICIAL})
            self.assertEqual(policy["presentation"], {"name": presentation})
            self.assertEqual(policy["fallback"], {"name": "review-only-v1"})
            self.assertEqual(policy["runtime"]["max_positions"], 2048)

    def test_no_attempt_or_regeneration_round_can_reach_a_quantized_model(self):
        policy = policies.registered(KEY)
        for content_class in policies.CONTENT_CLASSES:
            rounds = policies.MAX_REGENERATION_ROUNDS
            routes = [policies.route(policy, content_class, n, rounds) for n in range(3 * (rounds + 1))]
            self.assertEqual({row["precision"]["name"] for row in routes}, {"bf16"})
            self.assertEqual({row["route"] for row in routes}, {"primary"})
            self.assertEqual([row["seed"] for row in routes[:3]], [7, 1007, 2007])
            self.assertEqual(len({row["seed"] for row in routes}), len(routes))
            self.assertIsNone(policies.route(policy, content_class, len(routes), rounds))

    def test_historical_policies_keep_their_settings(self):
        for key in policies.REGISTRY:
            if key not in (KEY, NOTES_KEY, "mlx-bf16-spoken-v4-r1", "mlx-bf16-spoken-notes-v4-r1"):
                policy = policies.registered(key)
                self.assertEqual(policy["generation"]["structured"]["temperature"], 0.6, key)
                self.assertNotIn("max_positions", policy["runtime"])

    def test_an_invalid_sequence_limit_is_refused(self):
        for value in (0, 2049, None, True, 2048.0):
            policy = policies.registered(KEY)
            policy["runtime"]["max_positions"] = value
            with self.assertRaises(SynthesisError):
                policies.checked_policy(policy)

    def test_the_workbench_accepts_each_profile_only_with_its_planner(self):
        for key, planner, other in ((KEY, "sentence-chunks-v2", "sentence-notes-v1"),
                                    (NOTES_KEY, "sentence-notes-v1", "sentence-chunks-v2")):
            settings = {"policy": key, "verifier_python": "/opt/verify/bin/python", "planner": planner}
            narrator_routes.checked_policy_settings(settings)
            with self.assertRaises(ValueError):
                narrator_routes.checked_policy_settings({**settings, "planner": other})


class Codes:
    def __init__(self, *shape):
        self.shape = shape
        self.size = shape[-1]


class FakeModel:
    """Counts one text position per character, so the arithmetic is visible."""
    def __init__(self, frames):
        self.frames, self.calls, self.encoded = frames, [], 0

    def parameters(self):
        return {}

    def _text_ids(self, text):
        return Codes(len(text))

    def _encode_reference(self, path):
        self.encoded += 1
        return Codes(1, 699, 16)

    def generate(self, **options):
        self.calls.append(options)
        yield types.SimpleNamespace(sample_rate=24000, is_final_chunk=True, is_streaming_chunk=False,
                                    token_count=min(self.frames, options["max_tokens"]), audio=[0.1] * 2400)


class SequenceLimitTests(unittest.TestCase):
    def setUp(self):
        core = types.SimpleNamespace(synchronize=lambda: None, reset_peak_memory=lambda: None, eval=lambda *a: None,
                                     get_peak_memory=lambda: 7, get_active_memory=lambda: 5, get_cache_memory=lambda: 1,
                                     clear_cache=lambda: None, set_cache_limit=lambda limit: None)
        package = types.ModuleType("mlx")
        package.core, package.nn = core, types.SimpleNamespace()
        patcher = patch.dict(sys.modules, {"mlx": package, "mlx.core": core, "mlx.nn": package.nn})
        patcher.start()
        self.addCleanup(patcher.stop)

    def attempts(self, key, frames, *texts, reference="r" * 160):
        policy = policies.registered(key)
        model = FakeModel(frames)
        renderer = runtime.PolicyRenderer("model", "ref.wav", reference, policy)
        with patch.object(narrator_mlx, "MlxBreezeRenderer",
                          return_value=types.SimpleNamespace(model=model, load=lambda: None)), \
                patch.object(runtime.narrator_mlx_quantize, "quantize_transformers") as quantize, \
                patch.object(runtime, "bound_decode"), patch.object(runtime, "swap_counters", return_value=None), \
                patch.object(runtime.narrator_mlx, "encode_audio", side_effect=lambda audio: wav(0.1)):
            rows = [renderer.attempt(text, policies.route(policy, "prose", 0))[1] for text in texts]
        return rows, model, quantize

    def test_output_is_limited_to_what_the_prompt_leaves(self):
        rows, model, quantize = self.attempts(KEY, 5000, "x" * 196, "x" * 100)
        # 4 + 160 reference characters, 699 codec frames, one end frame, then 4 + the text.
        self.assertEqual([row["prompt_positions"] for row in rows], [1064, 968])
        self.assertEqual([row["max_tokens"] for row in rows], [983, 1079])
        self.assertEqual([call["max_tokens"] for call in model.calls], [983, 1079])
        self.assertTrue(all(row["token_limited"] for row in rows))
        self.assertEqual(model.encoded, 1)
        quantize.assert_not_called()

    def test_a_normal_piece_is_not_limited(self):
        rows, _, _ = self.attempts(KEY, 750, "x" * 200)
        self.assertFalse(rows[0]["token_limited"])

    def test_the_policy_limit_still_applies_when_the_prompt_is_short(self):
        with patch.object(FakeModel, "_encode_reference", return_value=Codes(1, 10, 16)):
            rows, _, _ = self.attempts(KEY, 10, "x", reference="r")
        self.assertEqual(rows[0]["max_tokens"], 1500)

    def test_a_prompt_that_fills_the_sequence_is_refused_before_rendering(self):
        with self.assertRaisesRegex(SynthesisError, "no room"):
            self.attempts(KEY, 10, "x" * 200, reference="r" * 1200)

    def test_an_unknown_wrapper_is_refused(self):
        with patch.object(FakeModel, "_encode_reference", side_effect=AttributeError):
            with self.assertRaisesRegex(SynthesisError, "prompt length"):
                self.attempts(KEY, 10, "x")

    def test_earlier_policies_render_exactly_as_before(self):
        rows, model, _ = self.attempts("mlx-bf16-pause-v1-r1", 10, "x" * 700)
        self.assertEqual(model.calls[0]["max_tokens"], 1500)
        self.assertEqual(model.encoded, 0)
        self.assertFalse({"prompt_positions", "max_tokens"} & set(rows[0]))


class QualityRunTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.policy = policies.registered(KEY)
        self.contract = build(PACKAGE, schema=contracts.CONTENT_SCHEMA)

    def run_job(self, plan, change=lambda text, attempt: text):
        renderer = FakeRenderer()
        original = renderer.attempt

        def attempt(spoken, route):
            raw, render = original(spoken, route)
            renderer.transcripts[sha(raw)] = change(spoken, route["attempt"])
            return raw, render
        renderer.attempt = attempt
        identity = contracts.identity(self.contract)
        result = narrator_n5.run_policy_job(
            self.root, plan, "c" * 64, identity, self.policy, renderer, ProbeVerifier(renderer), max_new=8,
            context=fixture_context(adapter=identity), contract=self.contract)
        return result, renderer

    def test_retries_stay_on_bf16_and_end_in_review(self):
        plan = book(["The keeper gave full submission (islam) and climbed the old stair before the storm."], PLANNER_V2)
        result, renderer = self.run_job(plan, lambda text, attempt: text.replace("old ", ""))
        self.assertEqual(result["state"], "needs_review")
        self.assertEqual([call[1:] for call in renderer.calls],
                         [("primary", "bf16", seed, 0.9) for seed in (7, 1007, 2007)])
        self.assertIn("submission, islam, and", renderer.calls[0][0])
        again, renderer = self.run_job(plan)
        self.assertEqual((again["state"], renderer.calls), ("needs_review", []))

    def test_structured_text_uses_the_official_temperature(self):
        _, renderer = self.run_job(book([CATALOGUE], PLANNER_V2))
        self.assertEqual({call[4] for call in renderer.calls}, {0.9})

    def test_saved_edits_are_checked_when_a_checkpoint_is_read(self):
        plan = book(["He gave full submission (islam) to the one who asked him."], PLANNER_V2)
        result, _ = self.run_job(plan)
        self.assertEqual(result["state"], "research_complete")
        directory = self.root / jobs.STORE / result["job_id"]
        job = jobs.sealed_job(json.loads((directory / "job.json").read_bytes()))
        jobs.verified_segment(directory, job, plan["segments"][0])
        path = next(directory.glob("000000.l*.json"))
        record = json.loads(path.read_bytes())
        edits = record["verification"]["presentation"]["edits"]
        self.assertEqual([row["rule"] for row in edits], ["literary-parenthesis"] * 2)
        edits[0]["spoken"] = " "
        path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(SynthesisError, "spoken-text evidence"):
            jobs.verified_segment(directory, job, plan["segments"][0])


class QualityNoteTests(notes.NoteSynthesisTests):
    """Every note-aware synthesis rule also holds for the BF16 note-aware presentation."""
    def setUp(self):
        super().setUp()
        self.policy = policies.registered(NOTES_KEY)

    def run_job(self, renderer, plan=None, **kwargs):
        return narrator_n5.run_policy_job(
            self.root, self.plan if plan is None else plan, "c" * 64, "d" * 64, self.policy, renderer,
            ProbeVerifier(renderer), max_new=64, context=fixture_context(), **kwargs)


if __name__ == "__main__":
    unittest.main()
