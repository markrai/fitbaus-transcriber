"""Explicit, reversible publication of complete staged narrator source windows."""

import json
import sqlite3
import uuid
from contextlib import contextmanager

from .audiobookshelf import SourceError, identifier
from .contract import AudioIdentity, Cue, TranscriptWindow, MAX_WINDOW_MS
from .jobs import MAX_RESULT_BYTES
from .narrator_synthesis import canonical, is_digest, sha
from .narrator_source_passages import read_passages, window_passages
from .narrator_source_store import (database_path, checked_seal, verify_remote, preview,
                                    MAX_BUNDLE_BYTES, MAX_STORE_BYTES, MAX_BOOK_MS, stage)

SCHEMA = "fitbaus.narrator-published-source/v1"
MAX_WINDOWS = MAX_BOOK_MS // MAX_WINDOW_MS
UNAVAILABLE = "narrator_source_unavailable"


@contextmanager
def connect(data_dir, *, write=False):
    path = database_path(data_dir)
    if path.is_symlink() or not path.is_file():
        raise SourceError(UNAVAILABLE)
    db = sqlite3.connect(path.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro"),
                         uri=True, timeout=5)
    try:
        if write:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS publications (identity TEXT PRIMARY KEY REFERENCES books(identity), "
                       "binding_id TEXT NOT NULL, inventory BLOB NOT NULL, generation TEXT NOT NULL)")
        else:
            db.execute("BEGIN")
        yield db
        if write:
            db.commit()
    finally:
        db.close()


def publication_row(db, identity):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='publications'").fetchone() is None:
        return None
    return db.execute("SELECT binding_id,inventory,generation FROM publications WHERE identity=?",
                      (identity.cache_key(),)).fetchone()


def validate_staged(db, identity, config, binding_id, duration, *, archived=False):
    key = identity.cache_key()
    if archived:
        row = db.execute("SELECT binding_id,provenance,remote_snapshot,bytes FROM source_history "
                         "WHERE identity=? AND binding_id=?", (key, binding_id)).fetchone()
    else:
        row = db.execute("SELECT binding_id,provenance,remote_snapshot,bytes FROM books WHERE identity=?",
                         (key,)).fetchone()
    if row is None:
        raise SourceError(UNAVAILABLE)
    stored_id, raw, snapshot, size = row
    if (stored_id != binding_id or not isinstance(raw, bytes) or len(raw) > MAX_BUNDLE_BYTES
            or not is_digest(snapshot) or type(size) is not int or not 0 < size <= MAX_STORE_BYTES):
        raise ValueError("Staged binding mismatch")
    binding = json.loads(raw)
    checked_seal(binding, "binding_sha256")
    if (binding["binding_sha256"] != binding_id or binding["manifest"]["source_id"] != identity.source_id
            or binding["manifest"]["item_id"] != identity.item_id
            or binding["manifest"]["audio_revision"] != identity.audio_revision
            or binding["manifest"]["duration_ms"] != duration
            or binding["source_address_sha256"] != sha(canonical(config.base_url))
            or binding["publication_authorized"] is not False or binding["playback_qualified"] is not False):
        raise ValueError("Staged publication identity mismatch")
    passages = read_passages(db, identity, binding_id, duration)
    inventory = []
    total = len(raw)
    previous = 0
    query = ("SELECT start_ms,end_ms,result,digest FROM source_history_windows "
             "WHERE identity=? AND binding_id=? ORDER BY start_ms" if archived else
             "SELECT start_ms,end_ms,result,digest FROM windows WHERE identity=? ORDER BY start_ms")
    for start, end, result, digest in db.execute(query, (key, binding_id) if archived else (key,)):
        if (len(inventory) >= MAX_WINDOWS or start != previous or end != min(start + MAX_WINDOW_MS, duration)
                or end <= start or not isinstance(result, bytes) or len(result) > MAX_RESULT_BYTES
                or sha(result) != digest):
            raise ValueError("Incomplete or corrupt staged windows")
        value = json.loads(result)
        window = TranscriptWindow(identity, start, end, tuple(
            Cue(c["start_ms"], c["end_ms"], c["text"]) for c in value["cues"]))
        if value != window.to_json():
            raise ValueError("Invalid staged window")
        window_passages(passages, value)
        inventory.append([start, end, digest])
        previous = end
        total += len(result)
        if total > MAX_STORE_BYTES:
            raise ValueError("Staged publication exceeds quota")
    if previous != duration or total != size:
        raise ValueError("Incomplete staged book")
    return binding, snapshot, canonical(inventory)


