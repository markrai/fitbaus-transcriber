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

    def rewrite(self, directory, owner):
        (directory / "owner.json").write_text(json.dumps(owner), encoding="utf-8")

    @unittest.skipIf(gpu_ownership.fcntl is None, "recovery needs POSIX file locks")
    def test_recover_releases_only_reservations_from_an_earlier_start_of_this_host(self):
        self.assertEqual(recover(self.root), {"recovered": False, "reserved": False})
        with patch.object(gpu_ownership, "boot_identity", return_value="boot-a"):
            directory, owner = acquire("narrator", self.root)
            self.assertEqual((owner["boot_id"], owner["host"]), ("boot-a", gpu_ownership.host_identity()))
            with self.assertRaisesRegex(GpuOwnershipError, "held by narrator"):
                recover(self.root)
        self.assertTrue(status(self.root)["reserved"])
        with patch.object(gpu_ownership, "boot_identity", return_value="boot-b"):
            self.assertEqual(recover(self.root), {"recovered": True, "role": "narrator", "reason": "restarted"})
        self.assertFalse(status(self.root)["reserved"])

    @unittest.skipIf(gpu_ownership.fcntl is None, "recovery needs POSIX file locks")
    def test_recover_ignores_clocks_entirely(self):
        with patch.object(gpu_ownership, "boot_identity", return_value="boot-a"):
            directory, owner = acquire("heavy", self.root)
            os.utime(directory / "owner.json", (1, 1))  # written "before" any plausible boot time
            with self.assertRaisesRegex(GpuOwnershipError, "nothing was recovered"):
                recover(self.root)
        self.assertTrue(directory.exists())

    @unittest.skipIf(gpu_ownership.fcntl is None, "recovery needs POSIX file locks")
    def test_recover_refuses_other_hosts_platforms_legacy_and_unknown_boots(self):
        with patch.object(gpu_ownership, "boot_identity", return_value="boot-a"):
            directory, owner = acquire("heavy", self.root)
        legacy = {key: owner[key] for key in ("role", "supervisor_pid", "platform", "token")}
        cases = [{**owner, "host": "another-host"}, {**owner, "platform": "another-platform"},
                 {**owner, "boot_id": None}, legacy]
        for value in cases:
            with self.subTest(value=sorted(value.items())):
                self.rewrite(directory, value)
                self.assertTrue(status(self.root)["reserved"])
                with patch.object(gpu_ownership, "boot_identity", return_value="boot-b"):
                    with self.assertRaisesRegex(GpuOwnershipError, "nothing was recovered"):
                        recover(self.root)
                self.assertTrue(directory.exists())
        self.rewrite(directory, owner)
        with patch.object(gpu_ownership, "boot_identity", return_value=None):
            with self.assertRaisesRegex(GpuOwnershipError, "cannot prove"):
                recover(self.root)
        (directory / "owner.json").write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(GpuOwnershipError, "unreadable"):
            recover(self.root)
        for bad in ({**owner, "boot_id": 7}, {**owner, "host": ""}, {**owner, "boot_id": "x" * 65}):
            self.rewrite(directory, bad)
            self.assertIsNone(status(self.root)["owner"])
        self.assertTrue(directory.exists())

    @unittest.skipIf(gpu_ownership.fcntl is None, "recovery needs POSIX file locks")
    def test_concurrent_recoveries_are_serialised(self):
        with patch.object(gpu_ownership, "boot_identity", return_value="boot-a"):
            directory, owner = acquire("heavy", self.root)
        lock = os.open(self.root / "recovery.lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, lock)
        gpu_ownership.fcntl.flock(lock, gpu_ownership.fcntl.LOCK_EX)
        with patch.object(gpu_ownership, "boot_identity", return_value="boot-b"):
            with self.assertRaisesRegex(GpuOwnershipError, "in progress"):
                recover(self.root)
            self.assertTrue(directory.exists())
            gpu_ownership.fcntl.flock(lock, gpu_ownership.fcntl.LOCK_UN)
            self.assertTrue(recover(self.root)["recovered"])

    def test_recover_never_infers_staleness_from_processes_or_unsupported_systems(self):
        directory, owner = acquire("heavy", self.root)
        self.rewrite(directory, {**owner, "supervisor_pid": 2 ** 22 + 1})
        with patch.object(gpu_ownership, "boot_identity", return_value=None), \
                patch.object(gpu_ownership.os, "kill") as kill:
            with self.assertRaisesRegex(GpuOwnershipError, "nothing was recovered"):
                recover(self.root)
            kill.assert_not_called()
        with patch.object(gpu_ownership, "fcntl", None), patch.object(gpu_ownership, "boot_identity",
                                                                       return_value="boot-b"):
            with self.assertRaisesRegex(GpuOwnershipError, "cannot prove"):
                recover(self.root)
        self.assertTrue(directory.exists())

    def test_boot_identity_is_clock_free_and_validated(self):
        value = gpu_ownership.boot_identity()
        if sys.platform in ("darwin", "linux"):
            self.assertRegex(value, r"^[0-9A-Za-z-]{1,64}$")
        else:
            self.assertIsNone(value)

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
