import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from transcriber.narrator_synthesis import canonical, seal, sha, SynthesisError
from transcriber.workbench.audiobook_delivery import DESTINATION_ENV, delivery_root, publish_file
from transcriber.workbench.narrator import NarratorWorkbench, NarratorUIError


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.config = {"work_dir": str(root / "workspace")}
        self.target = root / "library"
        self.target.mkdir()
        self.job = "a" * 64
        self.raw = b"fixture audiobook"
        self.directory = Path(self.config["work_dir"]) / "audiobooks" / self.job
        self.directory.mkdir(parents=True)
        self.record = seal({"schema": "fitbaus.narrator-audiobook/v1",
                            "job_id": self.job, "plan_sha256": "b" * 64,
                            "title": "../Unsafe title", "author": "Writer",
                            "chapters": [], "seconds": 1.0,
                            "m4b_sha256": sha(self.raw), "m4b_bytes": len(self.raw),
                            "peak_dbfs": -3.0, "chapter_pause_s": 1.0, "bitrate": "64k",
                            "research_only": True, "synthesis_qualified": False}, "book_id")
        (self.directory / "book.json").write_bytes(canonical(self.record))
        (self.directory / "book.m4b").write_bytes(self.raw)
        environment = patch.dict(os.environ, {DESTINATION_ENV: str(self.target)})
        environment.start()
        self.addCleanup(environment.stop)

    def publish(self):
        return publish_file(self.config, self.job, self.record["book_id"])

    def test_verified_idempotent_non_overwriting_delivery(self):
        self.assertEqual(self.publish()["state"], "delivered")
        files = list(self.target.iterdir())
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].suffix, ".m4b")
        self.assertEqual(files[0].read_bytes(), self.raw)
        self.assertEqual(self.publish()["state"], "already_delivered")
        files[0].write_bytes(b"x" * len(self.raw))
        with self.assertRaises(SynthesisError):
            self.publish()
        self.assertEqual(files[0].read_bytes(), b"x" * len(self.raw))
        self.assertEqual(list(self.target.iterdir()), files)

    def test_changed_source_and_stale_version_fail(self):
        with self.assertRaises(SynthesisError):
            publish_file(self.config, self.job, "c" * 64)
        (self.directory / "book.m4b").write_bytes(b"x" * len(self.raw))
        with self.assertRaises(SynthesisError):
            self.publish()
        self.assertEqual(list(self.target.iterdir()), [])

    def test_disabled_and_overlapping_destination(self):
        for path in ("", "relative", self.config["work_dir"]):
            with patch.dict(os.environ, {DESTINATION_ENV: path}):
                with self.assertRaises(SynthesisError):
                    delivery_root(self.config)

    def test_explicit_approval_and_idle_required(self):
        app = NarratorWorkbench()
        request = {"job_id": self.job, "book_id": self.record["book_id"], "private_research": True}
        with patch("transcriber.workbench.narrator.read_config", return_value=self.config):
            with self.assertRaises(NarratorUIError):
                app.deliver({**request, "private_research": False})
            app.running = True
            with self.assertRaises(NarratorUIError):
                app.deliver(request)
            app.running = False
            self.assertEqual(app.deliver(request)["state"], "delivered")


if __name__ == "__main__":
    unittest.main()