def publish(data_dir, source, token, item_id, revision, binding_id):
    identifier(item_id)
    if not is_digest(binding_id) or not is_digest(revision):
        raise ValueError("Invalid publication identity")
    manifest = source.manifest(item_id, token)
    identity, duration = manifest.identity, manifest.duration_ms
    if identity != AudioIdentity(source.config.source_id, item_id, revision):
        raise SourceError("stale_revision")
    if not 0 < duration <= MAX_BOOK_MS:
        raise ValueError("Invalid publication duration")
    with connect(data_dir) as db:
        checked = validate_staged(db, identity, source.config, binding_id, duration)
    binding, snapshot, inventory = checked
    if binding["manifest"] != manifest.to_json() or verify_remote(source, token, binding, identity) != snapshot:
        raise SourceError("stale_revision")
    with connect(data_dir, write=True) as db:
        if validate_staged(db, identity, source.config, binding_id, duration) != checked:
            raise ValueError("Staged source changed during publication")
        current = publication_row(db, identity)
        if current is not None and current[:2] != (binding_id, inventory):
            raise ValueError("Conflicting publication")
        if current is None:
            db.execute("INSERT INTO publications VALUES(?,?,?,?)",
                       (identity.cache_key(), binding_id, inventory, uuid.uuid4().hex))
    return {"schema": SCHEMA, "state": "published", "binding_sha256": binding_id,
            "source_id": identity.source_id, "item_id": item_id, "audio_revision": revision,
            "windows": len(json.loads(inventory)), "reused": current is not None,
            "publication_authorized": True, "playback_qualified": False}


def register(data_dir, source, token, raw, binding_id):
    staged = stage(data_dir, source, token, raw, binding_id)
    return publish(data_dir, source, token, staged["item_id"],
                   staged["audio_revision"], binding_id)


def withdraw(data_dir, source_config, item_id, revision, binding_id):
    identity = AudioIdentity(source_config.source_id, identifier(item_id), revision)
    if not is_digest(binding_id):
        raise ValueError("Invalid binding identity")
    with connect(data_dir, write=True) as db:
        stored = db.execute("SELECT binding_id FROM books WHERE identity=?", (identity.cache_key(),)).fetchone()
        if stored != (binding_id,):
            raise SourceError(UNAVAILABLE)
        current = publication_row(db, identity)
        if current is not None and current[0] != binding_id:
            raise ValueError("Conflicting publication")
        db.execute("DELETE FROM publications WHERE identity=?", (identity.cache_key(),))
    return {"schema": SCHEMA, "state": "withdrawn", "binding_sha256": binding_id,
            "source_id": identity.source_id, "item_id": item_id, "audio_revision": revision,
            "publication_authorized": False, "playback_qualified": False}


def published_window(data_dir, source, token, item_id, revision, start, end):
    manifest = source.manifest(identifier(item_id), token)
    identity = manifest.identity
    if identity != AudioIdentity(source.config.source_id, item_id, revision):
        raise SourceError("stale_revision")
    if (type(start) is not int or type(end) is not int or start < 0 or start % MAX_WINDOW_MS
            or end != min(start + MAX_WINDOW_MS, manifest.duration_ms) or end <= start):
        raise ValueError("Invalid published window bounds")
    with connect(data_dir) as db:
        published = publication_row(db, identity)
    if published is None:
        raise SourceError(UNAVAILABLE)
    binding_id, inventory, generation = published
    if not isinstance(inventory, bytes) or len(inventory) > MAX_WINDOWS * 128:
        raise ValueError("Invalid published inventory")
    rows = json.loads(inventory)
    index = start // MAX_WINDOW_MS
    if not isinstance(rows, list) or index >= len(rows) or len(rows) > MAX_WINDOWS:
        raise ValueError("Incomplete published inventory")
    result = preview(data_dir, source, token, item_id, revision, start, end)
    if (result["binding_sha256"] != binding_id
            or rows[index] != [start, end, sha(canonical(result["window"]))]):
        raise ValueError("Published source window changed")
    with connect(data_dir) as db:
        current = publication_row(db, identity)
        if current is None:
            raise SourceError(UNAVAILABLE)
        if current != published:
            raise ValueError("Published source generation changed; retry window")
    return {**result, "schema": SCHEMA, "state": "published", "publication_authorized": True}
