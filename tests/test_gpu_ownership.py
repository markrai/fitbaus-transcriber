import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from transcriber import gpu_ownership
from transcriber.gpu_ownership import (
    GpuOwnershipError, acquire, recover, release, status, supervise, reservation_root, verify_worker,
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

    def test_recover_releases_only_provably_stale_reservations(self):
        self.assertEqual(recover(self.root), {"recovered": False, "reserved": False})
        directory, owner = acquire("narrator", self.root)
        with self.assertRaisesRegex(GpuOwnershipError, "held by narrator"):
            recover(self.root)
        self.assertTrue(status(self.root)["reserved"])
        written = (directory / "owner.json").stat().st_mtime
        with patch.object(gpu_ownership, "boot_time", return_value=int(written) + 60):
            self.assertEqual(recover(self.root), {"recovered": True, "role": "narrator", "reason": "restarted"})
        self.assertFalse(status(self.root)["reserved"])

    def test_recover_refuses_foreign_platforms_and_unreadable_owners(self):
        directory, owner = acquire("heavy", self.root)
        foreign = {**owner, "platform": "another-platform"}
        (directory / "owner.json").write_text(json.dumps(foreign), encoding="utf-8")
        with patch.object(gpu_ownership, "boot_time", return_value=2 ** 40):
            with self.assertRaises(GpuOwnershipError):
                recover(self.root)
        (directory / "owner.json").write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(GpuOwnershipError, "unreadable"):
            recover(self.root)
        self.assertTrue(directory.exists())

    def test_recover_never_infers_staleness_from_processes(self):
        directory, owner = acquire("heavy", self.root)
        (directory / "owner.json").write_text(json.dumps({**owner, "supervisor_pid": 2 ** 22 + 1}), encoding="utf-8")
        with patch.object(gpu_ownership, "boot_time", return_value=None), \
                patch.object(gpu_ownership.os, "kill") as kill:
            with self.assertRaisesRegex(GpuOwnershipError, "nothing was recovered"):
                recover(self.root)
            kill.assert_not_called()
        self.assertTrue(directory.exists())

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
