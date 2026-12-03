import contextlib
import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import call, patch

import ci


class CIDriverTests(unittest.TestCase):
    def setUp(self):
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.stdout))
        self.enterContext(contextlib.redirect_stderr(self.stderr))
        self.enterContext(patch.dict(os.environ))
        for key in ("NO_COLOR", "TERM", "GITHUB_ACTIONS"):
            os.environ.pop(key, None)

    def test_interactive_result_uses_green_or_red_and_resets(self):
        for code, color, status in ((0, 32, "PASS"), (7, 31, "FAIL"), (130, 31, "FAIL")):
            with self.subTest(code=code), patch.object(self.stdout, "isatty", return_value=True), \
                    patch.object(ci.sys, "platform", "win32"), \
                    patch.object(ci, "windows_vt", return_value=contextlib.nullcontext(True)) as enable:
                self.stdout.seek(0)
                self.stdout.truncate()
                ci.print_result(code)
                enable.assert_called_once_with(self.stdout)
                self.assertEqual(self.stdout.getvalue(),
                                 f"\x1b[{color}mRESULT: {status} (exit code {code})\x1b[0m\n")

    def test_plain_output_for_redirected_or_unsupported_console(self):
        ci.print_result(0)
        with patch.object(self.stdout, "isatty", return_value=True), \
                patch.object(ci.sys, "platform", "win32"), \
                patch.object(ci, "windows_vt", return_value=contextlib.nullcontext(False)):
            ci.print_result(1)
        self.assertEqual(self.stdout.getvalue(), "RESULT: PASS (exit code 0)\nRESULT: FAIL (exit code 1)\n")

    def test_color_opt_out_and_github_actions(self):
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            ci.print_result(0)
            with patch.dict(os.environ, {"NO_COLOR": "1"}):
                ci.print_result(1)
            with patch.dict(os.environ, {"TERM": "dumb"}):
                ci.print_result(130)
        self.assertEqual(self.stdout.getvalue(), "\x1b[32mRESULT: PASS (exit code 0)\x1b[0m\n"
                         "RESULT: FAIL (exit code 1)\nRESULT: FAIL (exit code 130)\n")

    def test_fresh_checkout_targets_pinned_commit_and_preserves_existing_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            remote = root / "remote"
            remote.mkdir()
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=remote, text=True).strip()
            git("init")
            git("config", "user.email", "ci@example.invalid")
            git("config", "user.name", "CI fixture")
            git("config", "core.autocrlf", "false")
            (remote / "contract.py").write_bytes(b"version = 1\n")
            git("add", "contract.py")
            git("commit", "-m", "Pinned contract")
            pinned = git("rev-parse", "HEAD")
            (remote / "contract.py").write_bytes(b"version = 2\n")
            git("commit", "-am", "New upstream revision")
            work = root / "work"
            work.mkdir()
            with patch.object(ci, "UPSTREAM_URL", str(remote)), patch.object(ci, "UPSTREAM_SHA", pinned):
                ci.prepare_contract(work)
                checkout = work / ".upstream"
                self.assertEqual((checkout / "contract.py").read_bytes(), b"version = 1\n")
                self.assertEqual(ci.output("git", "rev-parse", "HEAD", cwd=checkout), pinned)
                self.assertEqual(ci.output("git", "config", "--local", "core.autocrlf", cwd=checkout), "false")
                ci.prepare_contract(work)
                (checkout / "contract.py").write_bytes(b"local changes\n")
                with self.assertRaisesRegex(ValueError, "contains local changes"):
                    ci.prepare_contract(work)
                self.assertEqual((checkout / "contract.py").read_bytes(), b"local changes\n")

    def test_core_uses_pinned_contract_and_expected_checks(self):
        with patch.object(ci, "prepare_contract") as prepare, patch.object(ci, "run") as run, \
                patch.object(ci, "require_node"), patch.object(ci, "npm_command", return_value="npm-test"):
            self.assertEqual(ci.execute("core", ci.core_steps()), 0)
        prepare.assert_called_once_with()
        self.assertEqual(run.call_args_list, [
            call(sys.executable, "-m", "pip", "install", "--only-binary=:all:", "-r", "requirements-delivery.txt"),
            call("npm-test", "install", "--ignore-scripts", "--no-audit", "--no-fund",
                 cwd=ci.ROOT / "delivery_renderer"),
            call("npm-test", "install", "--ignore-scripts", "--no-audit", "--no-fund",
                 cwd=ci.ROOT / ".upstream" / "transcriber" / "stem" / "delivery_renderer"),
            call(sys.executable, "-m", "compileall", "-q", "app.py", "heavy.py", "companions.py", "epub_inventory.py", "epub_alignment.py", "epub_assets.py", "epub_timing.py", "epub_enrichment.py", "epub_delivery.py", "epub_vector.py", "visual_review.py",
                 "ci.py", "test_suite.py", *(str(path.relative_to(ci.ROOT)) for path in ci.test_paths("core"))),
            call(sys.executable, "test_suite.py", "core"),
        ])

    def test_renderer_uses_install_policy_and_real_smoke(self):
        with patch.object(ci, "output", return_value="v24.11.0"), \
                patch.object(ci.shutil, "which", return_value="npm-test"), \
                patch.object(ci, "run") as run:
            self.assertEqual(ci.execute("renderer", ci.renderer_steps()), 0)
        self.assertEqual(run.call_args_list, [
            call("npm-test", "install", "--ignore-scripts", "--no-audit", "--no-fund",
                 cwd=ci.ROOT / "stem" / "renderer"),
            call(sys.executable, "-m", "unittest", "discover", "-s", "tests",
                 "-p", "test_stem_qualify_render.py", "-v"),
            call(sys.executable, "-m", "stem.renderer_smoke"),
        ])

    def test_renderer_only_prepares_shared_engine(self):
        order = []
        with patch.object(ci, "require_python"), \
                patch.object(ci, "prepare_contract", side_effect=lambda: order.append("contract")), \
                patch.object(ci, "renderer_steps", return_value=[
                    ("node", lambda: order.append("node")),
                    ("render", lambda: order.append("render")),
                ]):
            self.assertEqual(ci.main(["renderer"]), 0)
        self.assertEqual(order, ["node", "contract", "render"])

    def test_default_runs_core_only(self):
        order = []
        with patch.object(ci, "require_python"), \
                patch.object(ci, "core_steps", return_value=[("core", lambda: order.append("core"))]), \
                patch.object(ci, "stem_steps") as stem, patch.object(ci, "renderer_steps") as renderer:
            self.assertEqual(ci.main([]), 0)
        self.assertEqual(order, ["core"])
        stem.assert_not_called()
        renderer.assert_not_called()
        self.assertIn("Checks: 2 passed, 0 failed, 0 skipped", self.stdout.getvalue())

    def test_all_runs_three_suites_in_order(self):
        order = []
        with patch.object(ci, "require_python"), \
                patch.object(ci, "core_steps", return_value=[("core", lambda: order.append("core"))]), \
                patch.object(ci, "stem_steps", return_value=[("stem", lambda: order.append("stem"))]), \
                patch.object(ci, "renderer_steps", return_value=[("renderer", lambda: order.append("renderer"))]):
            self.assertEqual(ci.main(["all"]), 0)
        self.assertEqual(order, ["core", "stem", "renderer"])

    def test_stem_only_prepares_contract_and_runs_dormant_tests(self):
        with patch.object(ci, "require_python"), patch.object(ci, "prepare_contract") as prepare, \
                patch.object(ci, "run") as run, patch.object(ci, "core_steps") as core:
            self.assertEqual(ci.main(["stem"]), 0)
        prepare.assert_called_once_with()
        core.assert_not_called()
        self.assertEqual(run.call_args_list, [
            call(sys.executable, "-m", "compileall", "-q", "stem",
                 *(str(path.relative_to(ci.ROOT)) for path in ci.test_paths("stem"))),
            call(sys.executable, "-m", "stem.corpus_model"),
            call(sys.executable, "test_suite.py", "stem"),
        ])

    def test_test_selection_is_exhaustive_and_disjoint(self):
        core = set(ci.test_paths("core"))
        stem = set(ci.test_paths("stem"))
        self.assertFalse(core & stem)
        self.assertEqual(core | stem, set((ci.ROOT / "tests").glob("test_*.py")))
        self.assertTrue(all(path.name.startswith("test_stem") for path in stem))
        self.assertTrue(all(not path.name.startswith("test_stem") for path in core))

    def test_core_failure_is_propagated_and_stops_all(self):
        with patch.object(ci, "require_python"), \
                patch.object(ci, "prepare_contract", side_effect=subprocess.CalledProcessError(7, ["test"])), \
                patch.object(ci, "run") as run:
            self.assertEqual(ci.main(["all"]), 7)
        run.assert_not_called()
        summary = self.stdout.getvalue().split("CI SUMMARY (all)", 1)[1]
        self.assertRegex(summary, r"Pinned transcript contract\s+FAIL")
        self.assertRegex(summary, r"Real SVG and PNG smoke\s+SKIP")
        self.assertIn("Checks: 1 passed, 1 failed, 13 skipped", summary)
        self.assertIn("RESULT: FAIL (exit code 7)", summary)

    def test_wrong_node_version_rejected_before_install(self):
        with patch.object(ci, "require_python"), \
                patch.object(ci, "output", return_value="v22.1.0"), patch.object(ci, "run") as run:
            self.assertEqual(ci.main(["renderer"]), 1)
        run.assert_not_called()
        summary = self.stdout.getvalue().split("CI SUMMARY (renderer)", 1)[1]
        self.assertIn("CI requires Node.js 24; found v22.1.0", summary)
        self.assertIn("Checks: 1 passed, 1 failed, 4 skipped", summary)
        self.assertNotIn("[Core]", summary)

    def test_python_failure_skips_all_selected_checks(self):
        with patch.object(ci, "require_python", side_effect=ValueError("Wrong Python")), \
                patch.object(ci, "prepare_contract") as prepare:
            self.assertEqual(ci.main(["core"]), 1)
        prepare.assert_not_called()
        self.assertIn("Checks: 0 passed, 1 failed, 7 skipped", self.stdout.getvalue())
        self.assertIn("Failure: Wrong Python", self.stdout.getvalue())

    def test_interrupt_reports_failed_and_skipped_checks(self):
        with patch.object(ci, "require_python"), \
                patch.object(ci, "prepare_contract", side_effect=KeyboardInterrupt), \
                patch.object(ci, "run") as run:
            self.assertEqual(ci.main(["core"]), 130)
        run.assert_not_called()
        self.assertIn("Checks: 1 passed, 1 failed, 6 skipped", self.stdout.getvalue())
        self.assertIn("Failure: Interrupted by user", self.stdout.getvalue())
        self.assertIn("RESULT: FAIL (exit code 130)", self.stdout.getvalue())

    def test_core_only_does_not_run_or_report_renderer(self):
        with patch.object(ci, "require_python"), patch.object(ci, "prepare_contract"), \
                patch.object(ci, "run") as run, patch.object(ci, "renderer_steps") as renderer, \
                patch.object(ci, "require_node"), patch.object(ci, "npm_command", return_value="npm-test"):
            self.assertEqual(ci.main(["core"]), 0)
        renderer.assert_not_called()
        self.assertEqual(run.call_count, 5)
        self.assertIn("Checks: 8 passed, 0 failed, 0 skipped", self.stdout.getvalue())
        self.assertNotIn("[Renderer]", self.stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
