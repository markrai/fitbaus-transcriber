import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "launch-heavy.py"
SPEC = importlib.util.spec_from_file_location("heavy_launcher", SCRIPT)
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


class HeavyLauncherTests(unittest.TestCase):
    def test_existing_checkpoints_take_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "fitbaus-transcriber"
            root.mkdir()
            self.assertEqual(launcher.default_work_dir(root, {}), root / "work")
            local = root / "legacy-heavy" / "work"
            local.mkdir(parents=True)
            self.assertEqual(launcher.default_work_dir(root, {}), local)
            sibling = root.parent / "fitbaus-heavy-transcriber" / "work"
            sibling.mkdir(parents=True)
            self.assertEqual(launcher.default_work_dir(root, {}), sibling)
            self.assertEqual(launcher.default_work_dir(root, {
                "FITBAUS_HEAVY_WORK_DIR": str(root / "other work")}), root / "other work")

    def test_forwards_arguments_and_exit_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            calls = []

            def entrypoint(argv, *, default_work_dir):
                calls.append((argv, default_work_dir))
                return 17

            args = ["--work-dir", str(root / "custom work"), "--port", "8781",
                    "--ssh-host", "user@server", "--remote-dir", "/path with spaces"]
            self.assertEqual(launcher.launch(args, root=root, env={}, entrypoint=entrypoint), 17)
            self.assertEqual(calls, [(args, root / "work")])
            self.assertFalse((root / "work").exists())

    def test_help_does_not_create_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            calls = []
            launcher.launch(["--help"], root=root, env={},
                            entrypoint=lambda args, **kwargs: calls.append(args))
            self.assertEqual(calls, [["--help"]])
            self.assertEqual(list(root.iterdir()), [])


@unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "requires a POSIX shell")
class HeavyShellTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="fitbaus launcher ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "checkout"
        self.root.mkdir()
        shutil.copyfile(SCRIPT.parents[1] / "heavy.sh", self.root / "heavy.sh")
        self.bin = self.root.parent / "bin"
        self.bin.mkdir()
        self.home = self.root.parent / "home"
        self.config = self.home / "Library" / "Application Support" / "FitBaus" / "narrator.json"
        self.config.parent.mkdir(parents=True)
        self.log = self.root.parent / "launch.log"
        self.env = {
            **os.environ, "HOME": str(self.home), "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "TEST_SYSTEM": "Darwin", "TEST_MACHINE": "arm64", "TEST_PYTHON": sys.executable,
            "TEST_LOG": str(self.log), "TEST_PROBE_STATUS": "0",
        }
        for key in ("FITBAUS_HEAVY_PYTHON", "FITBAUS_NARRATOR_CONFIG", "BASH_ENV", "ENV"):
            self.env.pop(key, None)
        self.executable(self.bin / "uname", '#!/bin/sh\ncase "$1" in -s) echo "$TEST_SYSTEM";; -m) echo "$TEST_MACHINE";; *) exit 1;; esac\n')
        self.executable(self.bin / "plutil", '''#!/bin/sh
exec "$TEST_PYTHON" -c 'import json, sys; value = json.load(open(sys.argv[-1]))[sys.argv[2]]; assert isinstance(value, str); sys.stdout.write(value)' "$@"
''')

    def executable(self, path, contents):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
        path.chmod(0o700)
        return path

    def runtime(self, path):
        return self.executable(path, '''#!/bin/sh
if [ "$1" = "-I" ]; then exit "$TEST_PROBE_STATUS"; fi
printf '%s\n' "$0" "$@" > "$TEST_LOG"
exit 17
''')

    def configure(self, runtime, backend="mlx", path=None):
        path = path or self.config
        path.write_text(json.dumps({"backend": backend, "python": str(runtime)}), encoding="utf-8")

    def launch(self, *args):
        return subprocess.run(["bash", str(self.root / "heavy.sh"), *args], env=self.env,
                              capture_output=True, text=True, timeout=10)

    def assert_launch(self, runtime, *args):
        result = self.launch(*args)
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertEqual(self.log.read_text().splitlines(),
                         [str(runtime), "-B", str(self.root / "scripts" / "launch-heavy.py"), *args])

    def test_mac_discovers_configured_runtime_and_forwards_arguments(self):
        runtime = self.runtime(self.home / "MLX environment" / "bin" / "python")
        self.configure(runtime)
        self.assert_launch(runtime, "--port", "8781", "--work-dir", "/private/work with spaces")

    def test_mac_honors_config_override(self):
        runtime = self.runtime(self.home / "other env" / "bin" / "python")
        config = self.home / "custom narrator.json"
        self.configure(runtime, path=config)
        self.env["FITBAUS_NARRATOR_CONFIG"] = str(config)
        self.assert_launch(runtime, "--no-browser")

    def test_explicit_runtime_wins_without_config(self):
        runtime = self.runtime(self.home / "explicit" / "bin" / "python")
        self.env["FITBAUS_HEAVY_PYTHON"] = str(runtime)
        self.assert_launch(runtime, "--help")

    def test_mac_does_not_fall_back_to_cuda_environment(self):
        self.runtime(self.root / ".venv" / "bin" / "python")
        result = self.launch()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Private macOS Narrator configuration", result.stderr)
        self.assertFalse(self.log.exists())

    def test_invalid_backend_runtime_and_probe_fail_closed(self):
        runtime = self.runtime(self.home / "mlx" / "bin" / "python")
        for path, backend, status, message in (
            (runtime, "cuda", "0", "MLX backend"),
            ("relative/python", "mlx", "0", "absolute executable"),
            (str(runtime) + "\n", "mlx", "0", "absolute executable"),
            (self.home / "missing", "mlx", "0", "absolute executable"),
            (runtime, "mlx", "1", "native arm64 Python 3.12"),
        ):
            with self.subTest(path=path, backend=backend, status=status):
                self.configure(path, backend)
                self.env["TEST_PROBE_STATUS"] = status
                result = self.launch()
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertFalse(self.log.exists())

    def test_malformed_and_oversized_config_rejected(self):
        for contents in ("not json", " " * 16385):
            self.config.write_text(contents, encoding="utf-8")
            result = self.launch()
            self.assertEqual(result.returncode, 1)
            self.assertFalse(self.log.exists())

    def test_non_native_mac_fails_with_actionable_error(self):
        self.env["TEST_MACHINE"] = "x86_64"
        result = self.launch()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Native Apple Silicon terminal", result.stderr)
        self.assertFalse(self.log.exists())

    def test_linux_preserves_existing_discovery_order(self):
        self.env["TEST_SYSTEM"] = "Linux"
        local = self.runtime(self.root / ".venv" / "bin" / "python")
        self.assert_launch(local)
        legacy = self.runtime(self.root / "legacy-heavy" / ".venv" / "bin" / "python")
        self.assert_launch(legacy)
        sibling = self.runtime(self.root.parent / "fitbaus-heavy-transcriber" / ".venv" / "bin" / "python")
        self.assert_launch(self.root / ".." / "fitbaus-heavy-transcriber" / ".venv" / "bin" / "python")


if __name__ == "__main__":
    unittest.main()
