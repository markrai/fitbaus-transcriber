import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOC = re.compile(r"^TOC: (?:[1-9]|1[0-2])/(?:[1-9]|[12][0-9]|3[01])/\d{4} - (?:[1-9]|1[0-2]):[0-5]\d (?:AM|PM)$")


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "Linux Bash required")
class CICompletionTests(unittest.TestCase):
    def invoke(self, *args, env=None):
        environment = os.environ.copy()
        environment.pop("FITBAUS_CI_TOC_SUPPRESS", None)
        environment.update(env or {})
        return subprocess.run([shutil.which("bash"), str(ROOT / "ci.sh"), *args],
                              env=environment, text=True, capture_output=True, timeout=10)

    def assert_completion(self, result, code):
        self.assertEqual(result.returncode, code, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(sum(line.startswith("TOC: ") for line in lines), 1)
        self.assertRegex(lines[-1], TOC)

    def test_help_and_invalid_arguments(self):
        self.assert_completion(self.invoke("--help"), 0)
        self.assert_completion(self.invoke("bad-mode"), 2)
        self.assert_completion(self.invoke("tests", "extra"), 2)

    def test_suppressed_child(self):
        result = self.invoke("--help", env={"FITBAUS_CI_TOC_SUPPRESS": "1"})
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("TOC:", result.stdout)

    def test_outer_summary_reports_once_and_keeps_status(self):
        with tempfile.TemporaryDirectory() as directory:
            stub = Path(directory) / "bash"
            stub.write_text("#!/bin/sh\n"
                            'test "$FITBAUS_CI_TOC_SUPPRESS" = 1 || exit 99\n'
                            'case "$2" in\n'
                            'tests) exit "$TEST_STATUS" ;;\n'
                            'container) exit "$CONTAINER_STATUS" ;;\n'
                            '*) exit 98 ;;\n'
                            "esac\n", encoding="utf-8")
            stub.chmod(0o755)
            for tests, container, expected in ((0, 0, 0), (1, 0, 1), (0, 1, 1), (130, 0, 130)):
                with self.subTest(tests=tests, container=container):
                    result = self.invoke("all", env={
                        "PATH": directory + os.pathsep + os.environ["PATH"],
                        "TEST_STATUS": str(tests), "CONTAINER_STATUS": str(container),
                    })
                    self.assert_completion(result, expected)
                    if tests != 130:
                        self.assertIn("PASS  tests" if tests == 0 else "FAIL  tests", result.stdout)
                        self.assertIn("PASS  container" if container == 0 else "FAIL  container", result.stdout)

    def test_full_dispatch_and_single_result(self):
        with tempfile.TemporaryDirectory() as directory:
            stub = Path(directory) / "bash"
            log = Path(directory) / "calls"
            stub.write_text("#!/bin/sh\n"
                            'test "$FITBAUS_CI_TOC_SUPPRESS" = 1 || exit 99\n'
                            'printf "%s\\n" "$2" >> "$CI_CALLS"\n'
                            'case "$2" in\n'
                            'stem) exit "$STEM_STATUS" ;;\n'
                            'container) exit "$CONTAINER_STATUS" ;;\n'
                            'tests|workbench|renderer) exit 0 ;;\n'
                            '*) exit 98 ;;\n'
                            'esac\n', encoding="utf-8")
            stub.chmod(0o755)
            for stem, container, expected, calls in (
                (0, 0, 0, ["tests", "container", "workbench", "stem", "renderer"]),
                (7, 0, 1, ["tests", "container", "workbench", "stem", "renderer"]),
                (0, 143, 143, ["tests", "container"]),
            ):
                with self.subTest(stem=stem, container=container):
                    log.write_text("", encoding="utf-8")
                    result = self.invoke("full", env={
                        "PATH": directory + os.pathsep + os.environ["PATH"],
                        "CI_CALLS": str(log), "STEM_STATUS": str(stem),
                        "CONTAINER_STATUS": str(container), "NO_COLOR": "1",
                    })
                    self.assert_completion(result, expected)
                    self.assertEqual(log.read_text().splitlines(), calls)
                    self.assertEqual(sum(line.startswith("RESULT: ") for line in result.stdout.splitlines()), 1)
                    self.assertIn(f"RESULT: {'PASS' if expected == 0 else 'FAIL'} (exit code {expected})", result.stdout)

    def test_optional_dispatch_preserves_native_suite_and_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            stub = Path(directory) / "bash"
            stub.write_text("#!/bin/sh\n"
                            'test "$FITBAUS_CI_TOC_SUPPRESS" = 1 || exit 99\n'
                            'test "$1" = legacy-heavy/ci.sh || exit 98\n'
                            'test "$2" = "$EXPECTED_SUITE" || exit 97\n'
                            'exit 7\n', encoding="utf-8")
            stub.chmod(0o755)
            for mode, suite in (("workbench", "core"), ("core", "core"),
                                ("stem", "stem"), ("renderer", "renderer")):
                with self.subTest(mode=mode):
                    result = self.invoke(mode, env={
                        "PATH": directory + os.pathsep + os.environ["PATH"],
                        "EXPECTED_SUITE": suite, "NO_COLOR": "1",
                    })
                    self.assert_completion(result, 7)
                    self.assertIn("RESULT: FAIL (exit code 7)", result.stdout)
