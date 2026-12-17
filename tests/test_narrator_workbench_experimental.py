import os
from pathlib import Path
import types
import unittest
from unittest.mock import patch

from tests import test_narrator_preview as fixtures
from transcriber.narrator_synthesis import SynthesisError
from transcriber.workbench import audiobook_delivery, audiobook_library, narrator, narrator_experimental


class WorkbenchExperimentalPreviewTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.PreviewTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        result = fixture.narrate()
        self.app = narrator.NarratorWorkbench()
        self.book = self.app.book = {
            "config": {"work_dir": str(fixture.root.resolve())},
            "plan": fixture.plan, "source": fixture.source, "epub_raw": None,
            "job_id": result["job_id"], "adapter_sha256": result["adapter_sha256"],
            "policy": "mlx-bf16-spoken-v3-r1", "state": "needs_review",
            "completed": 1, "flagged": {1, 2}, "regenerating": set(),
        }
        self.job = result["job_id"]
        env = patch.dict(os.environ, {audiobook_delivery.DESTINATION_ENV: ""})
        env.start()
        self.addCleanup(env.stop)

    def fake_master(self, *args, **kwargs):
        args[6].write_bytes(b"test m4b")
        return {"fixture": True}

    def run_preview(self):
        with patch.object(narrator, "require_ffmpeg", return_value="ffmpeg"), \
                patch.object(self.app, "require_clean_storage"), \
                patch.object(narrator_experimental.narrator_preview.audiobook, "master_m4b",
                             side_effect=self.fake_master) as master, \
                patch.object(narrator.threading, "Thread",
                             side_effect=lambda target, args, **kw: types.SimpleNamespace(start=lambda: target(*args))):
            self.app.start_experimental_preview({"job_id": self.job})
            return master.call_count

    def test_preview_assembly_reuses_one_snapshot_and_retains_checkpoints(self):
        before = self.fixture.files()
        self.assertEqual(self.run_preview(), 1)
        value = self.book["experimental_preview"]
        self.assertEqual(value["state"], "ready")
        self.assertEqual(value["needs_review"], 2)
        self.assertEqual(self.fixture.files(), before)
        self.assertEqual(self.book["flagged"], {1, 2})
        self.assertFalse(self.app.running)
        self.assertFalse(self.app.delivery_lock.locked())
        self.assertEqual(audiobook_library.list_books(self.book["config"])["books"], [])
        self.assertEqual(self.run_preview(), 0)
        self.assertEqual(self.book["experimental_preview"], value)
        with self.app.open_experimental_preview(self.job, value["preview_id"])[0] as stream:
            self.assertEqual(stream.read(), b"test m4b")
        notes = self.app.experimental_preview_notes(self.job, value["preview_id"])
        self.assertIn(b"Verifier-rejected passages", notes)
        self.assertIn(b"not an accepted audiobook", notes)

    def test_busy_incomplete_wrong_identity_and_unexpected_fields_are_refused(self):
        for request in ({"job_id": "a" * 64}, {"job_id": self.job, "out": "/tmp/anywhere"}, {"job_id": "../"}):
            with self.assertRaises(narrator.NarratorUIError):
                self.app.start_experimental_preview(request)
        self.app.running = True
        with self.assertRaises(narrator.NarratorUIError):
            self.app.start_experimental_preview({"job_id": self.job})
        self.app.running = False
        self.book["regenerating"] = {1}
        with self.assertRaises(narrator.NarratorUIError):
            self.app.start_experimental_preview({"job_id": self.job})
        self.book["regenerating"] = set()
        self.book["flagged"] = {1}
        with self.assertRaises(narrator.NarratorUIError):
            self.app.start_experimental_preview({"job_id": self.job})
        self.assertFalse(self.app.delivery_lock.locked())

    def test_low_disk_space_refuses_assembly_and_allows_retry(self):
        with patch.object(narrator_experimental.shutil, "disk_usage",
                          return_value=types.SimpleNamespace(free=0)):
            self.assertEqual(self.run_preview(), 0)
        self.assertEqual(self.book["experimental_preview"]["state"], "failed")
        self.assertFalse(self.app.running)
        self.assertFalse(self.app.delivery_lock.locked())
        self.assertFalse(narrator_experimental.destination(self.book["config"], self.job).exists())
        self.assertEqual(self.run_preview(), 1)

    def test_download_refuses_tampering_and_wrong_preview_identity(self):
        self.run_preview()
        preview_id = self.book["experimental_preview"]["preview_id"]
        target = narrator_experimental.destination(self.book["config"], self.job)
        with self.assertRaises(narrator.NarratorUIError):
            self.app.open_experimental_preview(self.job, "f" * 64)
        (target / narrator_experimental.AUDIO).write_bytes(b"test m4x")
        with self.assertRaises(narrator.NarratorUIError):
            self.app.open_experimental_preview(self.job, preview_id)
        (target / narrator_experimental.NOTES).write_bytes(b"changed")
        with self.assertRaises(narrator.NarratorUIError):
            self.app.experimental_preview_notes(self.job, preview_id)
        self.app.book = None
        with self.assertRaises(narrator.NarratorUIError):
            self.app.open_experimental_preview(self.job, preview_id)

    def test_preview_destination_refuses_the_configured_delivery_directory(self):
        directory = narrator_experimental.destination(self.book["config"], self.job).parent
        directory.mkdir()
        with patch.dict(os.environ, {audiobook_delivery.DESTINATION_ENV: str(directory)}):
            with self.assertRaises(SynthesisError):
                narrator_experimental.destination(self.book["config"], self.job, create=True)


if __name__ == "__main__":
    unittest.main()
