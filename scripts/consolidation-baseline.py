import argparse
from collections import defaultdict
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys

SCHEMA = "fitbaus.consolidation-baseline/v1"
MAX_ENTRIES = 200000
MAX_DEPTH = 24
CPU_GROUPS = frozenset(("queue", "background", "qualification", "models", "huggingface",
                        "notation", "visuals", "summary", "summaries", "pairing",
                        "notation-cache", "visual-delivery", "stem-relevance"))
GPU_GROUPS = frozenset(("enrichment", "delivery", "notation", "review", "stem-qualification"))
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def classify(role, name, is_directory):
    if role == "gpu" and is_directory and re.fullmatch(r"[0-9a-f]{64}", name):
        return "checkpoints"
    if role == "gpu" and name == "history.json" and not is_directory:
        return "history"
    if name in (CPU_GROUPS if role == "cpu" else GPU_GROUPS):
        return name
    return "other"


def inventory(root, role, *, limit=MAX_ENTRIES):
    if any(linked(path.lstat()) for path in (root, *root.parents)):
        raise ValueError("Data root must not traverse links or reparse points")
    if not root.is_dir():
        raise ValueError("Data root must be an existing directory")
    groups = defaultdict(lambda: {"files": 0, "directories": 0, "bytes": 0})
    entries = errors = skipped = depth_limited = 0
    stack = [(root, None, 0)]
    truncated = False
    while stack and not truncated:
        directory, group, depth = stack.pop()
        try:
            with os.scandir(directory) as children:
                for child in children:
                    if entries >= limit:
                        truncated = True
                        break
                    entries += 1
                    try:
                        info = child.stat(follow_symlinks=False)
                        if linked(info):
                            skipped += 1
                            continue
                        is_dir = stat.S_ISDIR(info.st_mode)
                        category = group if group is not None else classify(role, child.name, is_dir)
                        if is_dir:
                            groups[category]["directories"] += 1
                            if depth >= MAX_DEPTH:
                                depth_limited += 1
                            else:
                                stack.append((Path(child.path), category, depth + 1))
                        elif stat.S_ISREG(info.st_mode):
                            groups[category]["files"] += 1
                            groups[category]["bytes"] += info.st_size
                        else:
                            skipped += 1
                    except OSError:
                        errors += 1
        except OSError:
            errors += 1
    return {"groups": dict(sorted(groups.items())), "entries_seen": entries,
            "read_errors": errors, "skipped_special_or_links": skipped,
            "depth_limited": depth_limited, "entry_limit_reached": truncated,
            "complete": not (errors or skipped or depth_limited or truncated),
            "live_snapshot": True, "content_read": False, "atomic": False}


def command(args, cwd=None):
    try:
        result = subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=15, check=False)
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return None


def revision(root):
    if root is None:
        return None
    commit = command(["git", "rev-parse", "HEAD"], cwd=root)
    status = command(["git", "--no-optional-locks", "status", "--porcelain", "--untracked-files=no"], cwd=root)
    return {"commit": commit if commit and SHA.fullmatch(commit) else None,
            "tracked_dirty": None if status is None else bool(status)}


def packages():
    result = {}
    for name in ("faster-whisper", "ctranslate2", "Pillow", "av", "tokenizers", "huggingface-hub"):
        try:
            result[name] = version(name)
        except PackageNotFoundError:
            result[name] = None
    return result


def cuda_count():
    result = command([sys.executable, "-c", "import ctranslate2; print(ctranslate2.get_cuda_device_count())"])
    return int(result) if result is not None and re.fullmatch(r"[0-9]{1,5}", result) else None


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only C.0 baseline; no transcript or credential contents")
    parser.add_argument("--role", choices=("cpu", "gpu"), required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--repo-root", type=Path)
    parser.add_argument("--probe-cuda", action="store_true")
    args = parser.parse_args(argv)
    if args.probe_cuda and args.role != "gpu":
        parser.error("CUDA probe is GPU-only")
    try:
        storage = inventory(args.data_root.absolute(), args.role)
        report = {"schema": SCHEMA, "role": args.role,
                  "platform": {"system": platform.system(), "machine": platform.machine(),
                               "python": platform.python_version()},
                  "packages": packages(), "repo": revision(args.repo_root),
                  "shared_engine_checkout": revision(args.repo_root / ".upstream")
                  if args.role == "gpu" and args.repo_root and (args.repo_root / ".upstream" / ".git").exists()
                  else None,
                  "storage": storage, "cuda_devices": cuda_count() if args.probe_cuda else None,
                  "cuda_probe_requested": args.probe_cuda, "physical_inference_qualified": False,
                  "backup_verified": False, "migration_qualified": False}
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if storage["complete"] else 1
    except (OSError, ValueError) as error:
        parser.exit(1, "Baseline collection failed: " + type(error).__name__ + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
