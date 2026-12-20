import importlib.util
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("macos_builder", ROOT / "scripts" / "build-macos-workbench.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class LauncherTests(unittest.TestCase):
    def args(self, work, *extra):
        return builder.parser().parse_args(["--python", sys.executable, "--work-dir", str(work),
                                            "--abs-url", "http://example.test:13378", "--identity", "-", *extra])

    def test_configuration_preserves_venv_and_scope_without_credentials(self):
        with tempfile.TemporaryDirectory() as work:
            args = self.args(work, "--ssh-host", "vega", "--remote-dir", "/srv/compose")
            value = builder.configuration(args)
            self.assertEqual(value["python"], str(Path(sys.executable)))
            self.assertEqual(value["work_dir"], work)
            self.assertEqual(value["ssh_host"], "vega")
            self.assertEqual(value["remote_dir"], "/srv/compose")
            self.assertEqual(value["port"], 8780)
            self.assertNotIn("token", value)
            self.assertNotIn("password", value)

    def test_reject_credential_bearing_urls_and_invalid_ports(self):
        with tempfile.TemporaryDirectory() as work:
            for extra in (["--abs-url", "http://user:password@example.test"],
                          ["--abs-url", "http://example.test?token=secret"],
                          ["--port", "0"], ["--ssh-host=-bad"]):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    builder.configuration(self.args(work, *extra))

    def test_cli_rejects_option_like_ssh_host(self):
        from contextlib import redirect_stderr
        from io import StringIO
        with tempfile.TemporaryDirectory() as work, redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit) as error:
                self.args(work, "--ssh-host", "-bad")
            self.assertEqual(error.exception.code, 2)

    def test_bundle_identity_and_privacy_description(self):
        info = plistlib.loads(plistlib.dumps(builder.info(builder.BUNDLE_ID)))
        self.assertEqual(info["CFBundleIdentifier"], "com.fitbaus.workbench")
        self.assertEqual(info["CFBundlePackageType"], "APPL")
        self.assertTrue(info["LSUIElement"])
        self.assertIn("Audiobookshelf", info["NSLocalNetworkUsageDescription"])
        self.assertEqual(builder.info("com.fitbaus.workbench.qualification")["CFBundleIdentifier"],
                         "com.fitbaus.workbench.qualification")
        with self.assertRaises(ValueError):
            builder.info("com.other.app")
