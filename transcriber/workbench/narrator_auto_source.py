"""Durable first-time source registration for newly authorized API deliveries."""

import json
import os
import shutil
import subprocess
import time

from transcriber.audiobookshelf import SourceError, identifier
from transcriber.narrator_synthesis import SynthesisError, atomic_bytes, canonical, is_digest, read_object, seal, sha
from . import audiobook_api_delivery as api
from .audiobook_library import list_books, record_for
from .narrator_timeline import MAX_TIMELINE_BYTES

SCHEMA = "fitbaus.narrator-source-publication-receipt/v1"
ENV = "FITBAUS_NARRATOR_SOURCE_AUTO_PUBLISH"
MAX_BUNDLE = min(MAX_TIMELINE_BYTES, 64 * 1024 * 1024)
MAX_ATTEMPTS = 16


def enabled():
    return os.environ.get(ENV, "").lower() == "true"


def paths(config, job):
    folder = api.receipt_path(config, job).parent
    return folder / "source-publication.json", folder / "source-publication-bundle.json"


def identity(receipt):
    return {"job_id": receipt["job_id"], "book_id": receipt["book_id"],
            "project_id": receipt["project_id"], "target_key": sha(canonical(receipt["target"]))}


def read(config, receipt):
    path, _ = paths(config, receipt["job_id"])
    if not path.exists() and not path.is_symlink():
        return None
    row = read_object(path, 16384)
    expected = identity(receipt)
    if (not isinstance(row, dict) or set(row) != {"schema", *expected, "state", "attempts", "next_at", "binding_id",
                     "bundle_sha256", "receipt_sha256"}
            or row["schema"] != SCHEMA or any(row[k] != v for k, v in expected.items())
            or row["state"] not in ("pending", "retry", "published", "declined")
            or type(row["attempts"]) is not int or not 0 <= row["attempts"] <= MAX_ATTEMPTS
            or type(row["next_at"]) is not int or row["next_at"] < 0
            or (row["binding_id"] is None) != (row["bundle_sha256"] is None)
            or (row["binding_id"] is not None and
                (not is_digest(row["binding_id"]) or not is_digest(row["bundle_sha256"])))
            or (row["state"] == "published" and row["binding_id"] is None)
            or seal({k: v for k, v in row.items() if k != "receipt_sha256"}, "receipt_sha256") != row):
        raise SynthesisError("Invalid source publication receipt")
    return row


def write(config, receipt, *, state, attempts=0, next_at=0, binding_id=None, bundle_sha256=None):
    path, _ = paths(config, receipt["job_id"])
    if path.is_symlink():
        raise SynthesisError("Linked source publication receipt")
    row = seal({"schema": SCHEMA, **identity(receipt), "state": state,
                "attempts": attempts, "next_at": next_at, "binding_id": binding_id,
                "bundle_sha256": bundle_sha256}, "receipt_sha256")
    atomic_bytes(path, canonical(row))
    return row


def reserve(config, receipt):
    if read(config, receipt) is None:
        write(config, receipt, state="pending")


def require_release(config, receipt):
    row = read(config, receipt)
    if row is not None and row["state"] not in ("published", "declined"):
        raise SynthesisError("Source text publication is pending; local audio and checkpoints retained.")
    return row["receipt_sha256"] if row is not None else None


def summary(config, job, book_id):
    try:
        receipt = api.api_receipt(config, job, book_id)
        row = read(config, receipt) if receipt is not None else None
        return {key: row[key] for key in ("state", "attempts", "next_at", "receipt_sha256")} if row else None
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return {"state": "blocked"}


def resolve(config, job, book_id, expected, action):
    if not all(is_digest(value) for value in (job, book_id, expected)):
        raise SynthesisError("Invalid source publication identity")
    receipt = api.api_receipt(config, job, book_id)
    if receipt is None:
        raise SynthesisError("No authorized delivery")
    row = read(config, receipt)
    if (row is None or row["receipt_sha256"] != expected
            or row["state"] not in ("pending", "retry")):
        raise SynthesisError("Source publication changed; refresh the library")
    if action not in ("retry", "decline"):
        raise SynthesisError("Invalid source publication action")
    return write(config, receipt, state="declined" if action == "decline" else "pending",
                 attempts=row["attempts"] if action == "decline" else 0,
                 binding_id=row["binding_id"], bundle_sha256=row["bundle_sha256"])


def due(config, now):
    inventory = list_books(config)
    if inventory["truncated"] or inventory["skipped"]:
        return []
    pending = []
    for book in inventory["books"]:
        try:
            receipt = api.api_receipt(config, book["job_id"], book["book_id"])
            if receipt is None or receipt["state"] != "indexed":
                continue
            row = read(config, receipt)
            if row is not None and row["state"] in ("pending", "retry") and row["next_at"] <= now:
                pending.append((row["next_at"], book["job_id"], receipt))
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            continue
    return [r for _, _, r in sorted(pending, key=lambda entry: entry[:2])]


