import os
from pathlib import Path
import stat

from transcriber.narrator_synthesis import (
    MAX_JSON_BYTES, SynthesisError, is_digest, read_object, seal,
)
from .audiobook import BOOK_SCHEMA, MASTERED_BOOK_SCHEMA, MAX_FFMPEG_BYTES, file_digest, valid_mastering

MAX_LIBRARY_ENTRIES = 512
RECORD_KEYS = {"schema", "job_id", "plan_sha256", "title", "author", "chapters",
               "seconds", "m4b_sha256", "m4b_bytes", "peak_dbfs", "chapter_pause_s",
               "bitrate", "research_only", "synthesis_qualified", "book_id"}


def library_root(config):
    root = Path(config["work_dir"])
    directory = root / "audiobooks"
    if root.is_symlink() or directory.is_symlink():
        raise SynthesisError("Invalid audiobook library")
    return directory


def record_for(config, job):
    if not is_digest(job):
        raise SynthesisError("Invalid audiobook identity")
    directory = library_root(config) / job
    if directory.is_symlink():
        raise SynthesisError("Invalid audiobook directory")
    record = read_object(directory / "book.json", MAX_JSON_BYTES)
    if (not isinstance(record, dict)
            or not ((record.get("schema") == BOOK_SCHEMA and set(record) == RECORD_KEYS)
                    or (record.get("schema") == MASTERED_BOOK_SCHEMA
                        and set(record) == RECORD_KEYS | {"mastering"} and valid_mastering(record["mastering"])))
            or record["job_id"] != job
            or not all(is_digest(record[key]) for key in ("book_id", "plan_sha256", "m4b_sha256"))
            or record["research_only"] is not True or record["synthesis_qualified"] is not False
            or any(not isinstance(record[key], str) or len(record[key]) > 300
                   for key in ("title", "author"))
            or type(record["m4b_bytes"]) is not int
            or not 0 < record["m4b_bytes"] <= MAX_FFMPEG_BYTES
            or type(record["seconds"]) not in (int, float)
            or not 0 <= record["seconds"] <= MAX_FFMPEG_BYTES / 48000
            or not isinstance(record["chapters"], list) or len(record["chapters"]) > 4096
            or seal({k: v for k, v in record.items() if k != "book_id"}, "book_id") != record):
        raise SynthesisError("Invalid audiobook record")
    path = directory / "book.m4b"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != record["m4b_bytes"]:
        raise SynthesisError("Invalid audiobook file")
    return record, path


def open_verified(config, job, expected=None):
    record, path = record_for(config, job)
    if expected is not None and record != expected:
        raise SynthesisError("Audiobook metadata changed")
    stream = path.open("rb")
    try:
        digest, size = file_digest(stream)
        if digest != record["m4b_sha256"] or size != record["m4b_bytes"]:
            raise SynthesisError("Audiobook audio changed")
        stream.seek(0)
        return stream, size
    except BaseException:
        stream.close()
        raise


def list_books(config, exclude=None):
    directory = library_root(config)
    books, skipped, truncated = [], 0, False
    if not directory.exists():
        return {"books": books, "skipped": skipped, "truncated": truncated}
    with os.scandir(directory) as entries:
        for index, entry in enumerate(entries):
            if index >= MAX_LIBRARY_ENTRIES:
                truncated = True
                break
            if entry.name == exclude or not is_digest(entry.name):
                continue
            try:
                record, _ = record_for(config, entry.name)
                books.append({"job_id": record["job_id"], "book_id": record["book_id"],
                              "plan_sha256": record["plan_sha256"],
                              "title": record["title"], "author": record["author"],
                              "seconds": record["seconds"], "chapters": len(record["chapters"]),
                              "m4b_bytes": record["m4b_bytes"], "mastering": record.get("mastering")})
            except (OSError, ValueError, TypeError, OverflowError, RecursionError):
                skipped += 1
    books.sort(key=lambda row: (row["title"].casefold(), row["author"].casefold(), row["job_id"]))
    return {"books": books, "skipped": skipped, "truncated": truncated}
