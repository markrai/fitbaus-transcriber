from dataclasses import dataclass

from .jobs import Job, JobSpec, QueueError


@dataclass(frozen=True)
class WindowSelection:
    requested: JobSpec
    prepared: Job | None

    @property
    def current(self):
        return self.prepared is None or self.prepared.spec == self.requested

    def require_current(self, error):
        if not self.current:
            raise QueueError(error)


class TranscriptSelection:
    def __init__(self, prepared, config):
        self.prepared = prepared
        self.config = config

    def resolve(self, spec, *, prepared_db=None):
        if self.prepared is None:
            if prepared_db is not None:
                raise ValueError("Unexpected prepared snapshot")
            return WindowSelection(spec, None)
        preferred = (self.prepared.find_prepared(spec, self.config) if prepared_db is None
                     else self.prepared._find_prepared(prepared_db, spec, self.config))
        if preferred is not None and (
                preferred.state != "ready" or preferred.spec.identity != spec.identity
                or preferred.spec.start_ms != spec.start_ms or preferred.spec.end_ms != spec.end_ms):
            raise QueueError("background_storage_error")
        return WindowSelection(spec, preferred)
