"""Private operator staging for exact-revision narrator source windows."""

import hashlib
import json
from pathlib import Path
import sqlite3
import time

from .audiobookshelf import MAX_METADATA_BYTES, MAX_EPUB_BYTES, SourceError, identifier, parse_manifest
from .contract import AudioIdentity, Cue, TranscriptWindow, MAX_WINDOW_MS, MAX_CUES
from .jobs import MAX_RESULT_BYTES
from .narrator_synthesis import canonical, is_digest, seal, sha, SAMPLE_RATE
from .workbench.narrator_timing import PIECE_SCHEMA, candidate_windows, milliseconds
from .workbench.narrator_refined_candidate import SCHEMA as REFINED_SCHEMA, GRANULARITY, validate_refined, provenance

from .workbench import narrator_screen_candidate as screen
from . import narrator_cached_anchor_candidate as anchored

BINDING_SCHEMA = "fitbaus.narrator-source-revision-binding/v1"
SCHEMA = "fitbaus.narrator-staged-source/v1"
MAX_BUNDLE_BYTES = 64 * 1024 * 1024
MAX_STORE_BYTES = 128 * 1024 * 1024
MAX_BOOKS = 32
MAX_BOOK_MS = 100 * 60 * 60 * 1000
MAX_AUDIO_BYTES = 4 * 1024 ** 3
MAX_PIECES = 100000
MAX_READBACK_SECONDS = 3600


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("Invalid narration staging integer")
    return value


def checked_seal(value, key):
    if (not isinstance(value, dict) or not is_digest(value.get(key))
            or seal({k: v for k, v in value.items() if k != key}, key) != value):
        raise ValueError("Invalid narration staging seal")


