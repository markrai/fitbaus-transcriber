import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("consolidation_baseline",
    Path(__file__).resolve().parents[1] / "scripts" / "consolidation-baseline.py")
BASELINE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BASELINE)


class ConsolidationBaselineTests(unittest.TestCase):
    def test_groups_without_names_or_content(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            book = root / ("a" * 64) / "profile"
            book.mkdir(parents=True)
            (book / "0.json").write_bytes(b"private transcript")
            (root / "history.json").write_bytes(b"private history")
            (root / "secret-name").write_bytes(b"credential")
            report = BASELINE.inventory(root, "gpu")
            self.assertTrue(report["complete"])
            self.assertFalse(report["content_read"])
            self.assertFalse(report["atomic"])
            self.assertEqual(report["groups"]["checkpoints"]["files"], 1)
            self.assertEqual(report["groups"]["checkpoints"]["bytes"], 18)
            self.assertEqual(report["groups"]["history"]["files"], 1)
            self.assertEqual(report["groups"]["other"]["files"], 1)
            self.assertNotIn("secret-name", str(report))
            self.assertNotIn("private transcript", str(report))
            self.assertNotIn("a" * 64, str(report))

    def test_bound_and_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "queue").mkdir()
            (root / "queue" / "queue.sqlite3").write_bytes(b"fixture")
            result = BASELINE.inventory(root, "cpu", limit=1)
            self.assertTrue(result["entry_limit_reached"])
            self.assertFalse(result["complete"])
            try:
                (root / "alias").symlink_to(root / "queue", target_is_directory=True)
            except OSError:
                return
            result = BASELINE.inventory(root, "cpu")
            self.assertEqual(result["skipped_special_or_links"], 1)
            self.assertFalse(result["complete"])
            with self.assertRaises(ValueError):
                BASELINE.inventory(root / "alias", "cpu")

    def test_revision_sanitizes_command_output(self):
        with patch.object(BASELINE, "command", side_effect=["private string", " M secret"]):
            self.assertEqual(BASELINE.revision(Path(".")), {"commit": None, "tracked_dirty": True})
