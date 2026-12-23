"""Explicit compare-and-swap activation and rollback of verified source timelines."""

import json
import uuid

from .audiobookshelf import SourceError, identifier
from .contract import AudioIdentity
from .narrator_synthesis import canonical, is_digest
from .narrator_source_publication import SCHEMA, UNAVAILABLE, connect, publication_row, validate_staged
from .narrator_source_passages import retain_passages
from .narrator_source_store import (
    MAX_BOOKS, MAX_STORE_BYTES, retained_usage, validate_bundle, verify_remote,
)


def tables(db):
    db.execute("CREATE TABLE IF NOT EXISTS source_history ("
               "identity TEXT NOT NULL REFERENCES books(identity), binding_id TEXT NOT NULL, "
               "provenance BLOB NOT NULL, remote_snapshot TEXT NOT NULL, bytes INTEGER NOT NULL, "
               "inventory BLOB NOT NULL, PRIMARY KEY(identity,binding_id))")
    db.execute("CREATE TABLE IF NOT EXISTS source_history_windows ("
               "identity TEXT NOT NULL, binding_id TEXT NOT NULL, start_ms INTEGER NOT NULL, "
               "end_ms INTEGER NOT NULL, result BLOB NOT NULL, digest TEXT NOT NULL, "
               "PRIMARY KEY(identity,binding_id,start_ms,end_ms), "
               "FOREIGN KEY(identity,binding_id) REFERENCES source_history(identity,binding_id))")


def current_checked(db, identity, config, expected, duration):
    current = publication_row(db, identity)
    if current is None:
        raise SourceError(UNAVAILABLE)
    if current[0] != expected:
        raise ValueError("Source publication conflict; current binding differs from expected")
    checked = validate_staged(db, identity, config, expected, duration)
    if checked[2] != current[1]:
        raise ValueError("Current source publication inventory changed")
    return current, checked


def archived_checked(db, identity, config, binding_id, duration):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_history'").fetchone():
        raise ValueError("No retained source generation")
    checked = validate_staged(db, identity, config, binding_id, duration, archived=True)
    row = db.execute("SELECT inventory FROM source_history WHERE identity=? AND binding_id=?",
                     (identity.cache_key(), binding_id)).fetchone()
    if row != (checked[2],):
        raise ValueError("Archived source publication inventory changed")
    return checked


def base_digest(binding):
    proof = binding.get("refinement_provenance")
    digest = proof.get("base_candidate_sha256") if isinstance(proof, dict) else binding["candidate_sha256"]
    if not is_digest(digest):
        raise ValueError("Invalid original source candidate identity")
    return digest


def same_source(old, new):
    for key in ("job_id", "book_id", "project_id", "plan_sha256", "source_sha256",
                "m4b_sha256", "m4b_bytes", "timeline_sha256", "manifest",
                "source_address_sha256", "library_id", "candidate_duration_ms"):
        if old[key] != new[key]:
            raise ValueError("Replacement source identity differs from current publication")
    if base_digest(old) != base_digest(new):
        raise ValueError("Replacement must refine the same verified base candidate")


def archive_current(db, identity, current):
    key = identity.cache_key()
    db.execute("INSERT INTO source_history "
               "SELECT identity,binding_id,provenance,remote_snapshot,bytes,? FROM books WHERE identity=?",
               (current[1], key))
    db.execute("INSERT INTO source_history_windows "
               "SELECT identity,?,start_ms,end_ms,result,digest FROM windows WHERE identity=?", (current[0], key))


def activate(db, identity, binding, snapshot, rows, inventory, size):
    key, binding_id = identity.cache_key(), binding["binding_sha256"]
    db.execute("DELETE FROM windows WHERE identity=?", (key,))
    db.execute("UPDATE books SET binding_id=?,provenance=?,remote_snapshot=?,bytes=? WHERE identity=?",
               (binding_id, canonical(binding), snapshot, size, key))
    db.executemany("INSERT INTO windows VALUES(?,?,?,?,?)", [(key, *row) for row in rows])
    db.execute("UPDATE publications SET binding_id=?,inventory=?,generation=? WHERE identity=?",
               (binding_id, inventory, uuid.uuid4().hex, key))


def receipt(identity, binding_id, previous, inventory, reused):
    return {"schema": SCHEMA, "state": "published", "binding_sha256": binding_id,
            "previous_binding_sha256": previous, "source_id": identity.source_id,
            "item_id": identity.item_id, "audio_revision": identity.audio_revision,
            "windows": len(json.loads(inventory)), "reused": reused,
            "publication_authorized": True, "playback_qualified": False}


