from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace

from .background import BackgroundStore, HEAVY_MODEL, MAX_BOOK_MS, MAX_PARENTS, heavy_profile, profile
from .contract import MAX_WINDOW_MS
from .jobs import MAX_RESULT_BYTES, QueueError
from .storage_snapshot import read_snapshot
from .retirement_audit import audit_live, audit_caches

SCHEMA = "fitbaus.transcript-retirement-plan/v1"
MAX_VALIDATION_BYTES = 64 * 1024 * 1024
VALIDATION_SECONDS = 10
MAX_WINDOWS = (MAX_BOOK_MS + MAX_WINDOW_MS - 1) // MAX_WINDOW_MS


class PlanUnavailable(RuntimeError):
    pass


@dataclass
class ValidationBudget:
    deadline: float
    remaining: int = MAX_VALIDATION_BYTES

    def consume(self, size):
        if time.monotonic() >= self.deadline or size > self.remaining:
            raise PlanUnavailable("retirement_validation_budget")
        self.remaining -= size


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True,
                                     separators=(",", ":")).encode("ascii")).hexdigest()


def validate_parent(db, job, budget):
    if job.start_ms % MAX_WINDOW_MS or not 0 <= job.start_ms <= job.cursor_ms <= job.duration_ms <= MAX_BOOK_MS:
        raise QueueError("background_storage_error")
    if job.cursor_ms != job.duration_ms and job.cursor_ms % MAX_WINDOW_MS:
        raise QueueError("background_storage_error")
    rows = db.execute("""
        SELECT start_ms,end_ms,prepared_id,result_bytes,length(CAST(result AS BLOB)) AS actual_bytes
        FROM windows WHERE parent_id=? ORDER BY start_ms LIMIT ?
    """, (job.id, MAX_WINDOWS + 1)).fetchall()
    if len(rows) > MAX_WINDOWS:
        raise QueueError("background_storage_error")
    cursor = job.start_ms
    evidence = []
    total = 0
    for row in rows:
        size = row["result_bytes"]
        if (row["start_ms"] != cursor or cursor >= job.cursor_ms
                or row["end_ms"] != min(cursor + MAX_WINDOW_MS, job.duration_ms)
                or row["end_ms"] > job.cursor_ms or type(size) is not int
                or not 0 < size <= MAX_RESULT_BYTES or row["actual_bytes"] != size):
            raise QueueError("background_storage_error")
        budget.consume(size)
        prepared = BackgroundStore.prepared(db.execute("""
            SELECT b.*,w.start_ms AS window_start,w.end_ms AS window_end,w.result,w.prepared_id
            FROM books b JOIN windows w ON w.parent_id=b.id
            WHERE b.id=? AND w.start_ms=?
        """, (job.id, cursor)).fetchone())
        if prepared is None or prepared.spec.id != row["prepared_id"]:
            raise QueueError("background_storage_error")
        evidence.append([prepared.spec.id, hashlib.sha256(prepared.result.encode("ascii")).hexdigest()])
        cursor = row["end_ms"]
        total += size
    if cursor != job.cursor_ms:
        raise QueueError("background_storage_error")
    return {"window_count": len(rows), "transcript_bytes": total, "digest": fingerprint(evidence)}


def dependencies(db, parent_id):
    return {
        "staged_visual": db.execute("SELECT 1 FROM visual_candidates WHERE parent_id=?", (parent_id,)).fetchone() is not None,
        "staged_notation": db.execute("SELECT 1 FROM notation_candidates WHERE parent_id=?", (parent_id,)).fetchone() is not None,
        "derived_cache_audit": "not_performed",
    }


def plan_retirement(path, manifest, config, *, data_dir=None, max_bytes=MAX_VALIDATION_BYTES, timeout=VALIDATION_SECONDS):
    identity = manifest.identity
    duration = manifest.duration_ms
    if type(duration) is not int or not 0 < duration <= MAX_BOOK_MS:
        raise PlanUnavailable("retirement_invalid_duration")
    budget = ValidationBudget(time.monotonic() + timeout, max_bytes)
    output = {
        "schema": SCHEMA, "mode": "read_only", "deletion_authorized": False,
        "source_id": identity.source_id, "item_id": identity.item_id,
        "audio_revision": identity.audio_revision, "duration_ms": duration,
        "replacement": None, "candidates": [], "live_jobs": "deferred",
    }
    try:
        with read_snapshot(SimpleNamespace(path=Path(path)), budget.deadline, timeout=0.15) as db:
            rows = db.execute("""
                SELECT * FROM books WHERE source_id=? AND item_id=? AND revision=?
                ORDER BY id LIMIT ?
            """, (identity.source_id, identity.item_id, identity.audio_revision, MAX_PARENTS + 1)).fetchall()
            if len(rows) > MAX_PARENTS:
                raise PlanUnavailable("retirement_parent_limit")
            jobs = [BackgroundStore.row(row) for row in rows]
            replacement = next((job for job in jobs if job.model == HEAVY_MODEL
                                and job.profile == heavy_profile(config)
                                and job.duration_ms == duration and job.start_ms == 0
                                and job.cursor_ms == duration and job.state == "completed"), None)
            if replacement is not None:
                try:
                    proof = validate_parent(db, replacement, budget)
                    output["replacement"] = {"parent_id": replacement.id, "profile": replacement.profile, **proof}
                except (QueueError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
                    output["replacement_error"] = "replacement_integrity_failed"
            else:
                output["replacement_error"] = "complete_compatible_large_v3_missing"
            for job in jobs:
                if job.model == HEAVY_MODEL:
                    continue
                budget.consume(0)
                candidate = {"parent_id": job.id, "model": job.model, "profile": job.profile,
                             "state": job.state, "start_ms": job.start_ms, "cursor_ms": job.cursor_ms,
                             "duration_ms": job.duration_ms, "reasons": []}
                reasons = candidate["reasons"]
                if output["replacement"] is None:
                    reasons.append("replacement_unverified")
                if job.model not in ("tiny", "base", "small") or job.profile != profile(job.model, config):
                    reasons.append("incompatible_profile")
                if job.duration_ms != duration:
                    reasons.append("duration_mismatch")
                if job.state not in ("paused", "failed", "cancelled", "completed"):
                    reasons.append("active_or_pending")
                if job.state == "completed" and job.cursor_ms != job.duration_ms:
                    reasons.append("invalid_completed_state")
                deps = dependencies(db, job.id)
                candidate["dependencies"] = deps
                if deps["staged_visual"] or deps["staged_notation"]:
                    reasons.append("staged_artifacts_present")
                if not reasons:
                    try:
                        candidate.update(validate_parent(db, job, budget))
                    except (QueueError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
                        reasons.append("candidate_integrity_failed")
                candidate["assessment"] = "blocked" if reasons else "review_only"
                output["candidates"].append(candidate)
            budget.consume(0)
        if data_dir is not None:
            output["live_jobs"] = audit_live(data_dir, identity, duration, config, output["replacement"], budget)
            output["derived_caches"] = audit_caches(data_dir, budget)
            output["snapshot_consistency"] = "independent_read_only_snapshots"
            output["runtime_lifecycle"] = "not_observed"
        budget.consume(0)
    except (sqlite3.Error, QueueError, OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        raise PlanUnavailable("retirement_storage_unavailable") from None
    output["validation_bytes"] = max_bytes - budget.remaining
    output["plan_digest"] = fingerprint(output)
    return output