def bundle_bytes(config, library, receipt, item_id, row):
    from .narrator_source_binding import bind_source, publication_schema, validate_candidate_identity
    from .narrator_timing import PIECE_SCHEMA
    job = receipt["job_id"]
    record, audio_path = record_for(config, job)
    expected_schema = publication_schema(config, record, audio_path, receipt["project_id"])
    if expected_schema != PIECE_SCHEMA:
        raise SynthesisError("Automatic source publication requires accepted-piece timing")
    _, path = paths(config, job)
    if path.is_symlink():
        raise SynthesisError("Linked source publication bundle")
    if path.exists():
        if not path.is_file():
            raise SynthesisError("Invalid source publication bundle")
        with path.open("rb") as stream:
            raw = stream.read(MAX_BUNDLE + 1)
        if not 0 < len(raw) <= MAX_BUNDLE:
            raise SynthesisError("Invalid retained source publication bundle size")
        value = json.loads(raw)
    else:
        if row["binding_id"] is not None:
            raise SynthesisError("Retained source bundle is missing; cannot safely retry")
        value = bind_source(config, library, job, item_id, shutil.which("ffprobe"),
                            screen_chunks=False)
        raw = canonical(value)
        if not 0 < len(raw) <= MAX_BUNDLE:
            raise SynthesisError("Source publication bundle exceeds limit")
    if not isinstance(value, dict) or set(value) != {"binding", "candidate"}:
        raise SynthesisError("Invalid retained source publication bundle")
    binding, candidate = value["binding"], value["candidate"]
    current_record, current_path = record_for(config, job)
    if (current_record != record or current_path != audio_path
            or publication_schema(config, current_record, current_path, receipt["project_id"]) != expected_schema):
        raise SynthesisError("Narration route changed during publication preparation")
    if not isinstance(candidate, dict) or candidate.get("schema") != PIECE_SCHEMA:
        raise SynthesisError("Automatic source publication requires accepted-piece timing; retained bundle preserved")
    validate_candidate_identity(candidate, record)
    manifest = binding["manifest"]
    if (binding["candidate_sha256"] != candidate["candidate_sha256"]
            or binding["job_id"] != job or binding["book_id"] != receipt["book_id"]
            or binding["project_id"] != receipt["project_id"]
            or binding["library_id"] != receipt["target"]["library"]
            or binding["source_address_sha256"] != sha(canonical(library.source.config.base_url))
            or binding["delivery_route"] != "api_indexed"
            or manifest["item_id"] != item_id
            or manifest["source_id"] != library.source.config.source_id
            or manifest != library.authorized(lambda token: library.source.manifest(item_id, token).to_json())
            or seal({k: v for k, v in binding.items() if k != "binding_sha256"}, "binding_sha256") != binding):
        raise SynthesisError("Source publication identity changed")
    digest = sha(raw)
    if row["binding_id"] is not None and (row["binding_id"], row["bundle_sha256"]) != (binding["binding_sha256"], digest):
        raise SynthesisError("Retained source publication bundle changed")
    if not path.exists():
        atomic_bytes(path, raw)
    return raw, binding


def tick(config, library, destination, *, now=None):
    now = int(time.time()) if now is None else now
    if destination is None:
        return None
    pending = due(config, now)
    if not pending:
        return None
    receipt = pending[0]
    job, book_id = receipt["job_id"], receipt["book_id"]
    row = read(config, receipt)
    if row is None or row["state"] not in ("pending", "retry") or api.api_receipt(config, job, book_id) != receipt:
        return None
    attempts = min(row["attempts"] + 1, MAX_ATTEMPTS)
    delay = min(3600, 30 * 2 ** min(attempts - 1, 7))
    row = write(config, receipt, state="retry", attempts=attempts, next_at=now + delay,
                binding_id=row["binding_id"], bundle_sha256=row["bundle_sha256"])
    try:
        if api.resolve_destination(library, sha(canonical(receipt["target"])), require_upload=False) != receipt["target"]:
            raise SynthesisError("Source publication destination changed")
        result = api.check_api_index(config, library, job, book_id)
        if result["state"] != "indexed" or api.api_receipt(config, job, book_id) != receipt:
            raise SynthesisError("Audiobook indexing changed")
        item = identifier(result["item_id"])
        raw, binding = bundle_bytes(config, library, receipt, item, row)
        row = write(config, receipt, state="retry", attempts=attempts, next_at=now + delay,
                    binding_id=binding["binding_sha256"], bundle_sha256=sha(raw))
        result = library.authorized(lambda token: destination.register_narrator_source(token, raw, binding))
        manifest = binding["manifest"]
        if (not isinstance(result, dict) or result.get("state") != "published"
                or result.get("publication_authorized") is not True
                or result.get("playback_qualified") is not False
                or result.get("binding_sha256") != binding["binding_sha256"]
                or any(result.get(k) != manifest[k] for k in ("source_id", "item_id", "audio_revision"))
                or type(result.get("windows")) is not int
                or result["windows"] != len(json.loads(raw)["candidate"]["windows"])):
            raise SynthesisError("Invalid source publication acknowledgement")
        write(config, receipt, state="published", attempts=attempts,
              binding_id=binding["binding_sha256"], bundle_sha256=sha(raw))
    except (SourceError, OSError, ValueError, TypeError, KeyError, RecursionError, RuntimeError,
            subprocess.TimeoutExpired):
        return {"job_id": job, "book_id": book_id, "state": "retry"}
    return {"job_id": job, "book_id": book_id, "state": "published"}
