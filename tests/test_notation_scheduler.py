from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from transcriber.background import BackgroundStore, prepared_id
from transcriber.contract import AudioIdentity, Cue, TranscriptWindow
from transcriber.dispatcher import Dispatcher
from transcriber.jobs import Job, JobSpec, JobStore, QueueError
from transcriber.notation_scheduler import (NotationScheduler, MAX_PENDING, MAX_RECENT,
                                             LEASE_SECONDS, SUCCESS_COOLDOWN, FAILURE_COOLDOWN)
from transcriber.runner import JobRunner
from transcriber.engine import EngineConfig

IDENTITY = AudioIdentity("library", "book", "a" * 64)


class NotationSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.store = JobStore(self.directory / "queue")
        self.prepared = BackgroundStore(self.directory / "background")
        self.runner = JobRunner(self.store, None, SimpleNamespace(config=EngineConfig()),
                                self.directory, prepared=self.prepared)
        self.now = 10
        self.prepare = Mock(return_value=({"summary": {"withheld_reasons": {}}}, False))
        self.scheduler = NotationScheduler(self.runner, clock=lambda: self.now, prepare=self.prepare)
        self.addCleanup(self.scheduler.close)

    def ready(self, start, end, profile="tiny:test", identity=IDENTITY):
        spec = JobSpec(identity, start, end, profile)
        self.store.submit(spec)
        self.store.claim(spec.id)
        return self.store.complete(spec.id, TranscriptWindow(identity, start, end,
                                                              (Cue(start, end, "x squared."),)))

    def test_live_neighbors_exact_profile_revision_and_unambiguous(self):
        left = self.ready(0, 1000)
        current = self.ready(1000, 2000)
        right = self.ready(2000, 3000)
        self.ready(2000, 3000, "base:test")
        self.ready(2000, 3000, identity=AudioIdentity("library", "book", "b" * 64))
        self.assertTrue(self.scheduler.offer(current, 4000))
        work = self.scheduler.take()
        evidence = self.scheduler.evidence(work[0])
        self.assertEqual(evidence.preceding.spec, left.spec)
        self.assertEqual(evidence.following.spec, right.spec)
        self.ready(2000, 4000)
        self.assertIsNone(self.scheduler.evidence(work[0]).following)

    def test_prepared_neighbors_same_parent_only(self):
        parent = self.prepared.submit(IDENTITY, "small", "small:test", 600000)
        parent = self.prepared.checkpoint(parent, TranscriptWindow(IDENTITY, 0, 300000, ()))
        parent = self.prepared.checkpoint(parent, TranscriptWindow(IDENTITY, 300000, 600000, ()))
        other = self.prepared.submit(IDENTITY, "small", "small:test", 600000, start=300000)
        self.prepared.checkpoint(other, TranscriptWindow(IDENTITY, 300000, 600000, ()))
        first = self.prepared.get_prepared(prepared_id(parent.id, 0, 300000))
        self.assertTrue(self.scheduler.offer(first, 600000))
        demand, _ = self.scheduler.take()
        evidence = self.scheduler.evidence(demand)
        self.assertEqual(evidence.current.spec, first.spec)
        self.assertEqual(evidence.following.spec.parent_id, parent.id)
        self.assertIsNone(evidence.preceding)

    def test_demand_coalescing_bounds_and_expiry(self):
        jobs = [Job(JobSpec(IDENTITY, i * 1000, (i + 1) * 1000, "tiny:test"),
                    "ready", 0, None, None) for i in range(MAX_PENDING + 3)]
        for job in jobs:
            self.assertTrue(self.scheduler.offer(job, 600000))
        self.assertEqual(len(self.scheduler.pending), MAX_PENDING)
        self.assertNotIn(jobs[0].spec.id, self.scheduler.pending)
        self.scheduler.offer(jobs[-1], 600000)
        self.assertEqual(len(self.scheduler.pending), MAX_PENDING)
        self.now += LEASE_SECONDS
        self.assertIsNone(self.scheduler.take())

    def test_shared_worker_lock_and_cooldowns(self):
        job = self.ready(0, 1000)
        def prepare(evidence, cache, control, fd, **kwargs):
            self.assertEqual(evidence.current.spec, job.spec)
            with self.assertRaisesRegex(QueueError, "worker_busy"):
                with self.store.worker():
                    pass
            return {"summary": {"withheld_reasons": {}}}, False
        self.prepare.side_effect = prepare
        self.assertTrue(self.scheduler.offer(job, 1000))
        self.scheduler.step(self.scheduler.take())
        self.prepare.assert_called_once()
        self.assertFalse(self.scheduler.offer(job, 1000))
        self.now += SUCCESS_COOLDOWN
        self.assertTrue(self.scheduler.offer(job, 1000))
        self.prepare.side_effect = RuntimeError("unavailable")
        self.scheduler.step(self.scheduler.take())
        self.now += FAILURE_COOLDOWN - 1
        self.assertFalse(self.scheduler.offer(job, 1000))
        self.now += 1
        self.assertTrue(self.scheduler.offer(job, 1000))

    def test_revocation_and_shutdown_cancel_without_retry(self):
        allowed = [True]
        guard = lambda: allowed[0]
        first = self.ready(0, 1000)
        second = self.ready(1000, 2000)
        self.scheduler.offer(first, 2000, guard)
        self.scheduler.offer(second, 2000, guard)
        work = self.scheduler.take()
        allowed[0] = False
        self.scheduler.revoke_paired()
        self.assertTrue(work[1].cancelled())
        self.scheduler.step(work)
        self.prepare.assert_not_called()
        self.assertIsNone(self.scheduler.take())
        self.assertFalse(self.scheduler.offer(first, 2000, guard))
        self.now += FAILURE_COOLDOWN
        self.scheduler.offer(first, 2000)
        work = self.scheduler.take()
        self.scheduler.close()
        self.assertTrue(work[1].cancelled())
        self.scheduler.step(work)
        self.assertIsNone(self.scheduler.take())

    def test_preemption_requeues_within_original_lease(self):
        job = self.ready(0, 1000)
        self.scheduler.offer(job, 1000)
        work = self.scheduler.take()
        self.scheduler.preempt()
        self.scheduler.step(work)
        self.prepare.assert_not_called()
        retry = self.scheduler.take()
        self.assertEqual(retry[0], work[0])
        self.assertFalse(retry[1].cancelled())

    def test_dispatcher_prioritizes_foreground_and_preempts_notation(self):
        job = self.ready(0, 1000)
        live = self.store.submit(JobSpec(IDENTITY, 1000, 2000, "tiny:test"))
        entered = threading.Event()
        cancelled = threading.Event()
        foreground = threading.Event()
        order = []
        def prepare(evidence, cache, control, fd, **kwargs):
            if entered.is_set():
                return {"summary": {"withheld_reasons": {}}}, False
            order.append("notation")
            entered.set()
            deadline = time.monotonic() + 3
            while not control.cancelled() and time.monotonic() < deadline:
                time.sleep(0.01)
            if control.cancelled():
                cancelled.set()
                raise InterruptedError()
            raise RuntimeError("test timeout")
        def run(job_id, token, control):
            order.append("live")
            foreground.set()
        self.prepare.side_effect = prepare
        self.runner.run = run
        dispatcher = Dispatcher(self.runner, 8, notation=self.scheduler)
        self.addCleanup(dispatcher.close)
        dispatcher.offer_notation(job, 2000)
        self.assertTrue(entered.wait(3))
        dispatcher.schedule(live, "source-token")
        self.assertTrue(cancelled.wait(3))
        self.assertTrue(foreground.wait(3))
        self.assertEqual(order[:2], ["notation", "live"])
