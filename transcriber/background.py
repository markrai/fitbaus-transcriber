from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
import shutil
import tempfile
import threading
import time

from .audiobookshelf import SourceError, MAX_TRACK_BYTES
from .contract import AudioIdentity, Cue, MAX_WINDOW_MS, SCHEMA, TranscriptWindow
from .engine import EngineError, WhisperCpuEngine
from .diagnostics import ENGINE_FAILURES, log_failure
from .inference_process import supervised_window
from .jobs import Job, JobSpec, MAX_RESULT_BYTES, QueueError
from .model import model_directory, model_present, model_spec
from .qualification import load_record
from .resources import admission, snapshot
from .storage_snapshot import read_snapshot

MAX_PARENTS = 32
MAX_BOOK_MS = 100 * 60 * 60 * 1000
MAX_STAGE_BYTES = 128 * 1024 * 1024
REFRESH_COOLDOWN = 60
HEAVY_MODEL = "large-v3"
HEAVY_REVISION = "edaa852ec7e145841d8ffdb056a99866b5f0a478"


def heavy_profile(config):
    return "faster-whisper-1.2.1-large-v3-fp16-" + HEAVY_REVISION + "-beam5-segments-v1:" + (config.language or "auto")


def profile(name, config):
    return model_spec(name).engine_id + "-segments-v1:" + (config.language or "auto")


def preferred_profiles(config):
    return (heavy_profile(config), *(profile(name, config) for name in ("small", "base", "tiny")))


@dataclass(frozen=True)
class BookJob:
    identity: AudioIdentity
    model: str
    profile: str
    duration_ms: int
    start_ms: int
    cursor_ms: int
    state: str
    error: str | None

    @property
    def id(self):
        data = ["fitbaus-background-v1", self.identity.source_id, self.identity.item_id,
                self.identity.audio_revision, self.profile, self.start_ms, self.duration_ms]
        return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode("ascii")).hexdigest()

    def status(self, state=None):
        return {"job_id": self.id, "source_id": self.identity.source_id,
                "item_id": self.identity.item_id, "audio_revision": self.identity.audio_revision,
                "model": self.model, "profile": self.profile, "start_ms": self.start_ms,
                "end_ms": self.duration_ms, "processed_ms": self.cursor_ms - self.start_ms,
                "total_ms": self.duration_ms - self.start_ms, "next_ms": self.cursor_ms,
                "state": state or self.state, "error": self.error}


@dataclass(frozen=True)
class PreparedSpec(JobSpec):
    parent_id: str

    @property
    def id(self):
        return prepared_id(self.parent_id, self.start_ms, self.end_ms)


def prepared_id(parent_id, start, end):
    return hashlib.sha256(json.dumps(["fitbaus-prepared-v1", parent_id, start, end],
                                    separators=(",", ":")).encode("ascii")).hexdigest()