def replacement_ids(expected, target):
    if not is_digest(expected) or not is_digest(target) or expected == target:
        raise ValueError("Distinct expected and target binding IDs required")


def replace(data_dir, source, token, raw, binding_id, *, expected_current):
    replacement_ids(expected_current, binding_id)
    binding, identity, rows, passages = validate_bundle(raw, binding_id, source.config, include_passages=True)
    duration = binding["manifest"]["duration_ms"]
    inventory = canonical([[a, b, digest] for a, b, _, digest in rows])
    size = len(canonical(binding)) + sum(len(row[2]) for row in rows)
    with connect(data_dir) as db:
        current = publication_row(db, identity)
        reused = current is not None and current[0] == binding_id
        checked = current_checked(db, identity, source.config, binding_id if reused else expected_current, duration)
        old = (archived_checked(db, identity, source.config, expected_current, duration)[0]
               if reused else checked[1][0])
        same_source(old, binding)
        if reused and (checked[1][0] != binding or checked[1][2] != inventory):
            raise ValueError("Current replacement differs from supplied bundle")
    snapshot = verify_remote(source, token, binding, identity)
    with connect(data_dir, write=True) as db:
        tables(db)
        again = current_checked(db, identity, source.config, binding_id if reused else expected_current, duration)
        if again != checked:
            raise ValueError("Source publication changed during replacement")
        if reused:
            if (archived_checked(db, identity, source.config, expected_current, duration)[0] != old
                    or checked[1][1] != snapshot):
                raise ValueError("Retained source generation changed during retry")
        else:
            if checked[1][1] != snapshot:
                raise SourceError("stale_revision")
            if db.execute("SELECT 1 FROM source_history WHERE identity=? AND binding_id=?",
                          (identity.cache_key(), binding_id)).fetchone():
                raise ValueError("Target is already archived; use rollback")
            count, total = retained_usage(db)
            if count >= MAX_BOOKS or total + size > MAX_STORE_BYTES:
                raise ValueError("Source generation quota exceeded; current publication preserved")
            archive_current(db, identity, current)
            activate(db, identity, binding, snapshot, rows, inventory, size)
        retain_passages(db, identity, binding_id, passages, MAX_STORE_BYTES, retained_usage)
    return receipt(identity, binding_id, expected_current, inventory, reused)


def rollback(data_dir, source, token, item_id, revision, binding_id, *, expected_current):
    replacement_ids(expected_current, binding_id)
    identity = AudioIdentity(source.config.source_id, identifier(item_id), revision)
    manifest = source.manifest(item_id, token)
    if manifest.identity != identity:
        raise SourceError("stale_revision")
    duration = manifest.duration_ms
    with connect(data_dir) as db:
        current = publication_row(db, identity)
        reused = current is not None and current[0] == binding_id
        checked = current_checked(db, identity, source.config, binding_id if reused else expected_current, duration)
        archived = archived_checked(db, identity, source.config,
                                    expected_current if reused else binding_id, duration)
        target = checked[1] if reused else archived
        same_source(checked[1][0], archived[0])
    binding, snapshot, inventory = target
    if verify_remote(source, token, binding, identity) != snapshot:
        raise SourceError("stale_revision")
    with connect(data_dir, write=True) as db:
        if (current_checked(db, identity, source.config, binding_id if reused else expected_current, duration) != checked
                or archived_checked(db, identity, source.config,
                                    expected_current if reused else binding_id, duration) != archived):
            raise ValueError("Source publication changed during rollback")
        if not reused:
            key = identity.cache_key()
            size = db.execute("SELECT bytes FROM source_history WHERE identity=? AND binding_id=?",
                              (key, binding_id)).fetchone()[0]
            rows = db.execute("SELECT start_ms,end_ms,result,digest FROM source_history_windows "
                              "WHERE identity=? AND binding_id=? ORDER BY start_ms", (key, binding_id)).fetchall()
            archive_current(db, identity, current)
            activate(db, identity, binding, snapshot, rows, inventory, size)
            db.execute("DELETE FROM source_history_windows WHERE identity=? AND binding_id=?", (key, binding_id))
            db.execute("DELETE FROM source_history WHERE identity=? AND binding_id=?", (key, binding_id))
    return receipt(identity, binding_id, expected_current, inventory, reused)
