import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def default_work_dir(root, env):
    override = env.get("FITBAUS_HEAVY_WORK_DIR")
    if override:
        return Path(override).expanduser().resolve()
    candidates = (
        root.parent / "fitbaus-heavy-transcriber" / "work",
        root / "legacy-heavy" / "work",
        root / "work",
    )
    return next((path for path in candidates if path.is_dir()), root / "work").resolve()


def launch(argv=None, *, root=ROOT, env=None, entrypoint=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if env is None else env
    work = default_work_dir(root, env)
    if entrypoint is None:
        if sys.version_info[:2] != (3, 12):
            print("GPU Workbench requires Python 3.12. Check FITBAUS_HEAVY_PYTHON.", file=sys.stderr)
            return 1
        sys.path.insert(0, str(root))
        from transcriber.workbench.server import main
        from transcriber.gpu_ownership import launch as launch_gpu

        def entrypoint(arguments, *, default_work_dir):
            if any(arg in ("-h", "--help") for arg in arguments):
                return main(arguments, default_work_dir=default_work_dir)
            if not any(arg == "--work-dir" or arg.startswith("--work-dir=") for arg in arguments):
                arguments = [*arguments, "--work-dir", str(default_work_dir)]
            return launch_gpu("heavy", arguments)
    if not any(arg in ("-h", "--help") for arg in argv):
        if not any(arg == "--work-dir" or arg.startswith("--work-dir=") for arg in argv):
            print(f"Workbench data: {work}", flush=True)
    return entrypoint(argv, default_work_dir=work)


if __name__ == "__main__":
    raise SystemExit(launch())
