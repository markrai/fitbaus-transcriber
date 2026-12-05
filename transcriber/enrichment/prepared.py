import json
from pathlib import Path
import re
import sqlite3
import time
from types import SimpleNamespace

from transcriber.audiobookshelf import SourceError, identifier
from transcriber.background import BackgroundStore, HEAVY_MODEL, MAX_BOOK_MS, heavy_profile, profile
from transcriber.contract import Cue, MAX_WINDOW_MS, TranscriptWindow
from transcriber.jobs import QueueError
from transcriber.model import MODELS
from transcriber.storage_snapshot import read_snapshot
from .epub_alignment import MAX_TRANSCRIPT_BYTES
from .epub_enrichment import canonical, prepare_artifact
from .epub_timing import collect_timing


def retained_transcript(database, job_id, engine):
    if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{64}", job_id):
        raise ValueError("Invalid prepared job identity")
    store = SimpleNamespace(path=Path(database))
    try:
        with read_snapshot(store, time.monotonic() + 5) as db:
            job = BackgroundStore.row(db.execute("SELECT * FROM books WHERE id=?", (job_id,)).fetchone())
            expected_profile = (heavy_profile(engine) if job.model == HEAVY_MODEL else
                                profile(job.model, engine) if job.model in MODELS else None)
            if expected_profile is None or job.profile != expected_profile:
                raise QueueError("profile_changed")
            if (job.state != "completed" or job.start_ms != 0 or job.cursor_ms != job.duration_ms
                    or not 0 < job.duration_ms <= MAX_BOOK_MS):
                raise QueueError("complete_transcript_required")
            windows = []
            total = cursor = 0
            rows = db.execute("""
                SELECT b.*,w.start_ms AS window_start,w.end_ms AS window_end,
                       w.result,w.result_bytes,w.prepared_id
                FROM windows w JOIN books b ON b.id=w.parent_id
                WHERE b.id=? ORDER BY w.start_ms
            """, (job_id,))
            for row in rows:
                if (cursor >= job.duration_ms or row["window_start"] != cursor
                        or row["window_end"] != min(cursor + MAX_WINDOW_MS, job.duration_ms)):
                    raise QueueError("complete_transcript_required")
                prepared = BackgroundStore.prepared(row)
                value = json.loads(prepared.result)
                window = TranscriptWindow(job.identity, cursor, row["window_end"],
                                          tuple(Cue(c["start_ms"], c["end_ms"], c["text"]) for c in value["cues"]))
                if (value != window.to_json()
                        or len(prepared.result.encode("ascii")) != row["result_bytes"]):
                    raise QueueError("background_storage_error")
                encoded = canonical(value)
                total += len(encoded)
                if total > MAX_TRANSCRIPT_BYTES:
                    raise QueueError("result_limit")
                windows.append(value)
                cursor = window.end_ms
            if cursor != job.duration_ms:
                raise QueueError("complete_transcript_required")
            return job, tuple(windows)
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, RecursionError):
        raise QueueError("background_storage_error") from None


def prepare_from_retained(database, job_id, engine, library, file_id, root):
    identifier(file_id)
    job, windows = retained_transcript(database, job_id, engine)
    source = library.source
    if source.config.source_id != job.identity.source_id:
        raise SourceError("not_found")

    def authorize():
        manifest = library.authorized(lambda token: source.manifest(job.identity.item_id, token))
        if manifest.identity != job.identity or manifest.duration_ms != job.duration_ms:
            raise SourceError("stale_revision")

    authorize()
    result = library.inspect_companion(job.identity.item_id, file_id,
                                       lambda stream: collect_timing(stream, iter(windows)))
    authorize()
    if retained_transcript(database, job_id, engine) != (job, windows):
        raise QueueError("stale_revision")
    if result["item_id"] != job.identity.item_id or result["file_id"] != file_id:
        raise SourceError("not_found")
    return prepare_artifact(root, {**result, "source_id": job.identity.source_id,
                                   "audio_revision": job.identity.audio_revision,
                                   "profile": job.profile, "duration_ms": job.duration_ms})
