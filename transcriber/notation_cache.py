from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from .notation_window import MAX_WINDOW_BYTES
from .visual_delivery import canonical

MAX_ENTRIES = 512
MAX_BYTES = 64 * 1024 * 1024


class NotationCacheError(RuntimeError):
    pass


class NotationCache:
    def __init__(self, directory, max_entries=MAX_ENTRIES, max_bytes=MAX_BYTES):
        if not 1 <= max_entries <= MAX_ENTRIES or not 1 <= max_bytes <= MAX_BYTES:
            raise ValueError("Invalid notation cache limits")
        self.directory = Path(directory)
        self.path = self.directory / "notation.sqlite3"
        self.max_entries = max_entries
        self.max_bytes = max_bytes

    @contextmanager
    def transaction(self):
        db = None
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            os.close(fd)
            db = sqlite3.connect(self.path, timeout=2, isolation_level=None)
            db.execute("PRAGMA synchronous=FULL")
            page_size = db.execute("PRAGMA page_size").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={(2 * MAX_BYTES + 8 * 1024 * 1024) // page_size}")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS entries (
                key TEXT PRIMARY KEY, payload BLOB NOT NULL, sha256 TEXT NOT NULL,
                size INTEGER NOT NULL CHECK(size > 0), touched INTEGER NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS notation_age ON entries(touched,key)")
            yield db
            db.commit()
        except (OSError, sqlite3.Error) as error:
            if db is not None:
                db.rollback()
            raise NotationCacheError("notation_cache_unavailable") from None
        except BaseException:
            if db is not None:
                db.rollback()
            raise
        finally:
            if db is not None:
                db.close()

    @staticmethod
    def validate_key(key):
        if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("Invalid notation cache key")

    def get(self, key):
        self.validate_key(key)
        with self.transaction() as db:
            row = db.execute("SELECT size,length(payload),sha256 FROM entries WHERE key=?", (key,)).fetchone()
            if row is None:
                return None
            size, actual, checksum = row
            if type(size) is not int or not 0 < size <= min(self.max_bytes, MAX_WINDOW_BYTES) or size != actual:
                raise NotationCacheError("notation_cache_corrupt")
            raw = db.execute("SELECT payload FROM entries WHERE key=?", (key,)).fetchone()[0]
            try:
                if not isinstance(raw, bytes) or hashlib.sha256(raw).hexdigest() != checksum:
                    raise ValueError()
                value = json.loads(raw)
                if canonical(value) != raw or hashlib.sha256(canonical(value["binding"])).hexdigest() != key:
                    raise ValueError()
            except (ValueError, TypeError, KeyError, RecursionError):
                raise NotationCacheError("notation_cache_corrupt") from None
            db.execute("UPDATE entries SET touched=? WHERE key=?", (time.time_ns(), key))
            return value

    def put(self, key, value):
        self.validate_key(key)
        if hashlib.sha256(canonical(value["binding"])).hexdigest() != key:
            raise ValueError("Notation cache key mismatch")
        raw = canonical(value)
        size = len(raw)
        if not 0 < size <= min(self.max_bytes, MAX_WINDOW_BYTES):
            return False
        with self.transaction() as db:
            db.execute("DELETE FROM entries WHERE key=?", (key,))
            count, total = db.execute("SELECT count(*),coalesce(sum(size),0) FROM entries").fetchone()
            while count >= self.max_entries or total + size > self.max_bytes:
                row = db.execute("SELECT key,size FROM entries ORDER BY touched,key LIMIT 1").fetchone()
                if row is None:
                    raise NotationCacheError("notation_cache_unavailable")
                db.execute("DELETE FROM entries WHERE key=?", (row[0],))
                count -= 1
                total -= row[1]
            db.execute("INSERT INTO entries VALUES(?,?,?,?,?)",
                       (key, raw, hashlib.sha256(raw).hexdigest(), size, time.time_ns()))
        return True
