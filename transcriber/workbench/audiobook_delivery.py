import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from transcriber.narrator_synthesis import SynthesisError, atomic_bytes, canonical, is_digest, read_object, seal, sha
from .audiobook import file_digest
from .audiobook_library import library_root, record_for, open_verified
from .audiobook_projects import read_project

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
    grouped = target / Path(delivery_name(record)).stem
    if grouped.exists() or grouped.is_symlink():
        raise SynthesisError("A grouped delivery already exists; use its verified project delivery.")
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


DELIVERY_SCHEMA = "fitbaus.narrator-abs-delivery/v1"
READER = b"B1 (AI-generated narration)\n"
DELIVERY_STATES = {"pending", "transferred", "audio_only", "failed"}


def destination_identity():
    value = os.environ.get(DESTINATION_ENV)
    if not value or not Path(value).is_absolute():
        return None
    return sha(os.path.normcase(os.path.normpath(value)).encode("utf-8"))


def receipt_path(config, job):
    if not is_digest(job):
        raise SynthesisError("Invalid delivery identity")
    directory = library_root(config) / job
    if directory.is_symlink() or getattr(directory, "is_junction", lambda: False)():
        raise SynthesisError("Invalid delivery record directory")
    return directory / "delivery.json"


def delivery_receipt(config, job, book_id):
    path = receipt_path(config, job)
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink():
        raise SynthesisError("Invalid delivery record")
    record = read_object(path, 16384)
    if (not isinstance(record, dict)
            or set(record) != {"schema", "job_id", "book_id", "project_id", "destination_id", "state", "receipt_id"}
            or record["schema"] != DELIVERY_SCHEMA or record["job_id"] != job
            or not all(is_digest(record[key]) for key in ("book_id", "project_id", "destination_id", "receipt_id"))
            or record["state"] not in DELIVERY_STATES
            or seal({k: v for k, v in record.items() if k != "receipt_id"}, "receipt_id") != record):
        raise SynthesisError("Invalid delivery record")
    if record["book_id"] != book_id:
        raise SynthesisError("Audiobook changed since the previous delivery")
    return record


def write_receipt(config, job, book_id, project_id, destination_id, state):
    if not all(is_digest(value) for value in (job, book_id, project_id, destination_id)) or state not in DELIVERY_STATES:
        raise SynthesisError("Invalid delivery state")
    path = receipt_path(config, job)
    if path.is_symlink():
        raise SynthesisError("Invalid delivery record")
    record = seal({"schema": DELIVERY_SCHEMA, "job_id": job, "book_id": book_id,
                   "project_id": project_id, "destination_id": destination_id, "state": state}, "receipt_id")
    atomic_bytes(path, canonical(record))
    return record


def delivery_summary(config, job, book_id):
    try:
        receipt = delivery_receipt(config, job, book_id)
    except (OSError, ValueError, TypeError, RecursionError):
        return "invalid"
    if receipt is None:
        return "local"
    if receipt["destination_id"] != destination_identity():
        return "destination_changed"
    return receipt["state"]


def verify_exact(path, digest, size):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != size:
        raise SynthesisError("Destination contains different content; no file was overwritten.")
    with path.open("rb") as stream:
        actual, actual_size = file_digest(stream)
    if actual != digest or actual_size != size:
        raise SynthesisError("Destination contains different content; no file was overwritten.")


def verify_bundle(directory, record, project):
    if (not directory.is_dir() or directory.is_symlink()
            or getattr(directory, "is_junction", lambda: False)()):
        raise SynthesisError("Invalid existing audiobook folder")
    verify_exact(directory / "book.m4b", record["m4b_sha256"], record["m4b_bytes"])
    verify_exact(directory / "source.epub", project["source_sha256"], project["source_bytes"])
    verify_exact(directory / "reader.txt", sha(READER), len(READER))


def stage_audio(config, job, record, path):
    stream, size = open_verified(config, job, record)
    with stream, path.open("xb") as output:
        copied = 0
        digest = hashlib.sha256()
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


def publish_bundle(config, job, book_id, project_id, destination_id):
    if destination_id != destination_identity():
        raise SynthesisError("Configured private destination changed; no transfer was attempted.")
    target = delivery_root(config)
    record, _ = record_for(config, job)
    if record["book_id"] != book_id:
        raise SynthesisError("Audiobook changed; refresh the library before retrying.")
    project, raw = read_project(config, project_id)
    if project["plan_sha256"] != record["plan_sha256"]:
        raise SynthesisError("Saved EPUB does not match the narrated plan.")
    legacy = target / delivery_name(record)
    destination = target / Path(delivery_name(record)).stem
    if legacy.exists() or legacy.is_symlink():
        if destination.exists() or destination.is_symlink():
            raise SynthesisError("Both legacy and grouped deliveries exist; resolve the conflict manually.")
        with open_verified(config, job, record)[0]:
            if check_existing(legacy, record):
                return {"state": "already_delivered", "book_id": book_id, "bundle": False}
        raise SynthesisError("Legacy destination changed.")
    if destination.exists() or destination.is_symlink():
        with open_verified(config, job, record)[0]:
            verify_bundle(destination, record, project)
        return {"state": "already_delivered", "book_id": book_id, "bundle": True}

    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".fitbaus-staging-") as staging:
        directory = Path(staging) / "book"
        directory.mkdir()
        stage_audio(config, job, record, directory / "book.m4b")
        atomic_bytes(directory / "source.epub", raw)
        atomic_bytes(directory / "reader.txt", READER)
        verify_bundle(directory, record, project)
        if destination_identity() != destination_id or delivery_root(config) != target:
            raise SynthesisError("Configured private destination changed.")
        if destination.exists() or destination.is_symlink():
            verify_bundle(destination, record, project)
            return {"state": "already_delivered", "book_id": book_id, "bundle": True}
        if os.name == "nt":
            try:
                os.rename(directory, destination)
            except FileExistsError:
                verify_bundle(destination, record, project)
                return {"state": "already_delivered", "book_id": book_id, "bundle": True}
        else:
            destination.mkdir()
            created = []
            try:
                for name in ("source.epub", "reader.txt", "book.m4b"):
                    os.link(directory / name, destination / name)
                    created.append(name)
            except BaseException:
                for name in reversed(created):
                    (destination / name).unlink(missing_ok=True)
                try:
                    destination.rmdir()
                except OSError:
                    pass
                raise
        verify_bundle(destination, record, project)
    return {"state": "delivered", "book_id": book_id, "bundle": True}


def deliver_project(config, job, book_id, project_id, destination_id):
    from . import audiobook_derived_delivery
    record, _ = record_for(config, job)
    if audiobook_derived_delivery.protects(config, {record["plan_sha256"]}):
        raise SynthesisError("A derived edition already has delivery authorization for this plan")
    existing = delivery_receipt(config, job, book_id)
    if existing is not None and (existing["destination_id"] != destination_id
                                 or existing["project_id"] != project_id):
        raise SynthesisError("Delivery authorization changed; no transfer was attempted.")
    write_receipt(config, job, book_id, project_id, destination_id, "pending")
    try:
        result = publish_bundle(config, job, book_id, project_id, destination_id)
        write_receipt(config, job, book_id, project_id, destination_id,
                      "transferred" if result["bundle"] else "audio_only")
        return result
    except Exception:
        try:
            write_receipt(config, job, book_id, project_id, destination_id, "failed")
        except (OSError, ValueError):
            pass
        raise
