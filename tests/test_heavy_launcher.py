import importlib.util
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


if __name__ == "__main__":
    unittest.main()
