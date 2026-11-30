from dataclasses import replace
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from transcriber.audiobookshelf import SourceError, SourceConfig, parse_manifest
from transcriber.background import BackgroundStore, prepared_id, profile
from transcriber.contract import AudioIdentity, Cue, MAX_WINDOW_MS, TranscriptWindow
from transcriber.engine import EngineConfig
from transcriber.jobs import JobSpec, JobStore, QueueError
from transcriber.notation_scheduler import Demand, NotationScheduler
from transcriber.runner import JobRunner, engine_profile
from transcriber.stem_relevance import BookScope, observe_window
from transcriber.stem_relevance_retrieval import RelevanceRetrieval, RelevanceUnavailable

IDENTITY = AudioIdentity("home", "book", "a" * 64)
W = MAX_WINDOW_MS


class RelevanceRetrievalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.config = EngineConfig(language="en")
        self.manifest = SimpleNamespace(identity=IDENTITY, duration_ms=4 * W, declared_english=True)
        self.source = SimpleNamespace(manifest=Mock(side_effect=self.authorize))
        self.store = JobStore(root / "queue")
        self.prepared = BackgroundStore(root / "background")
        self.runner = JobRunner(self.store, self.source, SimpleNamespace(config=self.config),
                                root, prepared=self.prepared)
        self.scheduler = NotationScheduler(self.runner)
        self.addCleanup(self.scheduler.close)
        self.retrieval = RelevanceRetrieval()

    def authorize(self, item, token):
        if token != "reader":
            raise SourceError("forbidden")
        if item != "book":
            raise SourceError("not_found")
        return self.manifest

    def window(self, start, math=False):
        text = "The narrator walked through the forest and watched the birds. " * 9
        cues = tuple(Cue(start + i * 30000, start + (i + 1) * 30000,
                         "x squared. y cubed. z squared." if math else text)
                     for i in range(10))
        return TranscriptWindow(IDENTITY, start, start + W, cues)

    def live(self, start, math=False):
        spec = JobSpec(IDENTITY, start, start + W, engine_profile(self.config))
        self.store.submit(spec)
        self.store.claim(spec.id)
        return self.store.complete(spec.id, self.window(start, math))

    def evidence(self, job):
        return self.scheduler.evidence(Demand(job.spec, self.manifest.duration_ms, 0, None))

    def seed(self, jobs):
        for job in jobs:
            self.scheduler.relevance_store.put(observe_window(self.evidence(job)))

    def retrieve(self, job, **kwargs):
        return self.retrieval.retrieve(self.runner, self.scheduler, kwargs.pop("token", "reader"),
                                       job.spec.id, kwargs.pop("window_sha256", self.evidence(job).current.sha256),
                                       **kwargs)

    def test_empty_and_positive_evidence_without_rendering(self):
        jobs = [self.live(i * W, math=True) for i in range(4)]
        self.assertEqual(self.retrieve(jobs[0])["classification"], "uncertain")
        self.seed(jobs)
        with patch("transcriber.stem_relevance.recognize_window", side_effect=AssertionError("recognition in HTTP")):
            value = self.retrieve(jobs[0])
        self.assertEqual(value["classification"], "high")
        self.assertEqual(value["observed_windows"], 4)
        self.assertEqual(value["observed_ms"], 4 * W)
        self.assertEqual(value["job_id"], jobs[0].spec.id)
        self.assertNotIn("cues", value)
        self.assertNotIn("annotations", value)

    def test_very_low_requires_declared_english_and_current_coverage(self):
        jobs = [self.live(i * W) for i in range(4)]
        self.seed(jobs)
        result = self.retrieve(jobs[0])
        self.assertEqual(result["classification"], "very_low")
        self.assertEqual(result["negative_eligible_ms"], 4 * W)
        self.manifest.declared_english = False
        self.assertEqual(self.retrieve(jobs[0])["classification"], "uncertain")
        self.manifest.declared_english = True
        with self.store._transaction() as db:
            db.execute("DELETE FROM jobs WHERE id=?", (jobs[3].spec.id,))
        value = self.retrieve(jobs[0])
        self.assertLess(value["observed_ms"], 4 * W)
        self.assertEqual(value["classification"], "uncertain")

    def test_digest_and_neighbor_changes_remove_stale_evidence(self):
        jobs = [self.live(i * W) for i in range(4)]
        self.seed(jobs)
        row = observe_window(self.evidence(jobs[0]))
        self.scheduler.relevance_store.put(replace(row, window_sha256="e" * 64))
        result = self.retrieve(jobs[0])
        self.assertEqual(result["observed_windows"], 3)
        self.assertEqual(result["classification"], "uncertain")
        with self.store._transaction() as db:
            db.execute("DELETE FROM jobs WHERE id=?", (jobs[1].spec.id,))
        self.live(W, math=True)
        result = self.retrieve(jobs[0])
        self.assertLess(result["observed_windows"], 3)
        self.assertEqual(result["classification"], "uncertain")

    def test_prepared_scope_and_superseded_live_anchor(self):
        live = [self.live(i * W, math=True) for i in range(4)]
        self.seed(live)
        parent = self.prepared.submit(IDENTITY, "small", profile("small", self.config), 4 * W)
        for i in range(4):
            parent = self.prepared.checkpoint(parent, self.window(i * W))
        jobs = [self.prepared.get_prepared(prepared_id(parent.id, i * W, (i + 1) * W)) for i in range(4)]
        with self.assertRaisesRegex(QueueError, "notation_candidate_changed"):
            self.retrieve(live[0])
        self.assertEqual(self.retrieve(jobs[0])["classification"], "uncertain")
        self.seed(jobs)
        self.assertEqual(self.retrieve(jobs[0])["classification"], "very_low")
        self.prepared.discard(parent.id)
        with self.assertRaisesRegex(QueueError, "job_not_found"):
            self.retrieval.retrieve(self.runner, self.scheduler, "reader", jobs[0].spec.id, "a" * 64)

    def test_auth_revision_digest_and_reauthorization(self):
        job = self.live(0)
        with self.assertRaisesRegex(SourceError, "forbidden"):
            self.retrieve(job, token="denied")
        with self.assertRaisesRegex(SourceError, "unauthorized"):
            self.retrieve(job, guard=lambda: False)
        with self.assertRaisesRegex(QueueError, "notation_candidate_changed"):
            self.retrieve(job, window_sha256="e" * 64)
        self.source.manifest.side_effect = [self.manifest, SourceError("forbidden")]
        with self.assertRaisesRegex(SourceError, "forbidden"):
            self.retrieve(job)
        self.source.manifest.side_effect = self.authorize
        self.manifest.identity = AudioIdentity("home", "book", "f" * 64)
        with self.assertRaisesRegex(SourceError, "stale_revision"):
            self.retrieve(job)

    def test_budget_exhaustion_does_not_return_negative_classification(self):
        jobs = [self.live(i * W) for i in range(4)]
        self.seed(jobs)
        with patch("transcriber.stem_relevance_retrieval.MAX_VALIDATION_BYTES", 1):
            with self.assertRaisesRegex(RelevanceUnavailable, "relevance_validation_budget"):
                self.retrieve(jobs[0])

    def test_catalog_language_does_not_change_audio_revision_or_wire_schema(self):
        source = SourceConfig("home", "http://localhost:13378")
        payload = {"id": "book", "mediaType": "book", "media": {"tracks": [{
            "ino": "1", "startOffset": 0, "duration": 10,
            "contentUrl": "/api/items/book/file/1",
            "metadata": {"size": 100, "mtimeMs": 1, "ctimeMs": 1}}]}}
        original = parse_manifest(source, "book", payload)
        self.assertFalse(original.declared_english)
        for language in ("English", " en ", "ENG", "French", "", ["English"], None):
            payload["media"]["metadata"] = {"language": language}
            result = parse_manifest(source, "book", payload)
            self.assertEqual(result.to_json(), original.to_json())
            self.assertEqual(result.declared_english, language in ("English", " en ", "ENG"))
