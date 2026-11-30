import hashlib
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from transcriber.audiobookshelf import SourceError
from transcriber.background import BackgroundStore, profile
from transcriber.contract import AudioIdentity, Cue, TranscriptWindow
from transcriber.engine import EngineConfig
from transcriber.jobs import JobSpec, JobStore, QueueError
from transcriber.local_notation_retrieval import LocalNotationRetrieval
from transcriber.notation_scheduler import Demand, NotationScheduler
from transcriber.notation_window import prepare_window
from transcriber.runner import JobRunner, engine_profile
from test_notation_window import RENDERER, image


class LocalNotationRetrievalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.identity = AudioIdentity("home", "book", "a" * 64)
        self.config = EngineConfig()
        self.manifest = SimpleNamespace(identity=self.identity, duration_ms=20000)
        self.source = SimpleNamespace(manifest=Mock(side_effect=self.authorize))
        self.store = JobStore(root / "queue")
        self.prepared = BackgroundStore(root / "background")
        self.runner = JobRunner(self.store, self.source, SimpleNamespace(config=self.config),
                                root, prepared=self.prepared)
        self.scheduler = NotationScheduler(self.runner)
        self.addCleanup(self.scheduler.close)
        self.retrieval = LocalNotationRetrieval(identity=lambda: RENDERER)
        self.job = self.ready(0, 10000, (Cue(2000, 4000, "The square root of 5."),))
        self.evidence = self.scheduler.evidence(Demand(self.job.spec, 20000, 0, None))
        self.offer = Mock()

    def authorize(self, item, token):
        if token != "reader":
            raise SourceError("forbidden")
        if item != "book":
            raise SourceError("not_found")
        return self.manifest

    def ready(self, start, end, cues):
        spec = JobSpec(self.identity, start, end, engine_profile(self.config))
        self.store.submit(spec)
        self.store.claim(spec.id)
        return self.store.complete(spec.id, TranscriptWindow(self.identity, start, end, cues))

    def populate(self, evidence=None):
        return prepare_window(evidence or self.evidence, self.scheduler.cache,
                              render=lambda formulas: {tex: (image(), None) for tex in formulas},
                              identity=lambda: RENDERER)[0]

    def retrieve(self, **kwargs):
        return self.retrieval.retrieve(self.runner, self.scheduler, kwargs.pop("token", "reader"),
                                       kwargs.pop("job_id", self.job.spec.id),
                                       kwargs.pop("window_sha256", self.evidence.current.sha256),
                                       offer=self.offer, **kwargs)

    def test_pending_then_ready_manifest_and_scoped_png(self):
        pending = self.retrieve()
        self.assertEqual(pending["state"], "pending")
        self.assertFalse(pending["available"])
        self.offer.assert_called_once()
        value = self.populate()
        manifest = self.retrieve()
        self.assertEqual(manifest["state"], "local_preview")
        self.assertTrue(manifest["available"])
        self.assertEqual(manifest["job_id"], self.job.spec.id)
        self.assertEqual(manifest["window_sha256"], self.evidence.current.sha256)
        self.assertEqual(manifest["profile"], self.job.spec.profile)
        self.assertEqual(manifest["annotations"][0]["spans"], value["annotations"][0]["spans"])
        self.assertNotIn("payload_base64", manifest["images"][0])
        self.assertNotIn("latex", manifest["annotations"][0])
        key = manifest["candidate_id"]
        png = manifest["images"][0]["png_sha256"]
        self.assertEqual(hashlib.sha256(self.retrieve(candidate_id=key, image_id=png)).hexdigest(), png)
        with self.assertRaisesRegex(QueueError, "notation_not_found"):
            self.retrieve(candidate_id=key, image_id="0" * 64)
        with self.assertRaisesRegex(QueueError, "notation_candidate_changed"):
            self.retrieve(candidate_id="0" * 64, image_id=png)
        self.offer.assert_called_once()

    def test_empty_is_completed_not_pending(self):
        job = self.ready(10000, 20000, ())
        evidence = self.scheduler.evidence(Demand(job.spec, 20000, 0, None))
        self.populate(evidence)
        manifest = self.retrieve(job_id=job.spec.id, window_sha256=evidence.current.sha256)
        self.assertEqual(manifest["state"], "local_preview")
        self.assertFalse(manifest["available"])
        self.assertEqual(manifest["annotations"], [])
        self.offer.assert_not_called()

    def test_revocation_and_wrong_digest_fail_closed(self):
        self.populate()
        with self.assertRaisesRegex(SourceError, "forbidden"):
            self.retrieve(token="denied")
        with self.assertRaisesRegex(SourceError, "unauthorized"):
            self.retrieve(guard=lambda: False)
        with self.assertRaisesRegex(QueueError, "notation_candidate_changed"):
            self.retrieve(window_sha256="0" * 64)
        self.manifest.identity = AudioIdentity("home", "book", "b" * 64)
        with self.assertRaisesRegex(SourceError, "stale_revision"):
            self.retrieve()
        self.offer.assert_not_called()

    def test_neighbor_arrival_invalidates_previous_candidate(self):
        self.populate()
        old = self.retrieve()
        self.ready(10000, 20000, ())
        with self.assertRaisesRegex(QueueError, "notation_candidate_changed"):
            self.retrieve(candidate_id=old["candidate_id"], image_id=old["images"][0]["png_sha256"])
        self.assertEqual(self.retrieve()["state"], "pending")

    def test_preferred_prepared_transcript_rejects_old_live_job(self):
        self.populate()
        self.manifest.duration_ms = 10000
        parent = self.prepared.submit(self.identity, "small", profile("small", self.config), 10000)
        self.prepared.checkpoint(parent, TranscriptWindow(self.identity, 0, 10000, ()))
        with self.assertRaisesRegex(QueueError, "notation_candidate_changed"):
            self.retrieve()

    def test_revision_changes_during_reauthorization(self):
        self.populate()
        self.source.manifest.side_effect = [
            self.manifest,
            SimpleNamespace(identity=AudioIdentity("home", "book", "b" * 64), duration_ms=20000),
        ]
        with self.assertRaisesRegex(SourceError, "stale_revision"):
            self.retrieve()
