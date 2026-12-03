import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import tarfile
import tempfile
import time

SCHEMA = "fitbaus.consolidation-backup-rehearsal/v1"
MAX_ENTRIES = 200000
MAX_BYTES = 32 * 1024 ** 3
RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?", re.I)


def linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def root_directory(path):
    path = path.absolute()
    if any(linked(p.lstat()) for p in (path, *path.parents)) or not path.is_dir():
        raise ValueError("Expected an ordinary directory")
    return path.resolve()


def safe_path(name):
    if name in (".", "./"):
        return None
    if name.startswith("./"):
        name = name[2:]
    parts = name.split("/")
    if len(parts) > 32 or any(not part or part in (".", "..") or part.casefold() == ".git"
                              or part.endswith((".", " ")) or RESERVED.fullmatch(part)
                              or any(ord(c) < 32 or c in '<>:"\\|?*' for c in part)
                              for part in parts):
        raise ValueError("Nonportable archive path")
    return PurePosixPath(*parts)


def stream_digest(handle, output=None):
    digest = hashlib.sha256()
    size = 0
    while chunk := handle.read(1024 * 1024):
        size += len(chunk)
        if size > MAX_BYTES:
            raise ValueError("Size bound exceeded")
        digest.update(chunk)
        if output is not None:
            output.write(chunk)
    return size, digest.hexdigest()


def file_digest(path):
    with path.open("rb") as handle:
        return stream_digest(handle)


def check_names(entries):
    folded = {}
    for path, record in entries.items():
        for i in range(1, len(path.parts) + 1):
            prefix = PurePosixPath(*path.parts[:i])
            kind = record[0] if i == len(path.parts) else "directory"
            if folded.setdefault(prefix.as_posix().casefold(), (prefix, kind)) != (prefix, kind):
                raise ValueError("Path collision")


def inventory(root):
    entries = {}
    total = 0
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            info = path.lstat()
            name = safe_path(path.relative_to(root).as_posix())
            if linked(info) or len(entries) >= MAX_ENTRIES:
                raise ValueError("Unsupported link or entry bound")
            if stat.S_ISDIR(info.st_mode):
                entries[name] = ("directory",)
                pending.append(path)
            elif stat.S_ISREG(info.st_mode):
                total += info.st_size
                if total > MAX_BYTES:
                    raise ValueError("Data bound exceeded")
                size, digest = file_digest(path)
                if size != info.st_size:
                    raise ValueError("Source changed")
                entries[name] = ("file", size, digest)
            else:
                raise ValueError("Unsupported entry")
    check_names(entries)
    return entries


def restore(archive, root):
    entries = {}
    total = 0
    root_seen = False
    with tarfile.open(archive, "r:") as reader:
        for member in reader:
            path = safe_path(member.name)
            if path is None:
                if not member.isdir() or root_seen:
                    raise ValueError("Invalid root entry")
                root_seen = True
                continue
            if path in entries or len(entries) >= MAX_ENTRIES:
                raise ValueError("Duplicate path or entry bound")
            if member.isdir():
                entries[path] = ("directory",)
            elif member.isreg() and not member.issparse() and member.size >= 0:
                total += member.size
                if total > MAX_BYTES:
                    raise ValueError("Data bound exceeded")
                entries[path] = ("file", member.size)
            else:
                raise ValueError("Unsupported archive entry")
        check_names(entries)
        for path in entries:
            if any(entries.get(parent) != ("directory",) for parent in path.parents
                   if parent != PurePosixPath(".")):
                raise ValueError("Missing or invalid parent")
        if not entries:
            raise ValueError("Empty archive")
        for path, record in sorted(entries.items(), key=lambda row: len(row[0].parts)):
            if record[0] == "directory":
                (root / path).mkdir()
        for member in reader.getmembers():
            if not member.isreg():
                continue
            path = safe_path(member.name)
            with reader.extractfile(member) as handle, (root / path).open("xb") as output:
                size, digest = stream_digest(handle, output)
            if size != member.size:
                raise ValueError("Truncated archive")
            entries[path] = ("file", size, digest)
    if inventory(root) != entries:
        raise ValueError("Restored tree mismatch")
    return entries


