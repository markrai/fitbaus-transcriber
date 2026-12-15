import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.test_narrator_contract import PACKAGE, VERIFIER, build
from tests.test_narrator_n5 import book, fixture_context, wav
from transcriber import narrator_contract, narrator_jobs as jobs, narrator_policy as policies
from transcriber import narrator_presentation as presentation, narrator_provenance as provenance
from transcriber import narrator_staging as staging, narrator_verifier
from transcriber.narrator_synthesis import SynthesisError, audio_info, canonical


class StagedAttemptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.plan = book(["The tide rose above the harbour wall."] * 18)
        self.policy = policies.registered("mlx-b8d4-pause-v1-r1")
        self.contract = build(PACKAGE)
        self.adapter = narrator_contract.identity(self.contract)
        self.context = fixture_context(adapter=self.adapter, model=self.contract["synthesis"]["model_sha256"])
        self.context["verifier"] = copy.deepcopy(VERIFIER)
        self.raw = wav(seconds=3.0)
        self.render = {"render_s": 1.5, "tokens": 10, "token_limited": False,
                       "audio_s": audio_info(self.raw)["frames"] / 24000,
                       "peak_mlx_bytes": 10, "active_mlx_bytes": 5,
                       "cache_mlx_bytes": 2, "swapout_delta_bytes": 0}

    def open(self):
        return jobs.open_policy_job(self.root, self.plan, "c" * 64, self.adapter, self.policy,
                                    contract=self.contract)

    def store(self, directory, job, context=None):
        return staging.StagedAttempts(directory, job, self.plan, self.policy,
                                      self.context if context is None else context)

    def layout(self, index):
        return presentation.layout_segment(self.plan["segments"][index], self.policy)

    def put(self, store, index=0, attempt=0):
        layout = self.layout(index)
        route = policies.route(self.policy, layout["pieces"][0]["content_class"], attempt)
        return store.put(index, layout, 0, route, self.raw, self.render)

    def commit(self, store, record, *, original_context=True, passed=True):
        segment = self.plan["segments"][record["segment_index"]]
        raw, render = self.raw, record["render"]
        layout, piece, route = record["layout"], record["piece"], record["route"]
        text = segment["text"]
        transcript = text if passed else ""
        verdict = narrator_verifier.verdict(self.policy, route["content_class"], text, transcript, raw, render)
        self.assertEqual(verdict["passed"], passed)
        context = record["context"] if original_context else store.context
        evidence = provenance.attempt(context, store.job, self.plan, self.policy, segment, layout, piece,
                                      route, raw, verdict)
        verified = jobs.attempt_record(store.job, segment, layout, piece, route, raw, render, verdict, evidence)
        jobs.write_attempt(store.directory, verified, raw)
        return verified

    def test_restart_retains_bytes_and_original_provenance_without_counting_progress(self):
        with self.open() as (directory, job):
            store = self.store(directory, job)
            record = self.put(store)
            original = store.path(record).read_bytes()
            self.assertEqual(store.read(store.path(record)), (record, self.raw))
            self.assertEqual(store.inventory(), ([record], len(original)))
            self.assertEqual(self.put(store), record)
            self.assertEqual(jobs.job_state(directory, job, self.plan)["accepted"], [])
            self.assertEqual(jobs.piece_attempts(directory, job, self.plan["segments"][0], self.layout(0), 0, 10), [])
        new_context = copy.deepcopy(self.context)
        new_context["implementation"]["commit"] = "f" * 40
        new_context["implementation"]["commit_state"] = "clean"
        with self.open() as (directory, job):
            store = self.store(directory, job, new_context)
            self.assertEqual(store.read(store.path(record)), (record, self.raw))
            self.assertEqual(store.path(record).read_bytes(), original)
            with self.assertRaisesRegex(SynthesisError, "without committed verification"):
                store.retire_committed(record)
            self.commit(store, record)
        with self.open() as (directory, job):
            store = self.store(directory, job, new_context)
            store.retire_committed(record)
            self.assertEqual(store.inventory(), ([], 0))
            self.assertEqual(len(jobs.piece_attempts(directory, job, self.plan["segments"][0],
                                                     self.layout(0), 0, 10)), 1)
            self.assertEqual(jobs.job_state(directory, job, self.plan)["accepted"], [])

    def test_rejected_verification_can_retire_and_stage_next_retry(self):
        with self.open() as (directory, job):
            store = self.store(directory, job)
            record = self.put(store)
            self.commit(store, record, passed=False)
            store.retire_committed(record)
            retry = self.put(store, attempt=1)
            self.assertEqual(retry["route"]["seed"], 1007)
            self.assertEqual(retry["route"]["attempt"], 1)

    def test_retirement_refuses_replaced_render_provenance(self):
        with self.open() as (directory, job):
            store = self.store(directory, job)
            record = self.put(store)
            changed = copy.deepcopy(self.context)
            changed["implementation"]["commit"] = "f" * 40
            changed["implementation"]["commit_state"] = "clean"
            other = self.store(directory, job, changed)
            self.commit(other, record, original_context=False)
            with self.assertRaisesRegex(SynthesisError, "disagrees with staged"):
                other.retire_committed(record)
            self.assertTrue(other.path(record).is_file())

    def test_changed_audio_route_and_context_fail_closed(self):
        with self.open() as (directory, job):
            store = self.store(directory, job)
            layout = self.layout(0)
            route = policies.route(self.policy, "prose", 0)
            with self.assertRaisesRegex(SynthesisError, "retry route"):
                store.put(0, layout, 0, {**route, "seed": 88}, self.raw, self.render)
            with self.assertRaisesRegex(SynthesisError, "render measurements"):
                store.put(0, layout, 0, route, self.raw, {**self.render, "audio_s": 99})
            with self.assertRaisesRegex(SynthesisError, "next unverified retry"):
                self.put(store, attempt=1)
            record = self.put(store)
            path = store.path(record)
            original = path.read_bytes()
            path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            with self.assertRaises(SynthesisError):
                store.inventory()
            path.write_bytes(original)
            changed = copy.deepcopy(record)
            changed["route"]["seed"] = 88
            path.write_bytes(canonical(changed) + b"\n" + self.raw)
            with self.assertRaises(SynthesisError):
                store.inventory()
            path.write_bytes(original)
            with self.assertRaisesRegex(SynthesisError, "sealed contract"):
                self.store(directory, job, {**self.context, "model_sha256": "a" * 64})

    def test_budget_limits_and_one_outstanding_attempt_per_segment(self):
        with self.open() as (directory, job):
            store = self.store(directory, job)
            record = self.put(store)
            original = store.path(record).read_bytes()
            with self.assertRaisesRegex(SynthesisError, "existing staged attempt"):
                self.put(store, attempt=1)
            with patch.object(staging, "MAX_STAGED_BYTES", len(original)):
                with self.assertRaisesRegex(SynthesisError, "budget exhausted"):
                    self.put(store, index=1)
            with patch.object(staging, "MAX_STAGED_ATTEMPTS", 1):
                with self.assertRaisesRegex(SynthesisError, "budget exhausted"):
                    self.put(store, index=1)
            self.assertEqual(store.path(record).read_bytes(), original)
            self.assertEqual(len(store.inventory()[0]), 1)

    def test_interrupted_publication_and_temporary_recovery(self):
        with self.open() as (directory, job):
            store = self.store(directory, job)
            with patch.object(staging.os, "replace", side_effect=OSError("interrupted")):
                with self.assertRaises(OSError):
                    self.put(store)
            self.assertEqual(store.inventory(), ([], 0))
            record = self.put(store)
            temp = directory / ".unverified-tmp-abc12345"
            temp.write_bytes(b"partial")
            unrelated = directory / ".partial-unrelated"
            unrelated.write_bytes(b"unrelated")
            with self.assertRaisesRegex(SynthesisError, "Recover unverified temporary"):
                store.inventory()
            self.assertEqual(store.recover_temporary(), 1)
            self.assertFalse(temp.exists())
            self.assertEqual(unrelated.read_bytes(), b"unrelated")
            self.assertEqual(store.read(store.path(record)), (record, self.raw))

    def test_unsafe_stage_storage_refused(self):
        with self.open() as (directory, job):
            store = self.store(directory, job)
            path = directory / ".unverified-unexpected"
            path.mkdir()
            with self.assertRaises(SynthesisError):
                store.inventory()
            self.assertTrue(path.is_dir())


if __name__ == "__main__":
    unittest.main()
