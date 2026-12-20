import os
from pathlib import Path
import types
import unittest
from unittest.mock import patch

from tests import test_narrator_preview as fixtures
from transcriber import narrator_jobs as jobs
from transcriber.narrator_synthesis import SynthesisError, seal, atomic_bytes, canonical
from transcriber.narrator_qualification import sha
from transcriber.workbench import narrator, narrator_local_edition as edition, audiobook_delivery, audiobook_library


class LocalEditionTests(unittest.TestCase):
    def setUp(self):
        f = fixtures.PreviewTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.fixture = f
        result = f.narrate()
        self.app = narrator.NarratorWorkbench()
        self.book = self.app.book = {"config": {"work_dir": str(f.root.resolve())},
                                     "source": f.source, "plan": f.plan, "epub_raw": b"private source",
                                     "review": {}, "job_id": result["job_id"],
                                     "adapter_sha256": result["adapter_sha256"], "policy": "mlx-bf16-spoken-v3-r1",
                                     "state": "needs_review", "completed": 1, "flagged": {1, 2}, "regenerating": set()}
        self.job = result["job_id"]
        env = patch.dict(os.environ, {audiobook_delivery.DESTINATION_ENV: ""})
        env.start()
        self.addCleanup(env.stop)

    def worker(self, target, args, **kwargs):
        return types.SimpleNamespace(start=lambda: target(*args))

    def prepare(self):
        with patch.object(self.app, "require_clean_storage"), patch.object(narrator.threading, "Thread", side_effect=self.worker):
            self.app.start_local_edition({"job_id": self.job})
        return self.book["local_edition"]

    def fake_assemble(self, directory, plan, ledger, *args, **kwargs):
        self.assertIs(kwargs.get("limited"), True)
        raw = b"fixture audio"
        path = directory / edition.AUDIO
        path.write_bytes(raw)
        record = seal({"ledger_sha256": ledger["ledger_sha256"], "title": self.book["source"]["title"],
                       "author": self.book["source"]["author"], "chapters": [], "seconds": 12,
                       "m4b_sha256": sha(raw), "m4b_bytes": len(raw), "mastering": {},
                       "research_only": True, "synthesis_qualified": False,
                       "production_acceptance": False}, "output_sha256")
        atomic_bytes(directory / edition.MARKER, canonical(record))
        return path, record

    def test_proposal_and_explicit_completion_are_separate_from_parent(self):
        before = self.fixture.files()
        proposal = self.prepare()
        self.assertTrue(proposal["can_complete"])
        self.assertEqual(proposal["counts"], {"verifier-rejected": 1, "uncertain": 1})
        self.assertEqual(self.fixture.files(), before)
        request = {"job_id": self.job, "proposal_sha256": proposal["proposal_sha256"], "approve_assumption": True}
        with patch.object(self.app, "require_clean_storage"), patch.object(narrator.threading, "Thread", side_effect=self.worker), \
                patch.object(narrator, "require_ffmpeg", return_value="ffmpeg"), \
                patch.object(edition.completion, "assemble", side_effect=self.fake_assemble):
            self.app.start_local_edition(request, approve=True)
        local = self.book["local_edition"]
        self.assertEqual(local["state"], "ready")
        self.assertEqual(local["basis_counts"]["owner-assumed"], 2)
        self.assertEqual(self.fixture.files(), before)
        self.assertEqual(self.book["flagged"], {1, 2})
        self.assertEqual(audiobook_library.list_books(self.book["config"])["books"], [])
        self.assertEqual(edition.saved(self.book), local)
        stream, _ = self.app.open_local_edition(self.job, local["completion_id"])
        with stream:
            self.assertEqual(stream.read(), b"fixture audio")
        path = edition.workspace(self.book["config"], self.job) / local["completion_id"] / edition.AUDIO
        path.write_bytes(b"changed audio")
        with self.assertRaises(narrator.NarratorUIError):
            self.app.open_local_edition(self.job, local["completion_id"])

    def test_existing_linear_pointer_recovers_without_remastering(self):
        proposal = self.prepare()
        root = edition.workspace(self.book["config"], self.job, create=True)
        directory = edition.opened(self.book)
        request, _ = edition.draft(directory, self.book["plan"])
        target, ledger = edition.completion.build(directory, self.book["plan"], request, root)
        raw = b"old linear edition"
        record = seal({"ledger_sha256": ledger["ledger_sha256"], "seconds": 12,
                       "m4b_sha256": sha(raw), "m4b_bytes": len(raw), "mastering": {},
                       "research_only": True, "synthesis_qualified": False,
                       "production_acceptance": False}, "output_sha256")
        (target / edition.LEGACY_AUDIO).write_bytes(raw)
        atomic_bytes(target / (edition.LEGACY_AUDIO + ".json"), canonical(record))
        atomic_bytes(root / edition.POINTER, canonical({"completion_id": ledger["completion_id"],
                                                        "output_sha256": record["output_sha256"]}))
        with patch.object(edition.completion, "assemble") as assemble:
            local = self.prepare()
        assemble.assert_not_called()
        self.assertEqual(local["audio"], edition.LEGACY_AUDIO)
        stream, _ = self.app.open_local_edition(self.job, local["completion_id"])
        with stream:
            self.assertEqual(stream.read(), raw)
        self.assertFalse((target / edition.AUDIO).exists())

    def test_stale_or_unapproved_requests_are_refused(self):
        p = self.prepare()
        for body in ({"job_id": self.job, "proposal_sha256": "a"*64, "approve_assumption": True},
                     {"job_id": self.job, "proposal_sha256": p["proposal_sha256"], "approve_assumption": False},
                     {"job_id": self.job, "proposal_sha256": p["proposal_sha256"], "approve_assumption": True, "out": "/tmp"}):
            with self.assertRaises(narrator.NarratorUIError):
                self.app.start_local_edition(body, approve=True)
        self.assertFalse(self.app.delivery_lock.locked())

    def test_physical_failure_blocks_bulk_completion(self):
        with patch.object(edition, "BLOCKED", frozenset({"words-missing", "word-ending"})):
            p = self.prepare()
        self.assertFalse(p["can_complete"])
        self.assertEqual(p["counts"]["blocked"], 2)

    def test_proposal_changed_between_preparation_and_execution(self):
        p = self.prepare()
        with patch.object(edition, "BLOCKED", frozenset({"words-missing"})), \
                self.assertRaises(SynthesisError):
            edition.build(self.book, p["proposal_sha256"], "ffmpeg")

    def test_local_destination_is_not_delivery_root(self):
        root = edition.workspace(self.book["config"], self.job).parent
        root.mkdir()
        with patch.dict(os.environ, {audiobook_delivery.DESTINATION_ENV: str(root)}):
            with self.assertRaises(SynthesisError):
                edition.workspace(self.book["config"], self.job, create=True)
