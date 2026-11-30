from contextlib import ExitStack, contextmanager
import sqlite3
import time

from .audiobookshelf import SourceError
from .background import PreparedSpec
from .jobs import JobSpec, QueueError
from .notation_scheduler import Demand, authorized
from .notation_window import SourceWindow, WindowEvidence
from .stem_relevance import BookScope, POLICY, RECOGNITION_POLICY, classify, matches_context, observation_context

SCHEMA = "fitbaus.stem-relevance/v1"
MAX_VALIDATION_BYTES = 16 * 1024 * 1024
VALIDATION_SECONDS = 1.5


class RelevanceUnavailable(RuntimeError):
    pass


@contextmanager
def snapshot(store, deadline):
    db = sqlite3.connect(store.path.resolve().as_uri() + "?mode=ro", uri=True,
                         isolation_level=None, timeout=0.15)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA query_only=ON")
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        db.execute("BEGIN")
        yield db
    finally:
        db.close()


class RelevanceRetrieval:
    def anchor(self, runner, scheduler, job_id, token, window_sha256, guard):
        if not authorized(guard):
            raise SourceError("unauthorized")
        job = runner.load_job(job_id)
        manifest = runner._authorize(job, token)
        if job.state != "ready":
            raise QueueError("job_not_ready")
        if runner.prepared is not None:
            preferred = runner.prepared.find_prepared(job.spec, runner.engine.config)
            if preferred is not None and preferred.spec.id != job.spec.id:
                raise QueueError("notation_candidate_changed")
        evidence = scheduler.evidence(Demand(job.spec, manifest.duration_ms, 0, None))
        if evidence.current.sha256 != window_sha256:
            raise QueueError("notation_candidate_changed")
        context = observation_context(evidence)
        if not authorized(guard):
            raise SourceError("unauthorized")
        english = (getattr(manifest, "declared_english", False) is True
                   and job.spec.profile.rsplit(":", 1)[-1] in ("en", "auto"))
        return job, context, english

    def validate_rows(self, runner, scope, rows, guard):
        deadline = time.monotonic() + VALIDATION_SECONDS
        consumed = 0
        validated = []
        with ExitStack() as stack:
            live_db = stack.enter_context(snapshot(runner.store, deadline))
            prepared_db = (stack.enter_context(snapshot(runner.prepared, deadline))
                           if runner.prepared is not None else None)
            for row in rows:
                if not authorized(guard):
                    raise SourceError("unauthorized")
                if time.monotonic() >= deadline:
                    raise RelevanceUnavailable("relevance_validation_budget")
                spec = JobSpec(scope.identity, row.start_ms, row.end_ms, scope.profile)
                if scope.parent_id is not None:
                    spec = PreparedSpec(scope.identity, row.start_ms, row.end_ms, scope.profile, scope.parent_id)
                try:
                    preferred = (runner.prepared._find_prepared(prepared_db, spec, runner.engine.config)
                                 if prepared_db is not None else None)
                    if preferred is not None and preferred.spec != spec:
                        consumed += len(preferred.result)
                        if consumed > MAX_VALIDATION_BYTES:
                            raise RelevanceUnavailable("relevance_validation_budget")
                        continue
                    if isinstance(spec, PreparedSpec):
                        if preferred is None:
                            continue
                        job = preferred
                        neighbors = runner.prepared._notation_neighbors(prepared_db, spec)
                    else:
                        job = runner.store._get(live_db, spec.id)
                        neighbors = runner.store._notation_neighbors(live_db, spec)
                    if job.spec != spec or job.state != "ready":
                        continue
                    consumed += sum(len(j.result) for j in (job, *neighbors)
                                    if j is not None and isinstance(j.result, str))
                    if consumed > MAX_VALIDATION_BYTES:
                        raise RelevanceUnavailable("relevance_validation_budget")
                    before, after = neighbors
                    evidence = WindowEvidence(SourceWindow.from_job(job), scope.duration_ms,
                                              SourceWindow.from_job(before) if before is not None else None,
                                              SourceWindow.from_job(after) if after is not None else None)
                    if matches_context(row, evidence):
                        validated.append(row)
                except QueueError as error:
                    if str(error) != "job_not_found":
                        raise
        if time.monotonic() >= deadline:
            raise RelevanceUnavailable("relevance_validation_budget")
        return tuple(validated)

    def retrieve(self, runner, scheduler, token, job_id, window_sha256, *, guard=None):
        job, context, english = self.anchor(runner, scheduler, job_id, token, window_sha256, guard)
        scope = context[0]
        rows = scheduler.relevance_store.observations(scope)
        valid = self.validate_rows(runner, scope, rows, guard) if rows else ()
        current, latest, latest_english = self.anchor(runner, scheduler, job_id, token, window_sha256, guard)
        if current.spec != job.spec or latest != context or latest_english != english:
            raise QueueError("notation_candidate_changed")
        result = classify(scope, valid, english_confirmed=english and len(valid) == len(rows))
        return {"schema": SCHEMA, "policy": POLICY, "recognition_policy": list(RECOGNITION_POLICY),
                "job_id": job_id, "source_id": scope.identity.source_id, "item_id": scope.identity.item_id,
                "audio_revision": scope.identity.audio_revision, "profile": scope.profile,
                "window_sha256": window_sha256, "duration_ms": scope.duration_ms,
                "classification": result.classification.value,
                "observed_windows": result.observed_windows, "observed_ms": result.observed_ms,
                "negative_eligible_ms": result.negative_eligible_ms,
                "strong_count": result.strong_count, "weak_count": result.weak_count,
                "math_windows": result.math_windows, "strong_windows": result.strong_windows,
                "english_declared": english}
