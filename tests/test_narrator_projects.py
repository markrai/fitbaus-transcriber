import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from transcriber.narrator_source import manifest, section
from transcriber.narrator_synthesis import SynthesisError
from transcriber.workbench.audiobook_projects import list_projects, read_project, save_project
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
