import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from transcriber.narrator_source import manifest, section
from transcriber.narrator_synthesis import SynthesisError
from transcriber.workbench.audiobook_projects import collection_groups, list_projects, read_project, save_project
from transcriber.narrator_synthesis import canonical, seal, sha
from transcriber.workbench.narrator import NarratorUIError, NarratorWorkbench, audiobook_plan
from transcriber.narrator_synthesis import JOB_SCHEMA
from transcriber.workbench import audiobook_cleanup as cleanup
from transcriber.workbench import audiobook_lifecycle as lifecycle
import os


RAW = b"test source bytes"


def fixture(raw=RAW):
    return manifest(raw, "epub", "Book", "Writer", [
        section(0, {"member": "first.xhtml", "spine_index": 0, "linear": True}, "First chapter.", {}),
        section(1, {"member": "second.xhtml", "spine_index": 1, "linear": True}, "Second chapter.", {}),
    ], extraction={"engine": "fixture"})


def selection(source):
    return {"manifest_sha256": source["manifest_sha256"], "sections": [1],
            "reviewed": True, "license": True}


class ProjectTests(unittest.TestCase):
    def test_collection_groups_exact_source_and_matches_output_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {"work_dir": directory}
            source = fixture()
            _, first = audiobook_plan(source, selection(source))
            _, second = audiobook_plan(source, {**selection(source), "sections": [0, 1]})
            one = save_project(config, source, first, RAW)
            two = save_project(config, source, second, RAW)
            other_raw = b"another edition"
            other = fixture(other_raw)
            _, other_plan = audiobook_plan(other, selection(other))
            three = save_project(config, other, other_plan, other_raw)
            audio = b"fixture mastered audio"
            record = seal({"schema": "fitbaus.narrator-audiobook/v1",
                           "job_id": "a" * 64, "plan_sha256": first["plan_sha256"],
                           "title": "Book", "author": "Writer", "chapters": [],
                           "seconds": 1.0, "m4b_sha256": sha(audio), "m4b_bytes": len(audio),
                           "peak_dbfs": -3.0, "chapter_pause_s": 1.0, "bitrate": "64k",
                           "research_only": True, "synthesis_qualified": False}, "book_id")
            output = Path(directory) / "audiobooks" / record["job_id"]
            output.mkdir(parents=True)
            (output / "book.json").write_bytes(canonical(record))
            (output / "book.m4b").write_bytes(audio)
            with patch("transcriber.workbench.narrator.read_config", return_value=config):
                result = NarratorWorkbench().collection()
            self.assertEqual(result["project_count"], 3)
            self.assertEqual(result["book_count"], 1)
            self.assertEqual(len(result["groups"]), 2)
            grouped = next(group for group in result["groups"] if len(group["versions"]) == 2)
            self.assertEqual(grouped["key"], "source:" + sha(RAW))
            self.assertEqual(grouped["versions"][0]["project"]["project_id"], one["project_id"])
            self.assertEqual(grouped["versions"][0]["books"][0]["book_id"], record["book_id"])
            self.assertEqual(grouped["versions"][1]["project"]["project_id"], two["project_id"])
            separate = next(group for group in result["groups"] if group is not grouped)
            self.assertEqual(separate["versions"][0]["project"]["project_id"], three["project_id"])
            self.assertEqual((output / "book.m4b").read_bytes(), audio)
            self.assertEqual(read_project(config, two["project_id"])[1], RAW)

    def test_collection_keeps_unmatched_and_ambiguous_outputs_standalone(self):
        project = {"project_id": "a" * 64, "source_sha256": "b" * 64, "plan_sha256": "c" * 64,
                   "title": "Book", "author": "Writer", "sections": [1]}
        second = {**project, "project_id": "d" * 64, "source_sha256": "e" * 64}
        book = {"book_id": "f" * 64, "job_id": "1" * 64, "plan_sha256": "c" * 64,
                "title": "Book", "author": "Writer"}
        unmatched = {**book, "book_id": "2" * 64, "job_id": "3" * 64, "plan_sha256": "4" * 64}
        groups = collection_groups([project, second], [book, unmatched])
        self.assertEqual(len(groups), 4)
        outputs = [version for group in groups for version in group["versions"] if version["books"]]
        self.assertEqual(len(outputs), 2)
        self.assertTrue(all(version["project"] is None for version in outputs))

    def test_restore_exact_selection_without_synthesis(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {"work_dir": directory}
            source = fixture()
            _, plan = audiobook_plan(source, selection(source))
            record = save_project(config, source, plan, RAW)
            self.assertEqual(save_project(config, source, plan, RAW), record)
            self.assertEqual(read_project(config, record["project_id"]), (record, RAW))
            self.assertEqual(list_projects(config)["projects"][0]["sections"], [1])
            fresh = NarratorWorkbench()
            with patch("transcriber.workbench.narrator.read_config", return_value=config), \
                 patch("transcriber.workbench.narrator.prepare_epub", return_value=source), \
                 patch("transcriber.workbench.narrator.threading.Thread") as thread:
                result = fresh.restore_project({"project_id": record["project_id"]})
                thread.assert_not_called()
                self.assertEqual(result["sections"], [1])
                self.assertEqual(fresh.epub_raw, RAW)
                self.assertFalse(fresh.running)
                self.assertIsNone(fresh.book)
                self.assertEqual(audiobook_plan(fresh.source, selection(fresh.source))[1], plan)
                fresh.running = True
                with self.assertRaises(NarratorUIError):
                    fresh.restore_project({"project_id": record["project_id"]})

    def test_changed_source_rejected_without_replacing_current(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {"work_dir": directory}
            source = fixture()
            _, plan = audiobook_plan(source, selection(source))
            record = save_project(config, source, plan, RAW)
            path = Path(directory) / "projects" / record["project_id"] / "source.epub"
            path.write_bytes(b"x" * len(RAW))
            with self.assertRaises(SynthesisError):
                read_project(config, record["project_id"])
            fresh = NarratorWorkbench()
            fresh.source = source
            with patch("transcriber.workbench.narrator.read_config", return_value=config):
                with self.assertRaises(NarratorUIError):
                    fresh.restore_project({"project_id": record["project_id"]})
            self.assertIs(fresh.source, source)
            with self.assertRaises(SynthesisError):
                read_project(config, "../private")

    def test_changed_extraction_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {"work_dir": directory}
            source = fixture()
            _, plan = audiobook_plan(source, selection(source))
            record = save_project(config, source, plan, RAW)
            changed = fixture(b"changed")
            fresh = NarratorWorkbench()
            with patch("transcriber.workbench.narrator.read_config", return_value=config), \
                 patch("transcriber.workbench.narrator.prepare_epub", return_value=changed):
                with self.assertRaises(NarratorUIError):
                    fresh.restore_project({"project_id": record["project_id"]})
            self.assertIsNone(fresh.source)


class StorageCleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.config = {"work_dir": str(self.root)}
        self.source = fixture()

    def version(self, sections):
        _, plan = audiobook_plan(self.source, {**selection(self.source), "sections": sections})
        project = save_project(self.config, self.source, plan, RAW)
        inputs = self.root / "inputs" / plan["plan_sha256"]
        inputs.mkdir(parents=True)
        (inputs / "plan.json").write_bytes(canonical(plan))
        job = seal({"schema": JOB_SCHEMA, "plan_sha256": plan["plan_sha256"],
                    "reference_profile_sha256": "a" * 64, "adapter_sha256": "b" * 64,
                    "segment_count": plan["segment_count"], "research_only": True,
                    "synthesis_qualified": False}, "job_id")
        checkpoints = self.root / "narrator-research" / job["job_id"]
        checkpoints.mkdir(parents=True)
        (checkpoints / "job.json").write_bytes(canonical(job))
        (checkpoints / "000000.wav").write_bytes(b"checkpoint bytes")
        audio = b"mastered audio"
        book = seal({"schema": "fitbaus.narrator-audiobook/v1",
                     "job_id": job["job_id"], "plan_sha256": plan["plan_sha256"],
                     "title": "Book", "author": "Writer", "chapters": [],
                     "seconds": 1.0, "m4b_sha256": sha(audio), "m4b_bytes": len(audio),
                     "peak_dbfs": -3.0, "chapter_pause_s": 1.0, "bitrate": "64k",
                     "research_only": True, "synthesis_qualified": False}, "book_id")
        output = self.root / "audiobooks" / job["job_id"]
        output.mkdir(parents=True)
        (output / "book.json").write_bytes(canonical(book))
        (output / "book.m4b").write_bytes(audio)
        return project, (self.root / "projects" / project["project_id"], inputs, checkpoints, output)

    def test_mastered_output_with_saved_intent_is_delivery_pending_after_restart(self):
        project, paths = self.version([1])
        target = {"server": "http://example.test", "account": "u", "library": "l",
                  "folder": "f", "root": "/books"}
        intent = lifecycle.save_intent(self.config, project, None, target, None)
        app = NarratorWorkbench()
        with patch("transcriber.workbench.narrator.read_config", return_value=self.config), \
                patch("transcriber.workbench.narrator.prepare_epub", return_value=self.source), \
                patch("transcriber.workbench.narrator.threading.Thread") as worker:
            result = app.collection()
            version = result["groups"][0]["versions"][0]
            self.assertEqual(version["lifecycle"]["stage"], "delivery_pending")
            self.assertEqual(version["books"][0]["production_intent"]["destination_key"], intent["destination_key"])
            self.assertEqual(version["books"][0]["delivery"], "pending")
            restored = app.restore_project({"project_id": project["project_id"]})
            self.assertTrue(restored["mastered"])
            self.assertIsNone(restored["recovery"])
            with self.assertRaisesRegex(NarratorUIError, "already has a mastered"):
                app.create(selection(self.source))
            worker.assert_not_called()
        lifecycle.require_destination(self.config, project, "api", intent["destination_key"])
        with self.assertRaisesRegex(SynthesisError, "approved destination"):
            lifecycle.require_destination(self.config, project, "api", "e" * 64)
        self.assertTrue(all(path.exists() for path in paths))

    def test_unfinished_recovery_dependency_protects_original_checkpoint_job(self):
        project, paths = self.version([0, 1])
        _, plan = audiobook_plan(self.source, {**selection(self.source), "sections": [1]})
        other = save_project(self.config, self.source, plan, RAW)
        lifecycle.save_intent(self.config, other, None, None, paths[2].name)
        with self.assertRaisesRegex(SynthesisError, "unfinished version needs"):
            cleanup.deletion_plan(self.config, "version", project["project_id"])
        self.assertTrue(all(path.exists() for path in paths))
        plan = cleanup.deletion_plan(self.config, "source", project["source_sha256"])
        self.assertEqual(plan["project_count"], 2)

    def test_invalid_intent_is_not_silently_treated_as_local(self):
        project, paths = self.version([1])
        marker = paths[0] / "production.json"
        marker.write_bytes(b'{"invalid": true}')
        with self.assertRaises(SynthesisError):
            lifecycle.read_intent(self.config, project)
        with patch("transcriber.workbench.narrator.read_config", return_value=self.config):
            version = NarratorWorkbench().collection()["groups"][0]["versions"][0]
        self.assertEqual(version["lifecycle"]["stage"], "needs_attention")
        self.assertEqual(version["books"][0]["delivery"], "invalid")

    def test_delete_exact_version_preserves_sibling_and_reports_bytes(self):
        project, paths = self.version([1])
        _, sibling = self.version([0, 1])
        before = {p: p.read_bytes() for folder in sibling for p in folder.iterdir()}
        plan = cleanup.deletion_plan(self.config, "version", project["project_id"])
        self.assertEqual(plan["bytes"], sum(p.stat().st_size for folder in paths for p in folder.iterdir()))
        self.assertEqual((plan["project_count"], plan["job_count"], plan["output_count"]), (1, 1, 1))
        self.assertTrue(all(folder.exists() for folder in paths))
        result = cleanup.execute_deletion(self.config, "version", project["project_id"], plan["token"])
        self.assertFalse(result["cleanup_pending"])
        self.assertFalse(cleanup.pending_cleanup(self.config))
        self.assertTrue(all(not folder.exists() for folder in paths))
        self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_source_deletion_refuses_delivery_receipts_even_when_malformed(self):
        project, paths = self.version([1])
        _, sibling = self.version([0, 1])
        for name in ("delivery.json", "api-delivery.json"):
            receipt = paths[-1] / name
            receipt.write_bytes(b"unreadable receipt")
            with self.assertRaisesRegex(SynthesisError, "delivery record"):
                cleanup.deletion_plan(self.config, "source", project["source_sha256"])
            self.assertEqual(receipt.read_bytes(), b"unreadable receipt")
            self.assertTrue(all(folder.exists() for folder in paths + sibling))
            receipt.unlink()
        plan = cleanup.deletion_plan(self.config, "source", project["source_sha256"])
        self.assertEqual(plan["project_count"], 2)
        cleanup.execute_deletion(self.config, "source", project["source_sha256"], plan["token"])
        self.assertTrue(all(not folder.exists() for folder in paths + sibling))

    def test_stale_review_and_linked_storage_fail_closed(self):
        project, paths = self.version([1])
        plan = cleanup.deletion_plan(self.config, "version", project["project_id"])
        (paths[2] / "000001.wav").write_bytes(b"new checkpoint")
        with self.assertRaisesRegex(SynthesisError, "changed since review"):
            cleanup.execute_deletion(self.config, "version", project["project_id"], plan["token"])
        self.assertTrue(all(folder.exists() for folder in paths))
        outside = self.root / "outside.txt"
        outside.write_bytes(b"untouched")
        os.link(outside, paths[2] / "linked.wav")
        with self.assertRaisesRegex(SynthesisError, "Shared or linked storage"):
            cleanup.deletion_plan(self.config, "version", project["project_id"])
        self.assertEqual(outside.read_bytes(), b"untouched")

    def test_staging_failure_rolls_back_and_committed_cleanup_can_resume(self):
        project, paths = self.version([1])
        plan = cleanup.deletion_plan(self.config, "version", project["project_id"])
        original_rename = os.rename
        calls = 0

        def fail_second(source, target):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("fixture failure")
            return original_rename(source, target)

        with patch.object(cleanup.os, "rename", side_effect=fail_second):
            with self.assertRaisesRegex(SynthesisError, "original storage restored"):
                cleanup.execute_deletion(self.config, "version", project["project_id"], plan["token"])
        self.assertTrue(all(folder.exists() for folder in paths))
        self.assertFalse(cleanup.pending_cleanup(self.config))
        plan = cleanup.deletion_plan(self.config, "version", project["project_id"])
        with patch.object(cleanup.shutil, "rmtree", side_effect=OSError("fixture failure")):
            result = cleanup.execute_deletion(self.config, "version", project["project_id"], plan["token"])
        self.assertTrue(result["cleanup_pending"])
        self.assertTrue(cleanup.pending_cleanup(self.config))
        self.assertTrue(all(not folder.exists() for folder in paths))
        cleanup.recover_cleanup(self.config)
        self.assertFalse(cleanup.pending_cleanup(self.config))

    def test_storage_endpoint_requires_confirmation_and_idle_workbench(self):
        project, paths = self.version([1])
        app = NarratorWorkbench()
        request = {"action": "review", "kind": "version", "identity": project["project_id"]}
        with patch("transcriber.workbench.narrator.read_config", return_value=self.config), \
                patch("transcriber.workbench.narrator.gpu_ownership.acquire", return_value=("fixture", {})), \
                patch("transcriber.workbench.narrator.gpu_ownership.release"):
            plan = app.storage_cleanup(request)
            self.assertNotIn("targets", plan)
            delete = {**request, "action": "delete", "token": plan["token"], "confirm": True}
            with self.assertRaises(NarratorUIError):
                app.storage_cleanup({**delete, "confirm": False})
            app.running = True
            with self.assertRaises(NarratorUIError):
                app.storage_cleanup(delete)
            app.running = False
            self.assertTrue(all(folder.exists() for folder in paths))
            app.storage_cleanup(delete)
            self.assertTrue(all(not folder.exists() for folder in paths))


if __name__ == "__main__":
    unittest.main()
