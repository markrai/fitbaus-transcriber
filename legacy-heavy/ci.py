import argparse
from contextlib import contextmanager, nullcontext
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

from test_suite import test_paths
from shared_checkout import canonical_root

ROOT = Path(__file__).resolve().parent


def run(*args, cwd=ROOT):
    print("+ " + shlex.join(args), flush=True)
    subprocess.run(args, cwd=cwd, check=True)


def output(*args, cwd=ROOT):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def require_python():
    if sys.version_info[:2] != (3, 12):
        raise ValueError(f"CI requires Python 3.12; found {sys.version.split()[0]}")
    print(f"Python {sys.version.split()[0]}", flush=True)


def prepare_contract():
    canonical_root()


def core_steps():
    return [
        ("[Core] Canonical transcript contract", prepare_contract),
        ("[Core] Delivery decoder dependency", lambda: run(
            sys.executable, "-m", "pip", "install", "--only-binary=:all:", "-r", "requirements-delivery.txt")),
        ("[Core] Delivery renderer Node.js 24", require_node),
        ("[Core] Delivery renderer dependencies", lambda: run(
            npm_command(), "install", "--ignore-scripts", "--no-audit", "--no-fund",
            cwd=ROOT.parent / "transcriber" / "enrichment" / "delivery_renderer")),
        ("[Core] Shared notation renderer dependencies", lambda: run(
            npm_command(), "install", "--ignore-scripts", "--no-audit", "--no-fund",
            cwd=ROOT.parent / "transcriber" / "stem" / "delivery_renderer")),
        ("[Core] Python compilation", lambda: run(
            sys.executable, "-m", "compileall", "-q", "app.py", "heavy.py", "companions.py", "epub_inventory.py", "epub_alignment.py", "epub_assets.py", "epub_timing.py", "epub_enrichment.py", "epub_delivery.py", "epub_vector.py", "visual_review.py",
            "ci.py", "test_suite.py", *(str(path.relative_to(ROOT)) for path in test_paths("core")))),
        ("[Core] Unit tests", lambda: run(sys.executable, "test_suite.py", "core")),
    ]


def stem_steps():
    return [
        ("[STEM] Python compilation", lambda: run(
            sys.executable, "-m", "compileall", "-q", str(ROOT.parent / "research" / "stem"),
            *(str(path.relative_to(ROOT)) for path in test_paths("stem")))),
        ("[STEM] Corpus validation", lambda: run(sys.executable, "-m", "stem.corpus_model")),
        ("[STEM] Unit tests", lambda: run(sys.executable, "test_suite.py", "stem")),
    ]


def npm_command():
    npm = shutil.which("npm.cmd" if sys.platform == "win32" else "npm")
    if not npm:
        raise ValueError("npm must be installed and on PATH")
    return npm


def require_node():
    version = output("node", "--version")
    if not re.fullmatch(r"v24\.\d+\.\d+", version):
        raise ValueError(f"CI requires Node.js 24; found {version}")
    print(f"Node.js {version}", flush=True)
    npm_command()


def renderer_steps():
    return [
        ("[Renderer] Node.js 24 and npm", require_node),
        ("[Renderer] Install dependencies", lambda: run(
            npm_command(), "install", "--ignore-scripts", "--no-audit", "--no-fund",
            cwd=ROOT.parent / "research" / "stem" / "renderer")),
        ("[Renderer] Policy tests", lambda: run(
            sys.executable, "-m", "unittest", "discover", "-s", "tests",
            "-p", "test_stem_qualify_render.py", "-v")),
        ("[Renderer] Real SVG and PNG smoke", lambda: run(sys.executable, "-m", "stem.renderer_smoke")),
    ]


@contextmanager
def windows_vt(stream):
    import ctypes
    from ctypes import wintypes
    import msvcrt

    try:
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(stream.fileno()))
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        get_mode = kernel.GetConsoleMode
        get_mode.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        get_mode.restype = wintypes.BOOL
        set_mode = kernel.SetConsoleMode
        set_mode.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        set_mode.restype = wintypes.BOOL
        mode = wintypes.DWORD()
        enabled = bool(get_mode(handle, ctypes.byref(mode))
                       and set_mode(handle, mode.value | 0x0004))
    except (OSError, ValueError, AttributeError):
        enabled = False
    try:
        yield enabled
    finally:
        if enabled:
            set_mode(handle, mode.value)


def print_result(code):
    line = f"RESULT: {'PASS' if code == 0 else 'FAIL'} (exit code {code})"
    interactive = sys.stdout.isatty()
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb" or (
            not interactive and os.environ.get("GITHUB_ACTIONS") != "true"):
        print(line)
        return
    support = windows_vt(sys.stdout) if interactive and sys.platform == "win32" else nullcontext(True)
    with support as enabled:
        color = "\x1b[32m" if code == 0 else "\x1b[31m"
        print(f"{color}{line}\x1b[0m" if enabled else line, flush=True)


def print_summary(suite, results, elapsed, code, reason):
    width = max(len(label) for label, _, _ in results)
    counts = {status: sum(row[1] == status for row in results) for status in ("PASS", "FAIL", "SKIP")}
    print("\n" + "=" * 72)
    print(f"CI SUMMARY ({suite})")
    print("-" * 72)
    for label, status, duration in results:
        timing = f"{duration:.2f}s" if duration is not None else "-"
        print(f"{label:<{width}}  {status:>4}  {timing:>9}")
    print("-" * 72)
    print(f"Checks: {counts['PASS']} passed, {counts['FAIL']} failed, {counts['SKIP']} skipped")
    print(f"Elapsed: {elapsed:.2f}s")
    if reason:
        print(f"Failure: {reason}")
    if os.environ.get("FITBAUS_CI_TOC_SUPPRESS") != "1":
        print_result(code)
    print("=" * 72, flush=True)


def execute(suite, steps):
    started = time.monotonic()
    results = [(label, "SKIP", None) for label, _ in steps]
    code, reason = 0, None
    for index, (label, action) in enumerate(steps):
        print(label, flush=True)
        step_start = time.monotonic()
        try:
            action()
        except subprocess.CalledProcessError as error:
            code = error.returncode if error.returncode > 0 else 1
            reason = str(error)
        except (OSError, ValueError) as error:
            code, reason = 1, str(error)
        except KeyboardInterrupt:
            code, reason = 130, "Interrupted by user"
        results[index] = (label, "FAIL" if code else "PASS", time.monotonic() - step_start)
        if code:
            break
    print_summary(suite, results, time.monotonic() - started, code, reason)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the same checks as GitHub Actions")
    parser.add_argument("suite", choices=("all", "core", "stem", "renderer"), nargs="?", default="core")
    args = parser.parse_args(argv)
    steps = [("[Setup] Python 3.12", require_python)]
    if args.suite in ("all", "core"):
        steps.extend(core_steps())
    if args.suite == "stem":
        steps.append(("[STEM] Canonical transcript contract", prepare_contract))
    if args.suite in ("all", "stem"):
        steps.extend(stem_steps())
    if args.suite in ("all", "renderer"):
        renderer = renderer_steps()
        if args.suite == "renderer":
            renderer.insert(1, ("[Renderer] Canonical shared STEM engine", prepare_contract))
        steps.extend(renderer)
    return execute(args.suite, steps)


if __name__ == "__main__":
    raise SystemExit(main())