def validate_bundle(raw, expected, config, *, include_passages=False):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BUNDLE_BYTES or not is_digest(expected):
        raise ValueError("Invalid narration staging payload")
    value = json.loads(raw)
    if not isinstance(value, dict) or set(value) != {"binding", "candidate"}:
        raise ValueError("Invalid narration staging bundle")
    binding, candidate = value["binding"], value["candidate"]
    checked_seal(binding, "binding_sha256")
    checked_seal(candidate, "candidate_sha256")
    if (binding["binding_sha256"] != expected or binding["schema"] != BINDING_SCHEMA
            or candidate["schema"] not in (PIECE_SCHEMA, REFINED_SCHEMA, screen.SCHEMA, anchored.SCHEMA)
            or any(row.get("publication_authorized") is not False
                   or row.get("playback_qualified") is not False
                   or row.get("text_basis") != "intended-source-text" for row in (binding, candidate))
            or candidate.get("timing_granularity") != ({REFINED_SCHEMA: GRANULARITY, screen.SCHEMA: screen.GRANULARITY, anchored.SCHEMA: anchored.GRANULARITY}.get(candidate["schema"], "accepted-piece"))
            or binding.get("timing_granularity", "accepted-piece") != candidate["timing_granularity"]
            or binding.get("remote_audio_verified") is not True
            or binding.get("remote_primary_epub_verified") is not True
            or binding.get("source_address_sha256") != sha(canonical(config.base_url))):
        raise ValueError("Unsupported or mismatched private narration candidate")
    for key in ("job_id", "book_id", "plan_sha256", "source_sha256", "m4b_sha256",
                "timeline_sha256", "candidate_sha256"):
        if not is_digest(binding.get(key)) or binding[key] != candidate.get(key):
            raise ValueError("Narration candidate identity mismatch")
    if not is_digest(binding.get("project_id")):
        raise ValueError("Invalid narration project identity")
    size = integer(binding["m4b_bytes"], 1, MAX_AUDIO_BYTES)
    if size != candidate["m4b_bytes"]:
        raise ValueError("Narration audio size mismatch")
    manifest = binding["manifest"]
    identity = AudioIdentity(manifest["source_id"], manifest["item_id"], manifest["audio_revision"])
    if identity.source_id != config.source_id:
        raise ValueError("Narration source does not match configured source")
    identifier(binding["library_id"])
    duration = integer(manifest["duration_ms"], 1, MAX_BOOK_MS)
    timing = candidate["timing"]
    frames = integer(timing["duration_frames"], 1, MAX_BOOK_MS * 24)
    if (timing.get("sample_rate") != SAMPLE_RATE or timing.get("start_frame") != 0
            or timing.get("basis") != "aac-stream-metadata-and-first-packet"
            or timing.get("priming_frames") != 1024
            or binding["candidate_duration_ms"] != duration or binding["duration_delta_ms"] != 0
            or milliseconds(frames) != duration):
        raise ValueError("Narration staging requires exact duration; no retiming")
    if (not isinstance(manifest["tracks"], list) or len(manifest["tracks"]) != 1
            or manifest["tracks"][0] != {"file_id": identifier(manifest["tracks"][0]["file_id"]),
                                         "offset_ms": 0, "duration_ms": duration, "size": size}):
        raise ValueError("Invalid mastered playback track")
    ranges = candidate["piece_ranges"]
    if not isinstance(ranges, list) or not 0 < len(ranges) <= MAX_PIECES:
        raise ValueError("Invalid retained piece inventory")
    previous = 0
    last_segment, last_piece = -1, -1
    last_source = None
    for row in ranges:
        segment = integer(row["segment_index"], 0, MAX_PIECES - 1)
        piece = integer(row["piece_index"], 0, 31)
        if not ((segment == last_segment and piece == last_piece + 1)
                or (segment == last_segment + 1 and piece == 0)):
            raise ValueError("Invalid source piece ordering")
        a = integer(row["untrimmed_start_frame"], 0, duration * 24 + 24)
        b = integer(row["untrimmed_end_frame"], a + 1, duration * 24 + 24)
        start = integer(row["start_frame"], a, b - 1)
        integer(row["end_frame"], start + 1, b)
        if (a < previous or (a - previous not in (0, SAMPLE_RATE))
                or (segment == last_segment and a != previous)
                or (last_segment == -1 and a != 0)):
            raise ValueError("Invalid retained piece timing")
        text = row["source_text"]
        if (not isinstance(text, str) or not 0 < len(text) <= 1200 or not text.strip()
                or sha(text.encode("utf-8")) != row["source_text_sha256"]
                or not is_digest(row["audio_sha256"])):
            raise ValueError("Invalid retained source piece")
        source_start = integer(row["source_start_char"], 0, 2**53 - 1)
        if (integer(row["source_end_char"], 1, 2**53 - 1) != source_start + len(text)
                or (segment == last_segment and source_start != last_source)):
            raise ValueError("Invalid retained source span")
        last_source = row["source_end_char"]
        previous, last_segment, last_piece = b, segment, piece
    if abs(previous - frames) > 24 or timing.get("duration_delta_frames") != frames - previous:
        raise ValueError("Incomplete retained audio coverage")
    if candidate["schema"] == REFINED_SCHEMA:
        ranges = validate_refined(candidate)
        if binding.get("refinement_provenance") != provenance(candidate):
            raise ValueError("Bound refinement provenance differs from candidate")
    elif candidate["schema"] == screen.SCHEMA:
        ranges = screen.validate(candidate)
        if binding.get("refinement_provenance") != screen.provenance(candidate):
            raise ValueError("Bound screen chunk provenance differs from candidate")
    elif candidate["schema"] == anchored.SCHEMA:
        ranges = anchored.validate(candidate, manifest)
        if binding.get("refinement_provenance") != anchored.provenance(candidate):
            raise ValueError("Bound cached speech provenance differs from candidate")
    elif "refinement_provenance" in binding:
        raise ValueError("Unexpected refinement provenance for piece timing")
    windows = candidate_windows({"segments": []}, candidate["timing"], ranges=ranges)
    if windows != candidate["windows"]:
        raise ValueError("Narration windows do not reproduce retained piece ranges")
    rows = []
    for window in windows:
        start, end = window["start_ms"], window["end_ms"]
        if len(window["cues"]) > MAX_CUES:
            raise ValueError("Narration cue limit")
        ready = TranscriptWindow(identity, start, end, tuple(
            Cue(cue["start_ms"], cue["end_ms"], cue["text"]) for cue in window["cues"]))
        encoded = canonical(ready.to_json())
        if len(encoded) > MAX_RESULT_BYTES:
            raise ValueError("Narration window exceeds result limit")
        rows.append((start, end, encoded, sha(encoded)))
    if include_passages:
        from .narrator_source_passages import crossing_passages
        return binding, identity, rows, crossing_passages(ranges, duration)
    return binding, identity, rows


