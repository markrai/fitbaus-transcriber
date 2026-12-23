import json

from .contract import MAX_WINDOW_MS
from .narrator_synthesis import canonical, is_digest, sha
from .workbench.narrator_timing import milliseconds

MAX_PASSAGES = 1200
MAX_PASSAGE_BYTES = 256 * 1024


def crossing_passages(ranges, duration):
    result = []
    for row in ranges:
        start = milliseconds(row["start_frame"])
        end = min(milliseconds(row["end_frame"]), duration)
        if start // MAX_WINDOW_MS != (end - 1) // MAX_WINDOW_MS:
            result.append([start, end, sha(row["source_text"].encode("utf-8"))])
    validate_passages(result, duration)
    return result


def validate_passages(rows, duration):
    if not isinstance(rows, list) or len(rows) > MAX_PASSAGES:
        raise ValueError("Invalid source passage inventory")
    previous = 0
    for row in rows:
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("Invalid source passage")
        start, end, digest = row
        if (type(start) is not int or type(end) is not int or not previous <= start < end <= duration
                or start // MAX_WINDOW_MS == (end - 1) // MAX_WINDOW_MS or not is_digest(digest)):
            raise ValueError("Invalid crossing source passage")
        previous = end


def table_exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_passages'").fetchone() is not None


def retained_bytes(db):
    if not table_exists(db):
        return 0
    return db.execute("SELECT coalesce(sum(length(result)),0) FROM source_passages").fetchone()[0]


def retain_passages(db, identity, binding_id, passages, quota, usage):
    raw = canonical(passages)
    if len(raw) > MAX_PASSAGE_BYTES:
        raise ValueError("Source passage inventory exceeds limit")
    db.execute("CREATE TABLE IF NOT EXISTS source_passages (identity TEXT NOT NULL, binding_id TEXT NOT NULL, "
               "result BLOB NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(identity,binding_id))")
    key = identity.cache_key()
    existing = db.execute("SELECT result,digest FROM source_passages WHERE identity=? AND binding_id=?",
                          (key, binding_id)).fetchone()
    if existing is not None:
        if existing != (raw, sha(raw)):
            raise ValueError("Retained source passage inventory changed")
        return
    if not passages:
        return
    if usage(db)[1] + len(raw) > quota:
        raise ValueError("Source passage inventory exceeds staging quota")
    db.execute("INSERT INTO source_passages VALUES(?,?,?,?)", (key, binding_id, raw, sha(raw)))


def read_passages(db, identity, binding_id, duration):
    if not table_exists(db):
        return []
    row = db.execute("SELECT result,digest FROM source_passages WHERE identity=? AND binding_id=?",
                     (identity.cache_key(), binding_id)).fetchone()
    if row is None:
        return []
    raw, digest = row
    if not isinstance(raw, bytes) or len(raw) > MAX_PASSAGE_BYTES or sha(raw) != digest:
        raise ValueError("Corrupt source passage inventory")
    passages = json.loads(raw)
    validate_passages(passages, duration)
    return passages


def window_passages(passages, window):
    start = window["coverage"]["start_ms"]
    end = window["coverage"]["end_ms"]
    if not passages:
        return []
    cues = {(cue["start_ms"], cue["end_ms"], sha(cue["text"].encode("utf-8"))): index
            for index, cue in enumerate(window["cues"])}
    result = []
    for first, last, digest in passages:
        if first >= end:
            break
        if last <= start:
            continue
        index = cues.get((max(first, start), min(last, end), digest))
        if index is None:
            raise ValueError("Source passage does not match verified window")
        result.append({"cue_index": index, "start_ms": first, "end_ms": last})
    return result
