import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from transcriber.narrator_synthesis import canonical, seal, sha, SynthesisError
from transcriber.workbench.audiobook_delivery import (DESTINATION_ENV, delivery_root, publish_file,
    deliver_project, delivery_receipt, delivery_summary, destination_identity)
from transcriber.workbench.audiobook_projects import save_project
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

    def project(self):
        raw = b"fixture epub bytes"
        source = {"source_sha256": sha(raw), "manifest_sha256": "c" * 64,
                  "title": self.record["title"], "author": self.record["author"]}
        plan = {"plan_sha256": self.record["plan_sha256"], "segment_count": 1,
                "segments": [{"section_index": 0}]}
        return save_project(self.config, source, plan, raw), raw

    def test_grouped_delivery_is_verified_idempotent_and_persisted(self):
        project, raw = self.project()
        destination = destination_identity()
        args = (self.config, self.job, self.record["book_id"], project["project_id"], destination)
        self.assertEqual(deliver_project(*args)["state"], "delivered")
        folder, = self.target.iterdir()
        self.assertTrue(folder.is_dir())
        self.assertEqual((folder / "book.m4b").read_bytes(), self.raw)
        self.assertEqual((folder / "source.epub").read_bytes(), raw)
        self.assertIn(b"AI-generated", (folder / "reader.txt").read_bytes())
        self.assertEqual(delivery_summary(self.config, self.job, self.record["book_id"]), "transferred")
        self.assertEqual(deliver_project(*args)["state"], "already_delivered")
        with self.assertRaises(SynthesisError):
            self.publish()
        (folder / "source.epub").write_bytes(b"modified")
        with self.assertRaises(SynthesisError):
            deliver_project(*args)
        self.assertEqual((folder / "source.epub").read_bytes(), b"modified")
        self.assertEqual(delivery_summary(self.config, self.job, self.record["book_id"]), "failed")

    def test_offline_delivery_can_be_retried_without_synthesis(self):
        project, raw = self.project()
        destination = destination_identity()
        args = (self.config, self.job, self.record["book_id"], project["project_id"], destination)
        self.target.rmdir()
        with self.assertRaises(SynthesisError):
            deliver_project(*args)
        self.assertEqual(delivery_summary(self.config, self.job, self.record["book_id"]), "failed")
        self.target.mkdir()
        app = NarratorWorkbench()
        request = {"job_id": self.job, "book_id": self.record["book_id"], "private_research": True}
        with patch("transcriber.workbench.narrator.read_config", return_value=self.config):
            self.assertEqual(app.deliver(request)["state"], "delivered")
        self.assertEqual(delivery_receipt(self.config, self.job, self.record["book_id"])["state"], "transferred")

    def test_existing_flat_delivery_is_not_duplicated(self):
        project, _ = self.project()
        self.publish()
        result = deliver_project(self.config, self.job, self.record["book_id"], project["project_id"],
                                 destination_identity())
        self.assertEqual(result["state"], "already_delivered")
        self.assertFalse(result["bundle"])
        self.assertEqual(len(list(self.target.iterdir())), 1)
        self.assertEqual(delivery_summary(self.config, self.job, self.record["book_id"]), "audio_only")

    def test_changed_destination_fails_without_copy(self):
        project, _ = self.project()
        previous = destination_identity()
        other = self.target.parent / "other"
        other.mkdir()
        with patch.dict(os.environ, {DESTINATION_ENV: str(other)}):
            with self.assertRaises(SynthesisError):
                deliver_project(self.config, self.job, self.record["book_id"], project["project_id"], previous)
            self.assertEqual(list(other.iterdir()), [])

    def test_existing_local_book_with_saved_project_uses_grouped_delivery(self):
        project, raw = self.project()
        app = NarratorWorkbench()
        app.book = {"job_id": self.job, "assembled": {"book_id": self.record["book_id"]},
                    "delivery": "local"}
        request = {"job_id": self.job, "book_id": self.record["book_id"], "private_research": True}
        with patch("transcriber.workbench.narrator.read_config", return_value=self.config):
            result = app.deliver(request)
            self.assertTrue(result["bundle"])
            self.assertEqual(app.book["delivery"], "transferred")
            self.assertEqual(app.deliver(request)["state"], "already_delivered")
        folder, = self.target.iterdir()
        self.assertEqual((folder / "book.m4b").read_bytes(), self.raw)
        self.assertEqual((folder / "source.epub").read_bytes(), raw)
        receipt = delivery_receipt(self.config, self.job, self.record["book_id"])
        self.assertEqual(receipt["project_id"], project["project_id"])

    def test_ambiguous_matching_project_cannot_fall_back_to_flat_delivery(self):
        project, _ = self.project()
        app = NarratorWorkbench()
        request = {"job_id": self.job, "book_id": self.record["book_id"], "private_research": True}
        with patch("transcriber.workbench.narrator.read_config", return_value=self.config), \
                patch("transcriber.workbench.narrator.list_projects", return_value={
                    "projects": [project, {**project, "project_id": "d" * 64}],
                    "truncated": False, "skipped": 0}):
            with self.assertRaises(NarratorUIError):
                app.deliver(request)
        self.assertEqual(list(self.target.iterdir()), [])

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
