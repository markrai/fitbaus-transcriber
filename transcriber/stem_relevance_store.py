from contextlib import contextmanager
from dataclasses import asdict
import os
from pathlib import Path
import sqlite3
import time

from .stem_relevance import (BookScope, MAX_OBSERVATION_BYTES, WindowObservation,
                             decode_observation, encode_observation)
from .notation_window import digest
from .visual_delivery import canonical

MAX_SCOPES = 64
MAX_ROWS = 16384
MAX_DB_BYTES = 32 * 1024 * 1024


class RelevanceStoreError(RuntimeError):
    pass


def scope_key(scope):
    if type(scope) is not BookScope:
        raise ValueError("Invalid relevance scope")
    return digest(canonical(asdict(scope)))


class RelevanceStore:
    def __init__(self, directory, *, max_scopes=MAX_SCOPES, max_rows=MAX_ROWS):
        if (type(max_scopes) is not int or not 1 <= max_scopes <= MAX_SCOPES
                or type(max_rows) is not int or not 1 <= max_rows <= MAX_ROWS):
            raise ValueError("Invalid relevance storage limits")
        self.directory = Path(directory)
        self.path = self.directory / "relevance.sqlite3"
        self.max_scopes = max_scopes
        self.max_rows = max_rows

    @contextmanager
    def transaction(self):
        db = None
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            os.close(fd)
            db = sqlite3.connect(self.path, timeout=2, isolation_level=None)
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            page = db.execute("PRAGMA page_size").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={MAX_DB_BYTES // page}")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS scopes (
                key TEXT PRIMARY KEY, touched INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS observations (
                scope_key TEXT NOT NULL REFERENCES scopes(key) ON DELETE CASCADE,
                start_ms INTEGER NOT NULL, payload BLOB NOT NULL, checksum TEXT NOT NULL,
                PRIMARY KEY(scope_key,start_ms))""")
            db.execute("CREATE INDEX IF NOT EXISTS relevance_age ON scopes(touched,key)")
            yield db
            db.commit()
        except (OSError, sqlite3.Error):
            if db is not None:
                db.rollback()
            raise RelevanceStoreError("relevance_storage_unavailable") from None
        except BaseException:
            if db is not None:
                db.rollback()
            raise
        finally:
            if db is not None:
                db.close()

    @staticmethod
    def decode(raw, checksum, scope, start):
        try:
            if digest(raw) != checksum:
                raise ValueError()
            row = decode_observation(raw)
            if row.scope != scope or row.start_ms != start:
                raise ValueError()
            return row
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
            raise RelevanceStoreError("relevance_storage_corrupt") from None

    def get(self, scope, start_ms):
        key = scope_key(scope)
        with self.transaction() as db:
            result = db.execute("""SELECT length(payload),checksum FROM observations
                WHERE scope_key=? AND start_ms=?""", (key, start_ms)).fetchone()
            if result is None:
                return None
            size, checksum = result
            if not 0 < size <= MAX_OBSERVATION_BYTES:
                raise RelevanceStoreError("relevance_storage_corrupt")
            raw = db.execute("SELECT payload FROM observations WHERE scope_key=? AND start_ms=?",
                             (key, start_ms)).fetchone()[0]
            return self.decode(raw, checksum, scope, start_ms)

    def observations(self, scope):
        key = scope_key(scope)
        with self.transaction() as db:
            count, largest = db.execute("""SELECT count(*),coalesce(max(length(payload)),0)
                FROM observations WHERE scope_key=?""", (key,)).fetchone()
            if count > 1200 or largest > MAX_OBSERVATION_BYTES:
                raise RelevanceStoreError("relevance_storage_corrupt")
            return tuple(self.decode(raw, checksum, scope, start) for start, raw, checksum in
                         db.execute("""SELECT start_ms,payload,checksum FROM observations
                             WHERE scope_key=? ORDER BY start_ms""", (key,)))

    def put(self, row):
        if type(row) is not WindowObservation:
            raise ValueError("Expected validated relevance observation")
        raw = encode_observation(row)
        key = scope_key(row.scope)
        with self.transaction() as db:
            db.execute("""INSERT INTO scopes VALUES(?,?) ON CONFLICT(key)
                DO UPDATE SET touched=excluded.touched""", (key, time.time_ns()))
            db.execute("""INSERT INTO observations VALUES(?,?,?,?)
                ON CONFLICT(scope_key,start_ms) DO UPDATE SET
                    payload=excluded.payload,checksum=excluded.checksum""",
                       (key, row.start_ms, raw, digest(raw)))
            while (db.execute("SELECT count(*) FROM scopes").fetchone()[0] > self.max_scopes
                   or db.execute("SELECT count(*) FROM observations").fetchone()[0] > self.max_rows):
                oldest = db.execute("SELECT key FROM scopes WHERE key!=? ORDER BY touched,key LIMIT 1",
                                    (key,)).fetchone()
                if oldest is None:
                    raise RelevanceStoreError("relevance_storage_limit")
                db.execute("DELETE FROM scopes WHERE key=?", oldest)
