from pathlib import Path
import tempfile
import sqlite3
from types import SimpleNamespace
import unittest

from transcriber.background import BackgroundStore, HEAVY_MODEL, heavy_profile, profile
from transcriber.contract import AudioIdentity, Cue, MAX_WINDOW_MS, TranscriptWindow
from transcriber.engine import EngineConfig
from transcriber.jobs import JobStore, JobSpec
from transcriber.runner import engine_profile
from transcriber.transcript_retirement import PlanUnavailable, plan_retirement

W = MAX_WINDOW_MS
IDENTITY = AudioIdentity("home", "book", "a" * 64)


class RetirementPlanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = BackgroundStore(Path(tmp.name) / "background")
        self.config = EngineConfig()
        self.manifest = SimpleNamespace(identity=IDENTITY, duration_ms=W + 1000)

    def prepare(self, model, count=2, identity=IDENTITY, config=None, pause=False):
        config = config or self.config
        p = heavy_profile(config) if model == HEAVY_MODEL else profile(model, config)
        job = self.store.submit(identity, model, p, W + 1000)
        for _ in range(count):
            start = job.cursor_ms
            end = min(start + W, job.duration_ms)
            job = self.store.checkpoint(job, TranscriptWindow(identity, start, end, (Cue(start, end, model),)))
        if pause:
            job = self.store.transition(job.id, "paused")
        return job

    def plan(self, **kwargs):
        return plan_retirement(self.store.path, self.manifest, self.config, **kwargs)

    def test_complete_replacement_and_review_only_candidates_without_writes(self):
        heavy = self.prepare(HEAVY_MODEL)
        lower = self.prepare("base", 1, pause=True)
        before = self.store.path.read_bytes()
        result = self.plan()
        self.assertFalse(result["deletion_authorized"])
        self.assertEqual(result["replacement"]["parent_id"], heavy.id)
        self.assertEqual(result["replacement"]["window_count"], 2)
        self.assertEqual(len(result["candidates"]), 1)
        candidate = result["candidates"][0]
        self.assertEqual(candidate["parent_id"], lower.id)
        self.assertEqual(candidate["assessment"], "review_only")
        self.assertEqual(candidate["window_count"], 1)
        self.assertEqual(candidate["dependencies"]["derived_cache_audit"], "not_performed")
        self.assertEqual(result, self.plan())
        self.assertEqual(before, self.store.path.read_bytes())
        self.assertEqual(self.store.get(lower.id), lower)

    def test_partial_or_wrong_revision_and_language_cannot_authorize_retirement(self):
        self.prepare(HEAVY_MODEL, 1)
        self.prepare(HEAVY_MODEL, identity=AudioIdentity("home", "book", "b" * 64))
        self.prepare(HEAVY_MODEL, config=EngineConfig(language="fr"))
        self.prepare("tiny")
        result = self.plan()
        self.assertIsNone(result["replacement"])
        self.assertEqual(len(result["candidates"]), 1)
        self.assertIn("replacement_unverified", result["candidates"][0]["reasons"])

    def test_corrupt_replacement_last_window_blocks_every_candidate(self):
        heavy = self.prepare(HEAVY_MODEL)
        self.prepare("base")
        with self.store.transaction() as db:
            db.execute("UPDATE windows SET result=? WHERE parent_id=? AND start_ms=?",
                       ("{}", heavy.id, W))
        result = self.plan()
        self.assertIsNone(result["replacement"])
        self.assertEqual(result["replacement_error"], "replacement_integrity_failed")
        self.assertEqual(result["candidates"][0]["assessment"], "blocked")

    def test_missing_window_blocks_structurally_completed_replacement(self):
        heavy = self.prepare(HEAVY_MODEL)
        self.prepare("small")
        with self.store.transaction() as db:
            db.execute("DELETE FROM windows WHERE parent_id=? AND start_ms=?", (heavy.id, W))
        result = self.plan()
        self.assertEqual(result["replacement_error"], "replacement_integrity_failed")

    def test_staged_dependencies_and_pending_jobs_are_blocked(self):
        self.prepare(HEAVY_MODEL)
        lower = self.prepare("base")
        pending = self.prepare("tiny", 1)
        with self.store.transaction() as db:
            db.execute("INSERT INTO notation_candidates VALUES(?,?,?,?)", (lower.id, "candidate", b"x", 1))
            db.execute("INSERT INTO visual_candidates VALUES(?,?,?,?)", (lower.id, "candidate", b"x", 1))
        rows = {row["parent_id"]: row for row in self.plan()["candidates"]}
        self.assertIn("staged_artifacts_present", rows[lower.id]["reasons"])
        self.assertTrue(rows[lower.id]["dependencies"]["staged_visual"])
        self.assertTrue(rows[lower.id]["dependencies"]["staged_notation"])
        self.assertIn("active_or_pending", rows[pending.id]["reasons"])

    def test_corrupt_candidate_blocks_only_that_candidate(self):
        self.prepare(HEAVY_MODEL)
        corrupt = self.prepare("tiny")
        other = self.prepare("small")
        with self.store.transaction() as db:
            db.execute("UPDATE windows SET result_bytes=0 WHERE parent_id=?", (corrupt.id,))
        rows = {row["parent_id"]: row for row in self.plan()["candidates"]}
        self.assertIn("candidate_integrity_failed", rows[corrupt.id]["reasons"])
        self.assertEqual(rows[other.id]["assessment"], "review_only")

    def test_budget_exhaustion_and_missing_database_fail_closed(self):
        self.prepare(HEAVY_MODEL)
        with self.assertRaisesRegex(PlanUnavailable, "retirement_validation_budget"):
            self.plan(max_bytes=1)
        missing = self.store.path.parent / "missing.sqlite3"
        with self.assertRaisesRegex(PlanUnavailable, "retirement_storage_unavailable"):
            plan_retirement(missing, self.manifest, self.config)
        self.assertFalse(missing.exists())


    def test_live_inventory_distinguishes_ready_failed_active_and_old_revision(self):
        self.prepare(HEAVY_MODEL)
        root = self.store.path.parent.parent
        live = JobStore(root / "queue")
        p = engine_profile(self.config)
        ready = live.submit(JobSpec(IDENTITY, 0, W, p))
        failed = live.submit(JobSpec(IDENTITY, W, W + 1000, p))
        active = live.submit(JobSpec(IDENTITY, 1000, W, p))
        old = live.submit(JobSpec(AudioIdentity("home", "book", "b" * 64), 0, W, p))
        with live.worker():
            live.claim(ready.spec.id)
            live.complete(ready.spec.id, TranscriptWindow(IDENTITY, 0, W, (Cue(0, 1000, "old"),)))
            live.claim(failed.spec.id)
            live.fail(failed.spec.id, "superior_transcript_available")
        before = live.path.read_bytes()
        report = self.plan(data_dir=root)
        rows = {row["job_id"]: row for row in report["live_jobs"]["candidates"]}
        self.assertEqual(report["live_jobs"]["other_revision_count"], 1)
        self.assertNotIn(old.spec.id, rows)
        self.assertEqual(rows[ready.spec.id]["assessment"], "review_only")
        self.assertEqual(len(rows[ready.spec.id]["window_sha256"]), 64)
        self.assertEqual(rows[failed.spec.id]["assessment"], "review_only")
        self.assertIn("active_or_pending", rows[active.spec.id]["reasons"])
        self.assertIn("no_exact_prepared_window", rows[active.spec.id]["reasons"])
        self.assertEqual(before, live.path.read_bytes())
        self.assertFalse(report["deletion_authorized"])
        self.assertEqual(report["runtime_lifecycle"], "not_observed")

    def test_cache_inventory_preserves_existing_and_does_not_create_missing(self):
        root = self.store.path.parent.parent
        cache = root / "summaries" / "summaries.sqlite3"
        cache.parent.mkdir()
        with sqlite3.connect(cache) as db:
            db.execute("CREATE TABLE summaries (key TEXT PRIMARY KEY)")
            db.execute("INSERT INTO summaries VALUES ('opaque')")
        before = cache.read_bytes()
        report = self.plan(data_dir=root)
        self.assertEqual(report["live_jobs"]["state"], "not_present")
        self.assertEqual(report["derived_caches"]["summaries"]["entry_count"], 1)
        self.assertEqual(report["derived_caches"]["summaries"]["retention"], "preserve")
        self.assertEqual(report["derived_caches"]["summaries"]["scope_attribution"], "not_performed")
        self.assertEqual(report["derived_caches"]["local_notation"]["state"], "not_present")
        self.assertFalse((root / "queue").exists())
        self.assertFalse((root / "local-notation").exists())
        self.assertEqual(before, cache.read_bytes())

    def test_invalid_live_payload_and_missing_replacement_are_blocked(self):
        root = self.store.path.parent.parent
        live = JobStore(root / "queue")
        job = live.submit(JobSpec(IDENTITY, 0, W, engine_profile(self.config)))
        with live.worker():
            live.claim(job.spec.id)
            live.complete(job.spec.id, TranscriptWindow(IDENTITY, 0, W, (Cue(0, 1000, "old"),)))
        with sqlite3.connect(live.path) as db:
            db.execute("UPDATE jobs SET result='{}',result_bytes=2 WHERE id=?", (job.spec.id,))
        row = self.plan(data_dir=root)["live_jobs"]["candidates"][0]
        self.assertIn("replacement_unverified", row["reasons"])
        self.assertIn("candidate_integrity_failed", row["reasons"])
        self.assertEqual(row["assessment"], "blocked")
