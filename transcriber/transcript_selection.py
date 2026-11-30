from dataclasses import dataclass
import sqlite3
import time

from .jobs import Job, JobSpec, QueueError
from .storage_snapshot import read_snapshot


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


class SupersessionProbe:
    def __init__(self, selection, spec, clock=time.monotonic, interval=1.0):
        self.selection = selection
        self.spec = spec
        self.clock = clock
        self.interval = interval
        self.next_check = None

    def require_current(self):
        now = self.clock()
        if self.next_check is not None and now < self.next_check:
            return
        self.next_check = now + self.interval
        decision = probe_selection(self.selection(), self.spec)
        if decision is not None:
            decision.require_current("superior_transcript_available")


def probe_selection(selection, spec):
    if selection.prepared is None:
        return None
    try:
        with read_snapshot(selection.prepared, time.monotonic() + 0.25) as db:
            return selection.resolve(spec, prepared_db=db)
    except (sqlite3.Error, QueueError, OSError, ValueError):
        return None
