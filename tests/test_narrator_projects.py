import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from transcriber.narrator_source import manifest, section
from transcriber.narrator_synthesis import SynthesisError
from transcriber.workbench.audiobook_projects import collection_groups, list_projects, read_project, save_project
from transcriber.narrator_synthesis import canonical, seal, sha
from transcriber.workbench.narrator import NarratorUIError, NarratorWorkbench, audiobook_plan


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


if __name__ == "__main__":
    unittest.main()