class BackgroundStore:
    def __init__(self, directory, max_parents=MAX_PARENTS, max_bytes=MAX_STAGE_BYTES):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "background.sqlite3"
        self.max_parents = max_parents
        self.max_bytes = max_bytes
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS books (
                id TEXT PRIMARY KEY, source_id TEXT NOT NULL, item_id TEXT NOT NULL,
                revision TEXT NOT NULL, model TEXT NOT NULL, profile TEXT NOT NULL,
                duration_ms INTEGER NOT NULL, start_ms INTEGER NOT NULL, cursor_ms INTEGER NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('pending','paused','failed','completed','cancelled')),
                error TEXT, touched INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS windows (
                parent_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
                result TEXT NOT NULL, result_bytes INTEGER NOT NULL,
                PRIMARY KEY(parent_id,start_ms))""")
            if "prepared_id" not in {row["name"] for row in db.execute("PRAGMA table_info(windows)")}:
                db.execute("ALTER TABLE windows ADD COLUMN prepared_id TEXT")
            for row in db.execute("SELECT parent_id,start_ms,end_ms FROM windows WHERE prepared_id IS NULL").fetchall():
                db.execute("UPDATE windows SET prepared_id=? WHERE parent_id=? AND start_ms=?",
                           (prepared_id(row["parent_id"], row["start_ms"], row["end_ms"]), row["parent_id"], row["start_ms"]))
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS prepared_window_id ON windows(prepared_id)")
            db.execute("CREATE INDEX IF NOT EXISTS prepared_book_identity ON books(source_id,item_id,revision)")
            db.execute("""CREATE TABLE IF NOT EXISTS visual_candidates (
                parent_id TEXT PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
                candidate_id TEXT NOT NULL, payload BLOB NOT NULL, payload_bytes INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS notation_candidates (
                parent_id TEXT PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
                candidate_id TEXT NOT NULL, payload BLOB NOT NULL, payload_bytes INTEGER NOT NULL)""")

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            page_size = db.execute("PRAGMA page_size").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={max(1024, (self.max_bytes * 2 + 8 * 1024 * 1024) // page_size)}")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except sqlite3.Error:
            db.rollback()
            raise QueueError("background_storage_error") from None
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def row(value):
        if value is None:
            raise QueueError("background_not_found")
        job = BookJob(AudioIdentity(value["source_id"], value["item_id"], value["revision"]),
                      value["model"], value["profile"], value["duration_ms"], value["start_ms"],
                      value["cursor_ms"], value["state"], value["error"])
        if job.id != value["id"] or not job.start_ms <= job.cursor_ms <= job.duration_ms:
            raise QueueError("background_storage_error")
        return job

    def get(self, job_id):
        with self.transaction() as db:
            return self.row(db.execute("SELECT * FROM books WHERE id=?", (job_id,)).fetchone())

    def submit(self, identity, name, model_profile, duration, start=0):
        if type(start) is not int or type(duration) is not int or not 0 <= start < duration <= MAX_BOOK_MS:
            raise ValueError("Invalid book interval")
        if start % MAX_WINDOW_MS:
            raise ValueError("Start must be window aligned")
        job = BookJob(identity, name, model_profile, duration, start, start, "pending", None)
        with self.transaction() as db:
            previous = db.execute("SELECT * FROM books WHERE id=?", (job.id,)).fetchone()
            if previous is not None:
                return self.row(previous)
            if db.execute("SELECT count(*) FROM books").fetchone()[0] >= self.max_parents:
                raise QueueError("background_full")
            db.execute("INSERT INTO books VALUES(?,?,?,?,?,?,?,?,?,'pending',NULL,?)",
                       (job.id, identity.source_id, identity.item_id, identity.audio_revision,
                        name, model_profile, duration, start, start, time.time_ns()))
        return job

    def superior_for_item(self, manifest, config):
        with self.transaction() as db:
            return self._superior_for_item(db, manifest.identity, manifest.duration_ms, config)

    def _superior_for_item(self, db, identity, duration, config):
        row = db.execute("""
                SELECT b.* FROM books b
                WHERE b.source_id=? AND b.item_id=? AND b.revision=?
                    AND b.model=? AND b.profile=? AND b.duration_ms=?
                    AND b.start_ms=0 AND b.cursor_ms=b.duration_ms AND b.state='completed'
                    AND (SELECT count(*) FROM windows w WHERE w.parent_id=b.id
                         AND w.start_ms>=0 AND w.start_ms<b.duration_ms
                         AND w.start_ms % ?=0 AND w.end_ms=min(w.start_ms+?,b.duration_ms))=?
                LIMIT 1
            """, (identity.source_id, identity.item_id, identity.audio_revision,
                  HEAVY_MODEL, heavy_profile(config), duration, MAX_WINDOW_MS, MAX_WINDOW_MS,
                  (duration + MAX_WINDOW_MS - 1) // MAX_WINDOW_MS)).fetchone()
        if row is None:
            return None
        job = self.row(row)
        return {**job.status(), "quality": "above_small", "origin": "external"}

    def for_item(self, source_id, item_id):
        with self.transaction() as db:
            return [self.row(row) for row in db.execute(
                "SELECT * FROM books WHERE source_id=? AND item_id=? AND model<>? ORDER BY touched DESC",
                (source_id, item_id, HEAVY_MODEL))]

    def transition(self, job_id, state, error=None):
        with self.transaction() as db:
            current = self.row(db.execute("SELECT * FROM books WHERE id=?", (job_id,)).fetchone())
            if current.state in ("completed", "cancelled"):
                return current
            db.execute("UPDATE books SET state=?,error=?,touched=? WHERE id=?",
                       (state, error, time.time_ns(), job_id))
            return self.row(db.execute("SELECT * FROM books WHERE id=?", (job_id,)).fetchone())

    def checkpoint(self, job, window):
        if not isinstance(window, TranscriptWindow) or (
                window.identity, window.start_ms, window.end_ms) != (
                job.identity, job.cursor_ms, min(job.cursor_ms + MAX_WINDOW_MS, job.duration_ms)):
            raise QueueError("invalid_result")
        result = json.dumps(window.to_json(), ensure_ascii=True, separators=(",", ":"))
        size = len(result.encode("ascii"))
        if size > MAX_RESULT_BYTES:
            raise QueueError("result_limit")
        with self.transaction() as db:
            current = self.row(db.execute("SELECT * FROM books WHERE id=?", (job.id,)).fetchone())
            if current.state != "pending" or current.cursor_ms != job.cursor_ms:
                return current
            total = db.execute("SELECT coalesce(sum(result_bytes),0) FROM windows").fetchone()[0]
            if total + size > self.max_bytes:
                raise QueueError("background_storage_full")
            db.execute("INSERT INTO windows(parent_id,start_ms,end_ms,result,result_bytes,prepared_id) VALUES(?,?,?,?,?,?)",
                       (job.id, window.start_ms, window.end_ms, result, size,
                        prepared_id(job.id, window.start_ms, window.end_ms)))
            state = "completed" if window.end_ms == job.duration_ms else "pending"
            db.execute("UPDATE books SET cursor_ms=?,state=?,error=NULL,touched=? WHERE id=?",
                       (window.end_ms, state, time.time_ns(), job.id))
            return self.row(db.execute("SELECT * FROM books WHERE id=?", (job.id,)).fetchone())

    @staticmethod
    def prepared(row):
        if row is None:
            return None
        try:
            spec = PreparedSpec(AudioIdentity(row["source_id"], row["item_id"], row["revision"]),
                                row["window_start"], row["window_end"], row["profile"], row["id"])
            raw = row["result"]
            if len(raw.encode("ascii")) > MAX_RESULT_BYTES or spec.id != row["prepared_id"]:
                raise ValueError
            value = json.loads(raw)
            identity = AudioIdentity(value["source_id"], value["item_id"], value["audio_revision"])
            coverage = value["coverage"]
            window = TranscriptWindow(identity, coverage["start_ms"], coverage["end_ms"],
                                      tuple(Cue(c["start_ms"], c["end_ms"], c["text"]) for c in value["cues"]))
            if value["schema"] != SCHEMA or (identity, window.start_ms, window.end_ms) != (
                    spec.identity, spec.start_ms, spec.end_ms):
                raise ValueError
            return Job(spec, "ready", 0, None, raw)
        except (ValueError, TypeError, KeyError, RecursionError):
            raise QueueError("background_storage_error") from None

    def find_prepared(self, spec, config):
        with self.transaction() as db:
            return self._find_prepared(db, spec, config)

    def _find_prepared(self, db, spec, config):
        profiles = preferred_profiles(config)
        row = db.execute("""
            SELECT b.*,w.start_ms AS window_start,w.end_ms AS window_end,w.result,w.prepared_id
            FROM books b JOIN windows w ON w.parent_id=b.id
            WHERE b.source_id=? AND b.item_id=? AND b.revision=? AND w.start_ms=? AND w.end_ms=?
                AND b.profile IN (?,?,?,?) AND w.end_ms<=b.cursor_ms
            ORDER BY CASE b.profile WHEN ? THEN 0 WHEN ? THEN 1 WHEN ? THEN 2 ELSE 3 END,b.id LIMIT 1
        """, (spec.identity.source_id, spec.identity.item_id, spec.identity.audio_revision,
              spec.start_ms, spec.end_ms, *profiles, *profiles[:3])).fetchone()
        return self.prepared(row)


    def get_prepared(self, job_id):
        with self.transaction() as db:
            return self._get_prepared(db, job_id)

    def _get_prepared(self, db, job_id):
        row = db.execute("""
            SELECT b.*,w.start_ms AS window_start,w.end_ms AS window_end,w.result,w.prepared_id
            FROM windows w JOIN books b ON b.id=w.parent_id
            WHERE w.prepared_id=? AND w.end_ms<=b.cursor_ms
        """, (job_id,)).fetchone()
        return self.prepared(row)


    def notation_neighbors(self, spec):
        with self.transaction() as db:
            return self._notation_neighbors(db, spec)

    def _notation_neighbors(self, db, spec):
        neighbors = []
        for column, edge in (("end_ms", spec.start_ms), ("start_ms", spec.end_ms)):
            rows = db.execute(f"""
                SELECT b.*,w.start_ms AS window_start,w.end_ms AS window_end,w.result,w.prepared_id
                FROM windows w JOIN books b ON b.id=w.parent_id
                WHERE w.parent_id=? AND b.source_id=? AND b.item_id=? AND b.revision=?
                AND b.profile=? AND w.end_ms<=b.cursor_ms AND w.{column}=?
                ORDER BY w.prepared_id LIMIT 2
            """, (spec.parent_id, spec.identity.source_id, spec.identity.item_id,
                  spec.identity.audio_revision, spec.profile, edge)).fetchall()
            neighbors.append(self.prepared(rows[0]) if len(rows) == 1 else None)
        return tuple(neighbors)


    def discard(self, job_id):
        with self.transaction() as db:
            job = self.row(db.execute("SELECT * FROM books WHERE id=?", (job_id,)).fetchone())
            if job.state not in ("paused", "failed", "cancelled", "completed"):
                raise QueueError("background_not_discardable")
            db.execute("DELETE FROM books WHERE id=?", (job_id,))


class Background:
    def __init__(self, runner, store, clock=time.monotonic, execute=supervised_window):
        self.runner = runner
        self.store = store
        self.config = runner.engine.config
        self.clock = clock
        self.execute = execute
        self.lock = threading.RLock()
        self.pending = OrderedDict()
        self.guards = {}
        self.current = None
        self.control = None
        self.closed = False
        self.defer_until = 0
        self.spool = None
        self.spool_key = None
        self.spool_ready = False

    def authorize(self, job, token, exact=True):
        manifest = self.runner.source.manifest(job.identity.item_id, token)
        if (manifest.identity.source_id, manifest.identity.item_id) != (
                job.identity.source_id, job.identity.item_id):
            raise SourceError("not_found")
        if exact and (manifest.identity != job.identity or manifest.duration_ms != job.duration_ms):
            raise SourceError("stale_revision")
        if exact and job.profile != profile(job.model, self.config):
            raise QueueError("profile_changed")
        return manifest

    def check_model(self, name, require_memory=True):
        model_spec(name)
        directory = self.runner.directory
        if not model_present(model_directory(directory, name)):
            raise QueueError("model_not_prepared")
        resources = snapshot()
        record = load_record(directory, name, self.config, resources)
        if name != "tiny" and record.get("state") not in ("live_candidate", "background_candidate"):
            raise QueueError("model_not_qualified")
        gate = admission(name, resources, record.get("peak_rss_bytes"))
        if require_memory and not gate["allowed"]:
            raise QueueError("resource_unavailable")

    def grant(self, job_id, token, refresh, guard):
        if guard is not None and not guard():
            raise SourceError("unauthorized")
        if self.current == job_id and self.control is not None:
            self.control.cancel()
        self.pending[job_id] = (token, refresh, None)
        if guard is None:
            self.guards.pop(job_id, None)
        else:
            self.guards[job_id] = guard

    def release(self, job_id):
        self.pending.pop(job_id, None)
        self.guards.pop(job_id, None)

    def revoke_paired(self):
        with self.lock:
            for job_id, guard in list(self.guards.items()):
                if guard():
                    continue
                self.release(job_id)
                if self.current == job_id and self.control is not None:
                    self.control.cancel()
            if self.current is None and self.spool_key and self.spool_key[0] not in self.pending:
                self.drop_spool()

    def active_grant(self, job_id):
        guard = self.guards.get(job_id)
        return job_id in self.pending and (guard is None or guard())

    def submit(self, identity, name, token, start=0, *, refresh=None, guard=None, preserve_active=False):
        manifest = self.runner.source.manifest(identity.item_id, token)
        if manifest.identity != identity:
            raise SourceError("stale_revision")
        self.check_model(name, require_memory=False)
        with self.lock:
            if self.store.superior_for_item(manifest, self.config) is not None:
                raise QueueError("superior_transcript_available")
            if self.closed:
                raise QueueError("worker_unavailable")
            if guard is not None and not guard():
                raise SourceError("unauthorized")
            job = self.store.submit(identity, name, profile(name, self.config), manifest.duration_ms, start)
            if job.state == "pending" and not (preserve_active and self.active_grant(job.id)):
                self.grant(job.id, token, refresh, guard)
            return self.status(job)

    def status(self, job):
        with self.lock:
            job = self.store.get(job.id)
            state = job.state
            authorized = self.active_grant(job.id)
            if state == "pending":
                state = ("processing" if self.current == job.id else "queued"
                         if authorized
                         else "waiting_credentials")
                if state == "queued" and self.clock() < self.defer_until:
                    state = "waiting_resources"
            result = job.status(state)
            entry = self.pending.get(job.id) if authorized else None
            result["authorization_active"] = entry is not None
            result["authorization_remaining_seconds"] = None if entry else 0
            result["authorization_renewable"] = bool(entry and entry[1])
            return result

    def action(self, job_id, token, action, *, refresh=None, guard=None, preserve_active=False):
        job = self.store.get(job_id)
        if job.model == HEAVY_MODEL:
            self.authorize(job, token, exact=False)
            raise QueueError("external_transcript_read_only")
        manifest = self.authorize(job, token, exact=action in ("resume", "reauthorize"))
        if action in ("resume", "reauthorize"):
            if self.store.superior_for_item(manifest, self.config) is not None:
                raise QueueError("superior_transcript_available")
        if action == "resume" and job.state not in ("completed", "cancelled"):
            self.check_model(job.model, require_memory=False)
        with self.lock:
            if self.closed:
                raise QueueError("worker_unavailable")
            job = self.store.get(job_id)
            if guard is not None and not guard():
                raise SourceError("unauthorized")
            if preserve_active and action == "resume" and self.active_grant(job_id):
                return self.status(job)
            if action == "reauthorize":
                if job.state == "pending" and job_id not in self.pending and self.current != job_id:
                    self.check_model(job.model, require_memory=False)
                    self.grant(job_id, token, None, guard)
            elif action == "resume":
                if job.state not in ("completed", "cancelled"):
                    job = self.store.transition(job_id, "pending")
                    self.grant(job_id, token, refresh, guard)
            else:
                if action == "discard":
                    if self.current == job_id:
                        raise QueueError("background_busy")
                    self.store.discard(job_id)
                    self.release(job_id)
                    return {"job_id": job_id, "discarded": True}
                if self.current == job_id and self.control is not None:
                    self.control.cancel()
                self.release(job_id)
                if self.current is None and self.spool_key and self.spool_key[0] == job_id:
                    self.drop_spool()
                job = self.store.transition(job_id, "paused" if action == "pause" else "cancelled")
            return self.status(job)

    def expire(self):
        with self.lock:
            if self.current is None and self.spool_key and self.spool_key[0] not in self.pending:
                self.drop_spool()

    def take(self, control):
        with self.lock:
            if self.closed or self.clock() < self.defer_until:
                return None
            for job_id, (token, _, _) in list(self.pending.items()):
                guard = self.guards.get(job_id)
                if guard is not None and not guard():
                    self.release(job_id)
                    continue
                job = self.store.get(job_id)
                if job.state != "pending":
                    self.release(job_id)
                    continue
                self.current, self.control = job_id, control
                return job, token
            if self.current is None:
                self.drop_spool()
            return None

    def drop_spool(self):
        if self.spool is not None:
            self.spool.close()
        self.spool = None
        self.spool_key = None
        self.spool_ready = False

    def prepare_spool(self, job, manifest, end, token):
        track = next((t for t in manifest.tracks if t.offset_ms <= job.cursor_ms
                      and end <= t.offset_ms + t.duration_ms), None)
        if track is None or track.size > MAX_TRACK_BYTES:
            self.drop_spool()
            return None
        key = (job.id, track.file_id, hashlib.sha256(token.encode("ascii")).digest())
        if self.spool_key != key:
            self.drop_spool()
            if shutil.disk_usage(self.runner.directory).free < track.size + 256 * 1024 * 1024:
                raise QueueError("background_disk_full")
            self.spool = tempfile.TemporaryFile(dir=self.runner.directory)
            self.spool_key = key
        return self.spool.fileno(), track.file_id, self.spool_ready

    def preempt(self):
        with self.lock:
            if self.control is not None:
                self.control.cancel()

    def renew(self, job, token, control):
        with self.lock:
            entry = self.pending.get(job.id)
            if entry is None or entry[0] != token or control.cancelled():
                return
            _, refresh, last = entry
            now = self.clock()
            if refresh is None or (last is not None and now - last < REFRESH_COOLDOWN):
                self.release(job.id)
                self.drop_spool()
                return
        try:
            access, replacement = self.runner.source.refresh_session(refresh)
            self.authorize(job, access)
        except (SourceError, QueueError, OSError):
            with self.lock:
                if self.pending.get(job.id) is entry:
                    self.release(job.id)
                    self.drop_spool()
            return
        with self.lock:
            if self.pending.get(job.id) is entry:
                self.pending[job.id] = (access, replacement, self.clock())
                self.drop_spool()

    def _superseded(self, job, end):
        try:
            with read_snapshot(self.store, time.monotonic() + 0.25) as db:
                if self.store._superior_for_item(db, job.identity, job.duration_ms, self.config) is None:
                    return False
                spec = JobSpec(job.identity, job.cursor_ms, end, job.profile)
                selected = self.store._find_prepared(db, spec, self.config)
                return selected is not None and selected.spec.profile == heavy_profile(self.config)
        except (sqlite3.Error, QueueError, OSError, ValueError):
            return False

    def step(self, job, token, control):
        started = time.monotonic()
        end = min(job.cursor_ms + MAX_WINDOW_MS, job.duration_ms)
        try:
            with self.runner.store.worker() as fd:
                with self.lock:
                    if control.cancelled():
                        return
                    guard = self.guards.get(job.id)
                    if guard is not None and not guard():
                        self.release(job.id)
                        control.cancel()
                        return
                manifest = self.authorize(job, token)
                if self._superseded(job, end):
                    raise QueueError("superior_transcript_available")
                self.check_model(job.model)
                engine = WhisperCpuEngine(self.runner.directory, self.config, model_name=job.model)
                spool = self.prepare_spool(job, manifest, end, token) if self.execute is supervised_window else None
                next_check = time.monotonic() + 1

                def cancelled():
                    nonlocal next_check
                    if control.cancelled():
                        return True
                    now = time.monotonic()
                    if now >= next_check:
                        next_check = now + 1
                        with self.lock:
                            if control.cancelled():
                                return True
                            guard = self.guards.get(job.id)
                            if guard is not None and not guard():
                                self.release(job.id)
                                control.cancel()
                                return True
                        if self._superseded(job, end):
                            raise QueueError("superior_transcript_available")
                    return False

                args = (self.runner.source, job.identity, token, self.runner.directory,
                        engine, job.cursor_ms, end, cancelled, fd)
                window = self.execute(*args, spool=spool) if spool is not None else self.execute(*args)
                if spool is not None:
                    self.spool_ready = True
                self.authorize(job, token)
                if self._superseded(job, end):
                    raise QueueError("superior_transcript_available")
                with self.lock:
                    guard = self.guards.get(job.id)
                    if guard is not None and not guard():
                        self.release(job.id)
                        control.cancel()
                    if not control.cancelled():
                        current = self.store.checkpoint(job, window)
                        if current.state == "completed":
                            self.release(job.id)
        except (SourceError, EngineError, QueueError, OSError) as error:
            if isinstance(error, SourceError) and error.code == "unauthorized":
                self.renew(job, token, control)
                return
            with self.lock:
                if not control.cancelled():
                    code = str(error) if isinstance(error, (SourceError, EngineError, QueueError)) else "background_unavailable"
                    if code == "superior_transcript_available":
                        self.store.transition(job.id, "paused", code)
                        self.release(job.id)
                    elif code in ("worker_busy", "resource_unavailable"):
                        self.defer_until = self.clock() + 5
                    elif code == "forbidden":
                        pending = self.pending.get(job.id)
                        if pending is not None and pending[0] == token:
                            self.release(job.id)
                        self.drop_spool()
                    else:
                        if isinstance(error, EngineError) and code not in ENGINE_FAILURES:
                            code = "engine_failed"
                        self.store.transition(job.id, "failed", code)
                        log_failure("background", job.model, job.cursor_ms, end, code, error, started)
                        self.release(job.id)
        except Exception as error:
            with self.lock:
                if not control.cancelled():
                    self.store.transition(job.id, "failed", "internal_error")
                    log_failure("background", job.model, job.cursor_ms, end, "internal_error", error, started)
                    self.release(job.id)
        finally:
            with self.lock:
                self.current = None
                self.control = None
                if not self.spool_ready or job.id not in self.pending or self.closed:
                    self.drop_spool()
            with control.gate:
                control.finished = True

    def close(self):
        with self.lock:
            self.closed = True
            self.pending.clear()
            self.guards.clear()
            if self.control is not None:
                self.control.cancel()
            else:
                self.drop_spool()
