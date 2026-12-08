import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from transcriber.gpu_ownership import (
    GpuOwnershipError, acquire, release, status, supervise, reservation_root, verify_worker,
)


class GpuOwnershipTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "gpu"

    def test_exclusive_acquisition_and_release(self):
        directory, owner = acquire("heavy", self.root)
        self.assertTrue(status(self.root)["reserved"])
        self.assertEqual(status(self.root)["owner"]["role"], "heavy")
        self.assertNotIn("token", status(self.root)["owner"])
        with self.assertRaisesRegex(GpuOwnershipError, "reserved by heavy"):
            acquire("narrator", self.root)
        release(directory, owner)
        directory, owner = acquire("narrator", self.root)
        release(directory, owner)
        self.assertFalse(status(self.root)["reserved"])

    def test_ambiguous_owner_is_never_stolen(self):
        directory = self.root / "gpu-reservation"
        directory.mkdir(parents=True)
        self.assertTrue(status(self.root)["reserved"])
        self.assertIsNone(status(self.root)["owner"])
        with self.assertRaises(GpuOwnershipError):
            acquire("heavy", self.root)
        self.assertTrue(directory.exists())

    def test_changed_owner_prevents_release(self):
        directory, owner = acquire("heavy", self.root)
        with self.assertRaises(GpuOwnershipError):
            release(directory, {**owner, "token": "f" * 64})
        self.assertTrue(status(self.root)["reserved"])
        release(directory, owner)

    def test_supervisor_holds_until_child_exit_and_preserves_code(self):
        directory = self.root / "gpu-reservation"
        script = ("import pathlib,sys,json,os;"
                  "p=pathlib.Path(sys.argv[1]);"
                  "assert p.is_dir();"
                  "v=json.loads((p/'owner.json').read_text());"
                  "assert v['token']==os.environ['FITBAUS_GPU_OWNER_TOKEN'];"
                  "sys.exit(17)")
        result = supervise("narrator", [sys.executable, "-c", script, str(directory)], root=self.root)
        self.assertEqual(result, 17)
        self.assertFalse(status(self.root)["reserved"])

    def test_launch_failure_releases_but_unreaped_child_retains(self):
        with patch("transcriber.gpu_ownership.subprocess.Popen", side_effect=OSError):
            with self.assertRaises(OSError):
                supervise("heavy", ["missing"], root=self.root)
        self.assertFalse(status(self.root)["reserved"])
        with patch("transcriber.gpu_ownership.subprocess.Popen") as popen:
            popen.return_value.wait.side_effect = [KeyboardInterrupt, KeyboardInterrupt]
            popen.return_value.poll.return_value = None
            with self.assertRaises(KeyboardInterrupt):
                supervise("heavy", ["worker"], root=self.root)
        self.assertTrue(status(self.root)["reserved"])

    def test_worker_requires_exact_token_and_role(self):
        directory, owner = acquire("heavy", self.root)
        with patch("transcriber.gpu_ownership.reservation_root", return_value=self.root):
            with patch.dict(os.environ, {"FITBAUS_GPU_OWNER_TOKEN": owner["token"]}):
                with self.assertRaises(GpuOwnershipError):
                    verify_worker("narrator")
            with patch.dict(os.environ, {"FITBAUS_GPU_OWNER_TOKEN": owner["token"]}):
                verify_worker("heavy")
                self.assertNotIn("FITBAUS_GPU_OWNER_TOKEN", os.environ)
        release(directory, owner)

    @unittest.skipIf(os.name == "nt", "WSL path simulation uses Linux Path")
    def test_wsl_resolves_windows_appdata_and_has_no_linux_fallback(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch("transcriber.gpu_ownership.is_wsl", return_value=True), \
             patch("transcriber.gpu_ownership.command_text", side_effect=[r"C:\Users\Test\AppData\Local", directory]):
            self.assertEqual(reservation_root(), Path(directory) / "FitBaus" / "gpu")
        with patch("transcriber.gpu_ownership.is_wsl", return_value=True), \
             patch("transcriber.gpu_ownership.command_text", side_effect=GpuOwnershipError("interop unavailable")):
            with self.assertRaises(GpuOwnershipError):
                reservation_root()


if __name__ == "__main__":
    unittest.main()
