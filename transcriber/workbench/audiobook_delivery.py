import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from transcriber.narrator_synthesis import SynthesisError, is_digest
from .audiobook import file_digest
from .audiobook_library import record_for, open_verified

DESTINATION_ENV = "FITBAUS_NARRATOR_ABS_PRIVATE_LIBRARY"
ROOT = Path(__file__).resolve().parents[2]


def delivery_root(config):
    value = os.environ.get(DESTINATION_ENV)
    if not value:
        raise SynthesisError("Private Audiobookshelf library folder is not configured.")
    path = Path(value)
    if not path.is_absolute() or not path.is_dir():
        raise SynthesisError("Private Audiobookshelf library folder is unavailable.")
    for parent in (path, *path.parents):
        if parent.is_symlink() or getattr(parent, "is_junction", lambda: False)():
            raise SynthesisError("Private Audiobookshelf library cannot use linked folders.")
    target = path.resolve(strict=True)
    workspace = Path(config["work_dir"]).resolve()
    if any(target.is_relative_to(other) or other.is_relative_to(target)
           for other in (ROOT, workspace)) or target == Path(target.anchor):
        raise SynthesisError("Private Audiobookshelf library must be a dedicated external folder.")
    return target


def delivery_name(record):
    label = re.sub(r"[^A-Za-z0-9 _.-]", "_", record["title"]).strip(" .")[:80].rstrip(" .")
    return (label or "Audiobook") + " [" + record["job_id"] + "].m4b"


def check_existing(path, record):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_size != record["m4b_bytes"]:
        raise SynthesisError("Destination exists with different content; no file was overwritten.")
    with path.open("rb") as stream:
        digest, size = file_digest(stream)
    if digest != record["m4b_sha256"] or size != record["m4b_bytes"]:
        raise SynthesisError("Destination exists with different content; no file was overwritten.")
    return True


def publish_file(config, job, book_id):
    if not is_digest(job) or not is_digest(book_id):
        raise SynthesisError("Invalid audiobook identity.")
    target = delivery_root(config)
    record, _ = record_for(config, job)
    if record["book_id"] != book_id:
        raise SynthesisError("Audiobook changed; refresh the library before retrying.")
    destination = target / delivery_name(record)
    stream, size = open_verified(config, job, record)
    temporary = None
    try:
        with stream:
            if check_existing(destination, record):
                return {"state": "already_delivered", "book_id": book_id}
            digest = hashlib.sha256()
            copied = 0
            with tempfile.NamedTemporaryFile(dir=target, prefix=".fitbaus-", suffix=".partial",
                                             delete=False) as output:
                temporary = Path(output.name)
                while chunk := stream.read(1024 * 1024):
                    copied += len(chunk)
                    if copied > size:
                        raise SynthesisError("Audiobook changed during transfer.")
                    output.write(chunk)
                    digest.update(chunk)
                output.flush()
                os.fsync(output.fileno())
            if copied != size or digest.hexdigest() != record["m4b_sha256"]:
                raise SynthesisError("Audiobook changed during transfer.")
            with temporary.open("rb") as staged:
                actual, staged_size = file_digest(staged)
            if actual != record["m4b_sha256"] or staged_size != size:
                raise SynthesisError("Staged audiobook failed integrity verification.")
            try:
                if os.name == "nt":
                    os.rename(temporary, destination)
                else:
                    os.link(temporary, destination)
            except FileExistsError:
                if check_existing(destination, record):
                    return {"state": "already_delivered", "book_id": book_id}
                raise
            return {"state": "delivered", "book_id": book_id}
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
