import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location("history_audit",
    Path(__file__).resolve().parents[1] / "scripts" / "consolidation-history-audit.py")
AUDIT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AUDIT)


@unittest.skipUnless(shutil.which("git"), "Git required")
class HistoryAuditTests(unittest.TestCase):
    def test_deleted_blob_and_tree_are_scanned(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            def git(*args):
                return subprocess.run(["git", "-C", str(root), *args], check=True,
                                      capture_output=True).stdout
            git("init", "--object-format=sha1")
            git("config", "user.email", "fixture@example.invalid")
            git("config", "user.name", "Fixture")
            (root / ".env").write_text('password = "fixture-secret-value"\n', encoding="utf-8")
            (root / "app.py").write_text("pass\n", encoding="utf-8")
            git("add", "-f", ".env", "app.py")
            git("commit", "-m", "fixture")
            git("rm", ".env")
            git("commit", "-m", "remove fixture")
            (root / "untracked.txt").write_text("private untracked", encoding="utf-8")
            before = git("rev-parse", "HEAD")
            summary, details = AUDIT.audit(root)
            self.assertEqual(summary["verdict"], "MANUAL_REVIEW_REQUIRED")
            self.assertTrue(summary["all_objects_inspected"])
            self.assertEqual(summary["object_counts"]["commit"], 2)
            self.assertEqual(summary["finding_counts"]["literal_credential"], 1)
            self.assertEqual(summary["finding_counts"]["private_or_binary_path"], 1)
            self.assertNotIn("fixture-secret-value", str((summary, details)))
            self.assertNotIn(".env", str((summary, details)))
            self.assertFalse(summary["publication_authorized"])
            self.assertEqual(git("rev-parse", "HEAD"), before)

    def test_content_heuristics(self):
        self.assertIn("possible_retained_private_data", AUDIT.inspect_content(
            b"blob", b'{"schema":"fitbaus.heavy-transcript/v1","windows":[]}'))
        self.assertIn("binary_or_non_utf8_blob", AUDIT.inspect_content(b"blob", b"\xff\x00"))
        self.assertFalse(AUDIT.inspect_content(b"blob", b"print('normal code')"))
        self.assertIn("private_key", AUDIT.inspect_content(b"commit", b"-----BEGIN PRIVATE KEY-----"))

    def test_budget_skip_is_not_clearance(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            subprocess.run(["git", "-C", str(root), "init", "--object-format=sha1"],
                           check=True, capture_output=True)
            (root / "large.txt").write_bytes(b"x" * 1024)
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "-c", "user.name=Fixture",
                            "-c", "user.email=fixture@example.invalid", "commit", "-m", "fixture"],
                           check=True, capture_output=True)
            with patch.object(AUDIT, "MAX_OBJECT", 512):
                summary, _ = AUDIT.audit(root)
            self.assertFalse(summary["all_objects_inspected"])
            self.assertEqual(summary["finding_counts"]["oversize_uninspected_object"], 1)
            self.assertFalse(summary["publication_authorized"])
