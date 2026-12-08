import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from transcriber.narrator_synthesis import SynthesisError
from transcriber.workbench import narrator_deployment as deployment
from transcriber.workbench import server


class NarratorDeploymentTests(unittest.TestCase):
    def test_probe_checks_actual_filesystem_and_preserves_existing_books(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "library"
            target.mkdir()
            existing = target / "existing"
            existing.mkdir()
            book = existing / "book.m4b"
            book.write_bytes(b"existing audiobook")
            deployment.filesystem_probe(target)
            self.assertEqual(list(root.iterdir()), [target])
            self.assertEqual(list(target.iterdir()), [existing])
            self.assertEqual(book.read_bytes(), b"existing audiobook")

    def test_probe_failure_cleans_up_only_its_disposable_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "library"
            target.mkdir()
            existing = target / "existing.txt"
            existing.write_bytes(b"keep")
            with patch.object(deployment, "verify_exact", side_effect=SynthesisError("fixture")):
                with self.assertRaises(SynthesisError):
                    deployment.filesystem_probe(target)
            self.assertEqual(list(root.iterdir()), [target])
            self.assertEqual(list(target.iterdir()), [existing])
            self.assertEqual(existing.read_bytes(), b"keep")

    def test_invalid_configuration_never_writes_a_probe(self):
        for settings in (None, ("private", "/library")):
            with self.subTest(settings=settings), \
                    patch.object(deployment, "read_config", return_value={"work_dir": "fixture"}), \
                    patch.object(deployment, "delivery_root", return_value=Path("fixture")), \
                    patch.object(deployment, "index_configuration", return_value=settings), \
                    patch.object(deployment, "filesystem_probe") as probe:
                output = io.StringIO()
                self.assertEqual(deployment.check_delivery("invalid-url", output=output), 1)
                probe.assert_not_called()
                self.assertIn("RESULT: BLOCKED", output.getvalue())

    def test_preflight_distinguishes_filesystem_pass_from_remote_qualification(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "library"
            target.mkdir()
            with patch.object(deployment, "read_config", return_value={"work_dir": "fixture"}), \
                    patch.object(deployment, "delivery_root", return_value=target), \
                    patch.object(deployment, "index_configuration", return_value=("private", "/library")):
                output = io.StringIO()
                self.assertEqual(deployment.check_delivery("https://abs.example.test", output=output), 0)
                self.assertIn("RESULT: LOCAL_PREFLIGHT_PASS", output.getvalue())
                self.assertIn("PENDING: Real generated audiobook delivery", output.getvalue())
                self.assertEqual(list(target.iterdir()), [])
                with patch.object(deployment, "filesystem_probe", side_effect=OSError("private path")):
                    output = io.StringIO()
                    self.assertEqual(deployment.check_delivery("https://abs.example.test", output=output), 1)
                    self.assertNotIn("private path", output.getvalue())

    def test_cli_preflight_does_not_launch_server_or_connect(self):
        with patch.object(deployment, "check_delivery", return_value=1) as check, \
                patch.object(server, "WorkbenchHTTPServer") as listener, \
                patch.object(server, "TranscriberServer") as destination, \
                patch.object(server, "webbrowser") as browser:
            self.assertEqual(server.main(["--check-delivery", "--abs-url", "https://abs.example.test"]), 1)
            check.assert_called_once_with("https://abs.example.test")
            listener.assert_not_called()
            destination.assert_not_called()
            browser.open.assert_not_called()


if __name__ == "__main__":
    unittest.main()