def check_databases(root, entries):
    paths = [path for path, record in entries.items()
             if record[0] == "file" and path.suffix in (".sqlite", ".sqlite3", ".db")]
    if not paths:
        raise ValueError("No CPU databases")
    for path in paths:
        deadline = time.monotonic() + 120
        with closing(sqlite3.connect((root / path).as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            db.execute("PRAGMA query_only=ON")
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite integrity check failed")
    return len(paths)


def verify(archive, role, expected=None):
    if linked(archive.lstat()) or not archive.is_file():
        raise ValueError("Expected a regular archive")
    before = file_digest(archive)
    if shutil.disk_usage(archive.parent).free < before[0]:
        raise ValueError("Insufficient restore scratch space")
    with tempfile.TemporaryDirectory(prefix="fitbaus-restore-", dir=archive.parent) as directory:
        root = Path(directory).resolve()
        entries = restore(archive, root)
        if expected is not None and entries != expected:
            raise ValueError("Backup differs from cold source")
        databases = check_databases(root, entries) if role == "cpu" else 0
        if file_digest(archive) != before:
            raise ValueError("Archive changed during verification")
    return {"schema": SCHEMA, "role": role, "verdict": "DATA_RESTORE_REHEARSAL_PASS",
            "archive_bytes": before[0], "archive_sha256": before[1],
            "files": sum(r[0] == "file" for r in entries.values()),
            "directories": sum(r[0] == "directory" for r in entries.values()),
            "restored_bytes": sum(r[1] for r in entries.values() if r[0] == "file"),
            "sqlite_integrity_checks": databases, "restored_file_bytes_verified": True,
            "cold_source_bytes_verified": expected is not None, "scratch_removed": True,
            "runtime_startup_qualified": False, "ownership_and_acl_qualified": False,
            "off_host_backup_verified": False, "migration_qualified": False}


def capture_gpu(source, archive):
    source = root_directory(source)
    parent = root_directory(archive.parent)
    archive = parent / archive.name
    if source == parent or source in parent.parents:
        raise ValueError("Backup must be outside source tree")
    expected = inventory(source)
    if not expected or shutil.disk_usage(parent).free < 2 * sum(
            r[1] for r in expected.values() if r[0] == "file"):
        raise ValueError("Empty source or insufficient space")
    partial = archive.with_name(archive.name + ".partial")
    if archive.exists():
        raise ValueError("Backup already exists")
    with partial.open("xb") as output:
        with tarfile.open(fileobj=output, mode="w", format=tarfile.PAX_FORMAT) as writer:
            for path in sorted(expected, key=lambda p: (len(p.parts), p.as_posix())):
                writer.add(source / path, arcname=path.as_posix(), recursive=False)
    if inventory(source) != expected:
        raise ValueError("Source changed during capture")
    report = verify(partial, "gpu", expected)
    if inventory(source) != expected:
        raise ValueError("Source changed during restore verification")
    if archive.exists():
        raise ValueError("Backup already exists")
    partial.rename(archive)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Private cold backup and disposable restore verification")
    parser.add_argument("action", choices=("verify-cpu", "capture-gpu"))
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--confirm-workbench-stopped", action="store_true")
    args = parser.parse_args(argv)
    if args.action == "capture-gpu" and not (args.source and args.confirm_workbench_stopped):
        parser.error("GPU capture requires source and stopped-workbench confirmation")
    if args.action == "verify-cpu" and (args.source or args.confirm_workbench_stopped):
        parser.error("CPU verification accepts only a cold archive")
    try:
        archive = args.archive.absolute()
        root_directory(archive.parent)
        result = capture_gpu(args.source, archive) if args.action == "capture-gpu" else verify(archive, "cpu")
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (OSError, ValueError, tarfile.TarError, sqlite3.Error, RuntimeError) as error:
        parser.exit(1, "Backup rehearsal failed: " + type(error).__name__ + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
