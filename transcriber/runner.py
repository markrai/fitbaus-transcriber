import json
import sqlite3
import threading
import time

from .audiobookshelf import SourceError
from .background import PreparedSpec, preferred_profiles
from .engine import ENGINE_ID, EngineError
from .diagnostics import ENGINE_FAILURES, log_failure
from .inference_process import supervised_window
from .jobs import JobSpec, QueueError
from .qualification import load_record
from .resources import admission, snapshot
from .transcript_selection import TranscriptSelection, SupersessionProbe, probe_selection


def engine_profile(config):
    return ENGINE_ID + "-segments-v1:" + (config.language or "auto")


class RunControl:
    def __init__(self):
        self.gate = threading.Lock()
        self.event = threading.Event()
        self.finished = False

    def cancel(self):
        with self.gate:
            if self.finished:
                return False
            self.event.set()
            return True

    def cancelled(self):
        return self.event.is_set()


class JobRunner:
    def __init__(self, store, source, engine, directory, transcribe=None, prepared=None):
        self.store = store
        self.source = source
        self.engine = engine
        self.directory = directory
        self.transcribe = transcribe
        self.prepared = prepared

    @property
    def selection(self):
        return TranscriptSelection(self.prepared, self.engine.config)

    def submit(self, item_id, token, start_ms, end_ms, expected_revision=None, expected_source=None):
        manifest = self.source.manifest(item_id, token)
        if expected_source is not None and manifest.identity.source_id != expected_source:
            raise SourceError("not_found")
        if expected_revision is not None and manifest.identity.audio_revision != expected_revision:
            raise SourceError("stale_revision")
        spec = JobSpec(manifest.identity, start_ms, end_ms, engine_profile(self.engine.config))
        if end_ms > manifest.duration_ms:
            raise ValueError("Transcript window exceeds audiobook")
        selected = self.selection.resolve(spec)
        if selected.prepared is not None:
            try:
                self.store.supersede_queued(spec.id, timeout=0.05)
            except QueueError:
                pass
            return selected.prepared
        return self.store.submit(spec, restore_superseded=True)

    def reconcile_queued(self, after="", limit=8):
        if self.prepared is None:
            return ""
        try:
            specs = self.store.queued_specs(engine_profile(self.engine.config), after, limit)
        except (sqlite3.Error, QueueError, OSError, ValueError):
            return after
        for spec in specs:
            decision = probe_selection(self.selection, spec)
            if decision is not None and not decision.current:
                try:
                    self.store.supersede_queued(spec.id, timeout=0.05)
                except QueueError:
                    continue
        return specs[-1].id if len(specs) == limit else ""

    def _authorize(self, job, token):
        manifest = self.source.manifest(job.spec.identity.item_id, token)
        if manifest.identity != job.spec.identity:
            raise SourceError("stale_revision")
        allowed = (preferred_profiles(self.engine.config)
                   if isinstance(job.spec, PreparedSpec) else (engine_profile(self.engine.config),))
        if job.spec.profile not in allowed:
            raise QueueError("profile_changed")
        return manifest

    def _require_current(self, job):
        self.selection.resolve(job.spec).require_current("superior_transcript_available")

    def run(self, job_id, token, control=None):
        control = control or RunControl()
        if self.prepared is not None:
            prepared = self.prepared.get_prepared(job_id)
            if prepared is not None:
                self._authorize(prepared, token)
                self._require_current(prepared)
                return prepared
        claimed = False
        started = time.monotonic()
        try:
            with self.store.worker() as lock_fd:
                try:
                    job = self.store.get(job_id)
                    self._authorize(job, token)
                    try:
                        self._require_current(job)
                    except QueueError as error:
                        if str(error) == "superior_transcript_available":
                            self.store.supersede_queued(job_id)
                        raise
                    with control.gate:
                        job = self.store.claim(job_id)
                        if job.state == "ready":
                            control.finished = True
                            return job
                        claimed = True
                        self._require_current(job)
                        if control.cancelled():
                            raise EngineError("cancelled")
                    args = (self.source, job.spec.identity, token, self.directory,
                            self.engine, job.spec.start_ms, job.spec.end_ms)
                    if self.transcribe is None:
                        resources = snapshot()
                        record = load_record(self.directory, "tiny", self.engine.config, resources)
                        gate = admission("tiny", resources, record.get("peak_rss_bytes"))
                        if not gate["allowed"] and gate["reason"] != "memory_unknown":
                            raise EngineError("resource_unavailable")
                        probe = SupersessionProbe(lambda: self.selection, job.spec)

                        def cancelled():
                            if control.cancelled():
                                return True
                            probe.require_current()
                            return False

                        window = supervised_window(*args, cancelled, lock_fd)
                    else:
                        window = self.transcribe(*args)
                    if control.cancelled():
                        raise EngineError("cancelled")
                    self._authorize(job, token)
                    with control.gate:
                        self._require_current(job)
                        if control.cancelled():
                            raise EngineError("cancelled")
                        completed = self.store.complete(job_id, window)
                        control.finished = True
                        return completed
                except Exception as error:
                    with control.gate:
                        if claimed:
                            if control.cancelled():
                                code = "cancelled"
                            elif isinstance(error, SourceError):
                                code = "source_failed"
                            elif isinstance(error, EngineError):
                                code = str(error) if str(error) in ENGINE_FAILURES else "engine_failed"
                            elif isinstance(error, QueueError) and str(error) in (
                                    "result_limit", "superior_transcript_available"):
                                code = str(error)
                            else:
                                code = "internal_error"
                            self.store.fail(job_id, code)
                            if code not in ("cancelled", "superior_transcript_available"):
                                log_failure("live", getattr(self.engine, "model_name", "tiny"),
                                            job.spec.start_ms, job.spec.end_ms, code, error, started)
                        elif control.cancelled():
                            try:
                                self.store.cancel(job_id)
                            except QueueError:
                                pass
                        control.finished = True
                    raise
        finally:
            with control.gate:
                control.finished = True

    def load_job(self, job_id):
        job = self.prepared.get_prepared(job_id) if self.prepared is not None else None
        return job if job is not None else self.store.get(job_id)

    def status(self, job_id, token):
        job = self.load_job(job_id)
        self._authorize(job, token)
        self._require_current(job)
        return job

    def cancellable(self, job_id, token):
        prepared = self.prepared.get_prepared(job_id) if self.prepared is not None else None
        if prepared is not None:
            self._authorize(prepared, token)
            raise QueueError("job_not_cancellable")
        job = self.store.get(job_id)
        manifest = self.source.manifest(job.spec.identity.item_id, token)
        if (manifest.identity.source_id, manifest.identity.item_id) != (
            job.spec.identity.source_id, job.spec.identity.item_id
        ):
            raise SourceError("not_found")
        return job

    def result(self, job_id, token, *, on_ready=None):
        job = self.load_job(job_id)
        manifest = self._authorize(job, token)
        self._require_current(job)
        if job.state != "ready":
            raise QueueError("job_not_ready")
        if not isinstance(job.spec, PreparedSpec):
            self.store.touch(job_id)
        result = json.loads(job.result)
        self._require_current(job)
        if on_ready is not None:
            on_ready(job, manifest.duration_ms)
        return result