def remote_snapshot(source, token, binding, identity):
    item_id = identity.item_id
    with source._get("/api/items/" + identifier(item_id) + "?expanded=1", token) as response:
        if response.headers.get_content_type() != "application/json":
            raise SourceError("invalid_response")
        item = json.loads(b"".join(source._chunks(response, MAX_METADATA_BYTES, time.monotonic() + 30)))
    manifest = parse_manifest(source.config, item_id, item)
    if (manifest.identity != identity or manifest.to_json() != binding["manifest"]
            or item.get("libraryId") != binding["library_id"]
            or item.get("isInvalid") is not False or item.get("isMissing") is not False):
        raise SourceError("stale_revision")
    media = item["media"]
    audio, ebook = media.get("audioFiles"), media.get("ebookFile")
    if (not isinstance(audio, list) or len(audio) != 1 or not isinstance(ebook, dict)
            or audio[0].get("ino") != manifest.tracks[0].file_id
            or audio[0].get("exclude") or audio[0].get("error")
            or audio[0]["metadata"]["size"] != binding["m4b_bytes"]):
        raise SourceError("stale_revision")
    epub_id = identifier(ebook["ino"])
    meta = ebook["metadata"]
    if (epub_id == manifest.tracks[0].file_id or ebook.get("isSupplementary") is True
            or not isinstance(meta.get("filename"), str) or not meta["filename"].lower().endswith(".epub")
            or str(meta.get("ext", "")).lower().removeprefix(".") != "epub"):
        raise SourceError("invalid_companion")
    size = integer(meta["size"], 1, MAX_EPUB_BYTES)
    snapshot = canonical({"manifest": manifest.to_json(), "audio": audio, "ebook": ebook})
    return snapshot, epub_id, size


def verify_file(source, token, identity, file_id, size, expected):
    digest, received = hashlib.sha256(), 0
    with source._get("/api/items/" + identity.item_id + "/file/" + identifier(file_id), token) as response:
        length = response.headers.get("Content-Length")
        if length is not None and length != str(size):
            raise SourceError("stale_revision")
        for chunk in source._chunks(response, size, time.monotonic() + MAX_READBACK_SECONDS):
            received += len(chunk)
            digest.update(chunk)
    if received != size or digest.hexdigest() != expected:
        raise SourceError("stale_revision")


def verify_remote(source, token, binding, identity):
    before, epub, size = remote_snapshot(source, token, binding, identity)
    track = binding["manifest"]["tracks"][0]["file_id"]
    verify_file(source, token, identity, track, binding["m4b_bytes"], binding["m4b_sha256"])
    verify_file(source, token, identity, epub, size, binding["source_sha256"])
    if remote_snapshot(source, token, binding, identity) != (before, epub, size):
        raise SourceError("stale_revision")
    return sha(before)


def database_path(data_dir):
    return Path(data_dir) / "narrator-source-staged.sqlite3"


def retained_usage(db):
    count, total = db.execute("SELECT count(*),coalesce(sum(bytes),0) FROM books").fetchone()
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_history'").fetchone():
        archived, size = db.execute("SELECT count(*),coalesce(sum(bytes),0) FROM source_history").fetchone()
        count += archived
        total += size
    from .narrator_source_passages import retained_bytes
    return count, total + retained_bytes(db)


