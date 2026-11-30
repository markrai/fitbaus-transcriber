from contextlib import contextmanager
import hashlib
from pathlib import Path
from types import SimpleNamespace

from .contract import MAX_WINDOW_MS
from .jobs import JobStore, MAX_RESULT_BYTES, QueueError
from .notation_window import SourceWindow
from .runner import engine_profile
from .storage_snapshot import read_snapshot


@contextmanager
def existing_snapshot(path, budget):
    budget.consume(0)
    try:
        path.stat()
    except FileNotFoundError:
        yield None
        return
    with read_snapshot(SimpleNamespace(path=path), budget.deadline, timeout=0.15) as db:
        yield db


def audit_live(directory, identity, duration, config, replacement, budget):
    result = {"state": "not_present", "other_revision_count": 0, "candidates": [],
              "runtime_leases": "not_observed", "deletion_authorized": False}
    with existing_snapshot(Path(directory) / "queue" / "jobs.sqlite3", budget) as db:
        if db is None:
            return result
        result["state"] = "inspected"
        result["other_revision_count"] = db.execute("""
            SELECT count(*) FROM jobs WHERE source_id=? AND item_id=? AND revision<>?
        """, (identity.source_id, identity.item_id, identity.audio_revision)).fetchone()[0]
        rows = db.execute("""
            SELECT id,source_id,item_id,revision,start_ms,end_ms,profile,state,attempts,error,
                   result_bytes,length(CAST(result AS BLOB)) AS actual_bytes
            FROM jobs WHERE source_id=? AND item_id=? AND revision=? ORDER BY id LIMIT 4097
        """, (identity.source_id, identity.item_id, identity.audio_revision)).fetchall()
        if len(rows) > 4096:
            raise QueueError("retirement_live_limit")
        for row in rows:
            budget.consume(0)
            reasons = []
            candidate = {"job_id": row["id"], "profile": row["profile"], "state": row["state"],
                         "attempts": row["attempts"], "start_ms": row["start_ms"],
                         "end_ms": row["end_ms"], "error": row["error"], "reasons": reasons}
            if replacement is None:
                reasons.append("replacement_unverified")
            if row["profile"] != engine_profile(config):
                reasons.append("incompatible_profile")
            start, end = row["start_ms"], row["end_ms"]
            if (type(start) is not int or type(end) is not int or not 0 <= start < end <= duration
                    or start % MAX_WINDOW_MS or end != min(start + MAX_WINDOW_MS, duration)):
                reasons.append("no_exact_prepared_window")
            if row["state"] not in ("ready", "failed"):
                reasons.append("active_or_pending")
            size = row["result_bytes"]
            if row["state"] == "ready":
                if type(size) is not int or not 0 < size <= MAX_RESULT_BYTES or size != row["actual_bytes"]:
                    reasons.append("candidate_integrity_failed")
                else:
                    budget.consume(size)
                    try:
                        job = JobStore._job(db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())
                        source = SourceWindow.from_job(job)
                        candidate["transcript_bytes"] = size
                        candidate["window_sha256"] = source.sha256
                        candidate["stored_sha256"] = hashlib.sha256(job.result.encode("utf-8")).hexdigest()
                    except (QueueError, ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
                        reasons.append("candidate_integrity_failed")
            elif size != 0 or row["actual_bytes"] is not None:
                reasons.append("candidate_integrity_failed")
            candidate["assessment"] = "blocked" if reasons else "review_only"
            result["candidates"].append(candidate)
    return result


def audit_caches(directory, budget):
    directory = Path(directory)
    stores = (
        ("summaries", "summaries/summaries.sqlite3", "summaries", "opaque_digest"),
        ("diagrams", "diagrams/diagrams.sqlite3", "summaries", "opaque_digest"),
        ("concepts", "concepts/concepts.sqlite3", "summaries", "opaque_digest"),
        ("local_notation", "local-notation/notation.sqlite3", "entries", "window_and_neighbor_binding"),
        ("stem_relevance", "stem-relevance/relevance.sqlite3", "observations", "scope_and_window_binding"),
    )
    result = {}
    for name, relative, table, binding in stores:
        item = {"binding": binding, "scope_attribution": "not_performed",
                "retention": "preserve", "entry_count": None}
        with existing_snapshot(directory / relative, budget) as db:
            if db is None:
                item["state"] = "not_present"
            else:
                item["entry_count"] = db.execute("SELECT count(*) FROM " + table).fetchone()[0]
                item["state"] = "inventoried"
        result[name] = item
    return result
