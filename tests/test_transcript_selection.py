from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from transcriber.background import BackgroundStore, HEAVY_MODEL, heavy_profile, preferred_profiles, profile
from transcriber.contract import AudioIdentity, Cue, MAX_WINDOW_MS, TranscriptWindow
from transcriber.engine import EngineConfig
from transcriber.jobs import JobSpec, JobStore, QueueError
from transcriber.runner import JobRunner, engine_profile
from transcriber.stem_relevance_retrieval import snapshot
from transcriber.transcript_selection import TranscriptSelection
import time

W = MAX_WINDOW_MS
IDENTITY = AudioIdentity("home", "book", "a" * 64)


class TranscriptSelectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.config = EngineConfig()
        self.store = BackgroundStore(root / "background")
        self.live = JobStore(root / "queue")
        source = SimpleNamespace(manifest=Mock(return_value=SimpleNamespace(identity=IDENTITY, duration_ms=2 * W)))
        self.runner = JobRunner(self.live, source, SimpleNamespace(config=self.config), root, prepared=self.store)
        self.selection = self.runner.selection

    def spec(self, start=0, identity=IDENTITY):
        return JobSpec(identity, start, start + W, engine_profile(self.config))

    def prepare(self, model, *, identity=IDENTITY, config=None, start=0):
        config = config or self.config
        p = heavy_profile(config) if model == HEAVY_MODEL else profile(model, config)
        parent = self.store.submit(identity, model, p, 2 * W, start)
        return self.store.checkpoint(parent, TranscriptWindow(identity, start, start + W,
                                    (Cue(start, start + 1000, model),)))

    def test_rank_and_exact_window_fallback(self):
        spec = self.spec()
        self.assertTrue(self.selection.resolve(spec).current)
        self.assertIsNone(self.selection.resolve(spec).prepared)
        for model, expected in zip(("tiny", "base", "small", HEAVY_MODEL), reversed(preferred_profiles(self.config))):
            self.prepare(model)
            decision = self.selection.resolve(spec)
            self.assertEqual(decision.prepared.spec.profile, expected)
            self.assertFalse(decision.current)
            self.assertTrue(self.selection.resolve(decision.prepared.spec).current)
        self.assertIsNone(self.selection.resolve(self.spec(W)).prepared)
        self.assertTrue(self.selection.resolve(self.spec(W)).current)
        self.assertEqual(self.runner.submit("book", "reader", 0, W).spec.profile, heavy_profile(self.config))
        self.assertEqual(self.runner.submit("book", "reader", W, 2 * W).spec, self.spec(W))

    def test_older_job_is_not_current_after_superior_window_arrives(self):
        self.prepare("base")
        previous = self.selection.resolve(self.spec()).prepared
        self.prepare("small")
        decision = self.selection.resolve(previous.spec)
        self.assertFalse(decision.current)
        with self.assertRaisesRegex(QueueError, "notation_candidate_changed"):
            decision.require_current("notation_candidate_changed")
        self.assertEqual(self.store.get_prepared(previous.spec.id), previous)

    def test_exact_identity_and_configured_language(self):
        self.prepare("small", identity=AudioIdentity("home", "book", "b" * 64))
        self.prepare("small", identity=AudioIdentity("other", "book", "a" * 64))
        self.prepare("small", config=EngineConfig(language="fr"))
        self.assertIsNone(self.selection.resolve(self.spec()).prepared)
        self.prepare("base", start=W)
        self.assertIsNone(self.selection.resolve(self.spec()).prepared)
        self.assertEqual(self.selection.resolve(self.spec(W)).prepared.spec.profile, profile("base", self.config))

    def test_snapshot_and_normal_selection_agree_without_mutating_storage(self):
        self.prepare("small")
        expected = self.selection.resolve(self.spec())
        before = self.store.path.read_bytes()
        with snapshot(self.store, time.monotonic() + 2) as db:
            self.assertEqual(self.selection.resolve(self.spec(), prepared_db=db), expected)
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_prepared_store_attachment_is_dynamic(self):
        self.prepare("base")
        self.runner.prepared = None
        self.assertIsNone(self.runner.selection.resolve(self.spec()).prepared)
        self.runner.prepared = self.store
        self.assertEqual(self.runner.selection.resolve(self.spec()).prepared.spec.profile, profile("base", self.config))

    def test_rejects_invalid_candidate_from_storage(self):
        other = AudioIdentity("home", "other", "a" * 64)
        invalid = SimpleNamespace(state="ready", spec=self.spec(identity=other))
        store = SimpleNamespace(find_prepared=Mock(return_value=invalid))
        with self.assertRaisesRegex(QueueError, "background_storage_error"):
            TranscriptSelection(store, self.config).resolve(self.spec())
