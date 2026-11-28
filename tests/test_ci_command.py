import os
from pathlib import Path
import signal
import subprocess
import sys
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci-command.py"


class CiCommandTests(unittest.TestCase):
    def run_command(self, seconds, code, **kwargs):
        env = {key: value for key, value in os.environ.items() if key != "FITBAUS_CI_DEADLINE"}
        return subprocess.run([sys.executable, str(SCRIPT), str(seconds), sys.executable, "-c", code],
                              env=env, capture_output=True, text=True, timeout=10, **kwargs)

    def test_stdin_closed_and_exit_status_preserved(self):
        result = self.run_command(2, "import sys; assert sys.stdin.read() == ''; sys.exit(7)", input="unused")
        self.assertEqual(result.returncode, 7, result.stderr)

    def test_timeout_kills_children_that_inherit_output(self):
        code = ("import signal, subprocess, sys, time; "
                "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                "time.sleep(60)")
        result = self.run_command(1, code)
        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertIn("timed out", result.stderr)

    def test_interrupt_terminates_running_command(self):
        env = {key: value for key, value in os.environ.items() if key != "FITBAUS_CI_DEADLINE"}
        code = "import time; print('ready', flush=True); time.sleep(60)"
        with subprocess.Popen([sys.executable, str(SCRIPT), "30", sys.executable, "-c", code],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            try:
                self.assertEqual(process.stdout.readline().strip(), "ready")
                process.send_signal(signal.SIGINT)
                _, stderr = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 130, stderr)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
