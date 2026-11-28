import os
import signal
import subprocess
import sys
import time


class Interrupted(Exception):
    def __init__(self, signum):
        self.signum = signum


def interrupt(signum, frame):
    raise Interrupted(signum)


def stop_group(process):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            break
        if sig == signal.SIGTERM:
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


def run(seconds, command):
    deadline = os.environ.get("FITBAUS_CI_DEADLINE")
    if deadline is not None:
        seconds = min(seconds, float(deadline) - time.monotonic())
    if seconds <= 0:
        print("CI verification deadline exceeded", file=sys.stderr, flush=True)
        return 124
    process = None
    signal.signal(signal.SIGINT, interrupt)
    signal.signal(signal.SIGTERM, interrupt)
    try:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True)
        return process.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        print(f"CI command timed out after {seconds:g}s", file=sys.stderr, flush=True)
        result = 124
    except Interrupted as error:
        print("CI command interrupted", file=sys.stderr, flush=True)
        result = 128 + error.signum
    except OSError as error:
        print(f"CI command could not start: {error.strerror}", file=sys.stderr, flush=True)
        return 1
    finally:
        if process is not None:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            stop_group(process)
    return result


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(2)
    result = run(int(sys.argv[1]), sys.argv[2:])
    sys.exit(result if result >= 0 else 128 - result)