def stage(data_dir, source, token, raw, expected):
    from .narrator_source_passages import retain_passages
    binding, identity, rows, passages = validate_bundle(raw, expected, source.config, include_passages=True)
    snapshot = verify_remote(source, token, binding, identity)
    provenance = canonical(binding)
    size = len(provenance) + sum(len(row[2]) for row in rows)
    path = database_path(data_dir)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Invalid private staging store")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=5)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS books (identity TEXT PRIMARY KEY, binding_id TEXT NOT NULL, "
                   "provenance BLOB NOT NULL, remote_snapshot TEXT NOT NULL, bytes INTEGER NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS windows (identity TEXT NOT NULL REFERENCES books(identity), "
                   "start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL, result BLOB NOT NULL, digest TEXT NOT NULL, "
                   "PRIMARY KEY(identity,start_ms,end_ms))")
        key = identity.cache_key()
        existing = db.execute("SELECT binding_id,provenance,remote_snapshot,bytes FROM books WHERE identity=?",
                              (key,)).fetchone()
        reused = existing is not None
        if reused:
            retained = db.execute("SELECT start_ms,end_ms,result,digest FROM windows WHERE identity=? ORDER BY start_ms",
                                  (key,)).fetchall()
            if existing != (expected, provenance, snapshot, size) or retained != rows:
                raise ValueError("Narration staging conflict; existing source preserved")
        else:
            count, total = retained_usage(db)
            if count >= MAX_BOOKS or total + size > MAX_STORE_BYTES:
                raise ValueError("Narration staging quota exceeded")
            db.execute("INSERT INTO books VALUES(?,?,?,?,?)", (key, expected, provenance, snapshot, size))
            db.executemany("INSERT INTO windows VALUES(?,?,?,?,?)", [(key, *row) for row in rows])
        retain_passages(db, identity, expected, passages, MAX_STORE_BYTES, retained_usage)
        db.commit()
    finally:
        db.close()
    return {"schema": SCHEMA, "state": "staged", "source_id": identity.source_id,
            "item_id": identity.item_id, "audio_revision": identity.audio_revision,
            "binding_sha256": expected, "windows": len(rows), "reused": reused,
            "publication_authorized": False, "playback_qualified": False}


def preview(data_dir, source, token, item_id, revision, start, end):
    manifest = source.manifest(item_id, token)
    identity = manifest.identity
    if identity.audio_revision != revision:
        raise SourceError("stale_revision")
    if (type(start) is not int or type(end) is not int or start < 0 or start % MAX_WINDOW_MS
            or end != min(start + MAX_WINDOW_MS, manifest.duration_ms) or end <= start):
        raise ValueError("Invalid staged window bounds")
    path = database_path(data_dir)
    if path.is_symlink() or not path.is_file():
        raise SourceError("not_found")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        db.execute("BEGIN")
        row = db.execute("SELECT b.binding_id,b.provenance,b.remote_snapshot,w.result,w.digest "
                         "FROM books b JOIN windows w ON w.identity=b.identity "
                         "WHERE b.identity=? AND w.start_ms=? AND w.end_ms=?",
                         (identity.cache_key(), start, end)).fetchone()
        from .narrator_source_passages import read_passages
        passages = read_passages(db, identity, row[0], manifest.duration_ms) if row is not None else []
    finally:
        db.close()
    if row is None:
        raise SourceError("not_found")
    binding_id, raw_binding, snapshot, raw, digest = row
    if (not isinstance(raw, bytes) or not isinstance(raw_binding, bytes)
            or len(raw) > MAX_RESULT_BYTES or sha(raw) != digest or len(raw_binding) > MAX_BUNDLE_BYTES):
        raise ValueError("Stored narration window is corrupt")
    binding = json.loads(raw_binding)
    checked_seal(binding, "binding_sha256")
    if (binding["binding_sha256"] != binding_id
            or binding["source_address_sha256"] != sha(canonical(source.config.base_url))
            or binding["manifest"] != manifest.to_json()):
        raise ValueError("Stored narration identity is corrupt")
    value = json.loads(raw)
    if value != TranscriptWindow(identity, start, end, tuple(
            Cue(c["start_ms"], c["end_ms"], c["text"]) for c in value["cues"])).to_json():
        raise ValueError("Stored narration window is invalid")
    from .narrator_source_passages import window_passages
    passage_bounds = window_passages(passages, value)
    current, _, _ = remote_snapshot(source, token, binding, identity)
    if sha(current) != snapshot:
        raise SourceError("stale_revision")
    return {"schema": SCHEMA, "state": "staged", "binding_sha256": binding_id,
            "text_basis": "intended-source-text", "timing_granularity": binding.get("timing_granularity", "accepted-piece"),
            "publication_authorized": False, "playback_qualified": False, "window": value,
            **({"passage_bounds": passage_bounds} if passage_bounds else {}),
            **({"refinement_provenance": binding["refinement_provenance"]}
               if "refinement_provenance" in binding else {})}
