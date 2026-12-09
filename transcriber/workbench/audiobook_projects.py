import os
from pathlib import Path
import stat

from transcriber.narrator_source import MAX_SOURCE_BYTES, sha
from transcriber.narrator_synthesis import (
    SynthesisError, atomic_bytes, canonical, is_digest, read_object, seal,
)

SCHEMA = "fitbaus.narrator-project/v1"
MAX_PROJECTS = 512
MAX_RECORD_BYTES = 65536
KEYS = {"schema", "plan_sha256", "source_sha256", "manifest_sha256", "source_bytes",
        "sections", "title", "author", "segment_count", "project_id"}


def projects_root(config):
    root = Path(config["work_dir"])
    directory = root / "projects"
    if root.is_symlink() or directory.is_symlink():
        raise SynthesisError("Invalid saved project workspace")
    return directory


def project_dir(config, ident):
    if not is_digest(ident):
        raise SynthesisError("Invalid saved project identity")
    directory = projects_root(config) / ident
    if directory.is_symlink():
        raise SynthesisError("Invalid saved project directory")
    return directory


def source_path(directory, size):
    path = directory / "source.epub"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != size:
        raise SynthesisError("Saved EPUB size or file type changed")
    return path


def read_record(config, ident):
    directory = project_dir(config, ident)
    record = read_object(directory / "project.json", MAX_RECORD_BYTES)
    if (not isinstance(record, dict) or set(record) != KEYS
            or record["schema"] != SCHEMA or record["project_id"] != ident
            or not all(is_digest(record[key]) for key in
                       ("plan_sha256", "source_sha256", "manifest_sha256"))
            or type(record["source_bytes"]) is not int
            or not 0 < record["source_bytes"] <= MAX_SOURCE_BYTES
            or not isinstance(record["sections"], list)
            or not 1 <= len(record["sections"]) <= 4096
            or any(type(index) is not int or not 0 <= index < 4096 for index in record["sections"])
            or record["sections"] != sorted(set(record["sections"]))
            or type(record["segment_count"]) is not int
            or not 1 <= record["segment_count"] <= 100000
            or any(not isinstance(record[key], str) or len(record[key]) > 300
                   for key in ("title", "author"))
            or seal({key: value for key, value in record.items() if key != "project_id"},
                    "project_id") != record):
        raise SynthesisError("Invalid saved project record")
    source_path(directory, record["source_bytes"])
    return record


def read_project(config, ident):
    record = read_record(config, ident)
    path = source_path(project_dir(config, ident), record["source_bytes"])
    with path.open("rb") as stream:
        raw = stream.read(record["source_bytes"] + 1)
    if len(raw) != record["source_bytes"] or sha(raw) != record["source_sha256"]:
        raise SynthesisError("Saved EPUB content changed")
    return record, raw


def save_project(config, source, plan, raw):
    if (not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_SOURCE_BYTES
            or source["source_sha256"] != sha(raw)):
        raise SynthesisError("Cannot retain unverified EPUB")
    record = seal({"schema": SCHEMA, "plan_sha256": plan["plan_sha256"],
                   "source_sha256": source["source_sha256"],
                   "manifest_sha256": source["manifest_sha256"], "source_bytes": len(raw),
                   "sections": sorted({row["section_index"] for row in plan["segments"]}),
                   "title": source["title"] or "Untitled", "author": source["author"] or "",
                   "segment_count": plan["segment_count"]}, "project_id")
    root = projects_root(config)
    directory = project_dir(config, record["project_id"])
    root.mkdir(parents=True, exist_ok=True)
    if not directory.exists():
        with os.scandir(root) as entries:
            if sum(1 for _ in entries) >= MAX_PROJECTS:
                raise SynthesisError("Saved project limit reached")
        directory.mkdir()
    marker = directory / "project.json"
    if marker.exists() or marker.is_symlink():
        previous, stored = read_project(config, record["project_id"])
        if previous != record or stored != raw:
            raise SynthesisError("Saved project identity changed")
        return record
    path = directory / "source.epub"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise SynthesisError("Invalid saved EPUB destination")
    atomic_bytes(path, raw)
    atomic_bytes(marker, canonical(record))
    return record


def list_projects(config):
    root = projects_root(config)
    projects, skipped, truncated = [], 0, False
    if not root.exists():
        return {"projects": projects, "skipped": skipped, "truncated": truncated}
    with os.scandir(root) as entries:
        for index, entry in enumerate(entries):
            if index >= MAX_PROJECTS:
                truncated = True
                break
            if not is_digest(entry.name):
                continue
            try:
                record = read_record(config, entry.name)
                projects.append({key: record[key] for key in
                                 ("project_id", "plan_sha256", "source_sha256", "title", "author", "segment_count", "sections")})
            except (OSError, ValueError, TypeError, RecursionError):
                skipped += 1
    projects.sort(key=lambda row: (row["title"].casefold(), row["project_id"]))
    return {"projects": projects, "skipped": skipped, "truncated": truncated}


def collection_groups(projects, books):
    groups = {}
    plans = {}
    for project in projects:
        source = project["source_sha256"]
        group = groups.setdefault("source:" + source, {
            "key": "source:" + source, "title": project["title"], "author": project["author"],
            "versions": []})
        version = {"project": project, "books": []}
        group["versions"].append(version)
        plans.setdefault(project["plan_sha256"], []).append(version)
    for book in books:
        matches = plans.get(book["plan_sha256"], [])
        if len(matches) == 1:
            matches[0]["books"].append(book)
        else:
            key = "book:" + book["book_id"]
            groups[key] = {"key": key, "title": book["title"], "author": book["author"],
                           "versions": [{"project": None, "books": [book]}]}

    def book_order(book):
        indexed = (book.get("api_delivery") or {}).get("state") == "indexed"
        rank = 0 if indexed else 1 if book.get("delivery") in ("transferred", "audio_only") else 2
        return rank, book["job_id"]

    def version_order(version):
        project = version["project"]
        outputs = version["books"]
        return (book_order(outputs[0])[0] if outputs else 3,
                -(len(project["sections"]) if project else 0),
                project["project_id"] if project else outputs[0]["book_id"])

    for group in groups.values():
        for version in group["versions"]:
            version["books"].sort(key=book_order)
        group["versions"].sort(key=version_order)
    return sorted(groups.values(), key=lambda group: (group["title"].casefold(),
                                                       group["author"].casefold(), group["key"]))
