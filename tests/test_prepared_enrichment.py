from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from transcriber.audiobookshelf import SourceError
from transcriber.background import BackgroundStore, heavy_profile, profile
from transcriber.contract import AudioIdentity, Cue, TranscriptWindow
from transcriber.engine import EngineConfig
from transcriber.enrichment.prepared import prepare_from_retained, retained_transcript
from transcriber.jobs import QueueError


IDENTITY = AudioIdentity("library", "book", "a" * 64)


class PreparedEnrichmentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = BackgroundStore(self.root / "background")
        self.config = EngineConfig()
        self.library = Mock()
        self.library.source.config.source_id = IDENTITY.source_id
        self.library.source.manifest.return_value = SimpleNamespace(identity=IDENTITY, duration_ms=300001)
        self.library.authorized.side_effect = lambda action: action("source-token")

    def complete(self, model):
        selected = heavy_profile(self.config) if model == "large-v3" else profile(model, self.config)
        job = self.store.submit(IDENTITY, model, selected, 300001)
        for start, end in ((0, 300000), (300000, 300001)):
            job = self.store.checkpoint(job, TranscriptWindow(IDENTITY, start, end, (Cue(start, end, "narration"),)))
        return job

    def test_same_bounded_enrichment_input_for_cpu_and_imported_gpu(self):
        for model in ("tiny", "base", "small", "large-v3"):
            with self.subTest(model=model):
                job = self.complete(model)
                before = self.store.path.read_bytes()
                restored, windows = retained_transcript(self.store.path, job.id, self.config)
                self.assertEqual(restored, job)
                self.assertEqual([window["coverage"]["start_ms"] for window in windows], [0, 300000])
                def inspect(item, file_id, callback):
                    self.assertEqual((item, file_id), ("book", "ebook"))
                    return {"item_id": item, "file_id": file_id, **callback("fixture")}
                self.library.inspect_companion.side_effect = inspect
                with patch("transcriber.enrichment.prepared.collect_timing", side_effect=lambda stream, rows: {
                    "captured": tuple(rows)
                }), patch("transcriber.enrichment.prepared.prepare_artifact", return_value={"artifact_id": "fixture"}) as store:
                    self.assertEqual(prepare_from_retained(self.store.path, job.id, self.config,
                                                           self.library, "ebook", self.root), {"artifact_id": "fixture"})
                    result = store.call_args.args[1]
                    self.assertEqual(result["captured"], windows)
                    self.assertEqual(result["profile"], job.profile)
                    self.assertEqual(result["audio_revision"], IDENTITY.audio_revision)
                self.assertEqual(self.store.path.read_bytes(), before)

    def test_partial_missing_and_corrupt_windows_fail_closed(self):
        job = self.store.submit(IDENTITY, "tiny", profile("tiny", self.config), 300001)
        with self.assertRaisesRegex(QueueError, "complete_transcript_required"):
            retained_transcript(self.store.path, job.id, self.config)
        job = self.complete("tiny")
        with self.store.transaction() as db:
            db.execute("UPDATE windows SET result_bytes=result_bytes+1 WHERE parent_id=?", (job.id,))
        with self.assertRaisesRegex(QueueError, "background_storage_error"):
            retained_transcript(self.store.path, job.id, self.config)
        with self.store.transaction() as db:
            db.execute("UPDATE windows SET result_bytes=result_bytes-1 WHERE parent_id=?", (job.id,))
            db.execute("DELETE FROM windows WHERE parent_id=? AND start_ms=300000", (job.id,))
        with self.assertRaisesRegex(QueueError, "complete_transcript_required"):
            retained_transcript(self.store.path, job.id, self.config)

    def test_source_revision_and_profile_rechecked(self):
        job = self.complete("tiny")
        with self.assertRaisesRegex(QueueError, "profile_changed"):
            retained_transcript(self.store.path, job.id, EngineConfig(language="en"))
        self.library.source.manifest.side_effect = [
            SimpleNamespace(identity=IDENTITY, duration_ms=300001),
            SimpleNamespace(identity=AudioIdentity("library", "book", "b" * 64), duration_ms=300001),
        ]
        self.library.inspect_companion.return_value = {"item_id": "book", "file_id": "ebook"}
        with patch("transcriber.enrichment.prepared.prepare_artifact") as store:
            with self.assertRaisesRegex(SourceError, "stale_revision"):
                prepare_from_retained(self.store.path, job.id, self.config, self.library, "ebook", self.root)
            store.assert_not_called()

    def test_changed_retained_windows_not_saved(self):
        job = self.complete("small")
        def inspect(*args):
            with self.store.transaction() as db:
                db.execute("DELETE FROM windows WHERE parent_id=?", (job.id,))
            return {"item_id": "book", "file_id": "ebook"}
        self.library.inspect_companion.side_effect = inspect
        with patch("transcriber.enrichment.prepared.prepare_artifact") as store:
            with self.assertRaisesRegex(QueueError, "complete_transcript_required"):
                prepare_from_retained(self.store.path, job.id, self.config, self.library, "ebook", self.root)
            store.assert_not_called()
