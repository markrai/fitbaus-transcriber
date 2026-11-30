from collections import OrderedDict
from dataclasses import dataclass
import sys
import threading
import time

from .background import PreparedSpec
from .jobs import JobSpec
from .notation_cache import NotationCache
from .notation_window import SourceWindow, WindowEvidence
from .notation_worker import prepare_supervised
from .runner import RunControl
from .stem_relevance_store import RelevanceStore

MAX_PENDING = 16
MAX_RECENT = 128
LEASE_SECONDS = 120
SUCCESS_COOLDOWN = 30
FAILURE_COOLDOWN = 60


def authorized(guard):
    try:
        return guard is None or bool(guard())
    except Exception:
        return False


class LeaseControl(RunControl):
    def __init__(self, deadline, clock):
        super().__init__()
        self.deadline = deadline
        self.clock = clock

    def cancelled(self):
        return super().cancelled() or self.clock() >= self.deadline


@dataclass(frozen=True)
class Demand:
    spec: JobSpec
    duration_ms: int
    deadline: float
    guard: object


class NotationScheduler:
    def __init__(self, runner, cache=None, *, clock=time.monotonic, prepare=prepare_supervised):
        self.runner = runner
        self.cache = cache if cache is not None else NotationCache(runner.directory / "local-notation")
        self.relevance_store = RelevanceStore(runner.directory / "stem-relevance")
        self.clock = clock
        self.prepare = prepare
        self.lock = threading.RLock()
        self.pending = OrderedDict()
        self.recent = OrderedDict()
        self.current = None
        self.control = None
        self.closed = False

    def expire(self):
        now = self.clock()
        for key, demand in list(self.pending.items()):
            if demand.deadline <= now:
                del self.pending[key]
        for key, deadline in list(self.recent.items()):
            if deadline <= now:
                del self.recent[key]

    def offer(self, job, duration_ms, guard=None):
        if job.state != "ready" or not authorized(guard):
            return False
        key = job.spec.id
        with self.lock:
            self.expire()
            if self.closed or key in self.recent or (self.current is not None and self.current.spec.id == key):
                return False
            self.pending[key] = Demand(job.spec, duration_ms, self.clock() + LEASE_SECONDS, guard)
            self.pending.move_to_end(key)
            while len(self.pending) > MAX_PENDING:
                self.pending.popitem(last=False)
            return True

    def take(self):
        with self.lock:
            self.expire()
            if self.closed or self.current is not None or not self.pending:
                return None
            _, demand = self.pending.popitem(last=False)
            control = LeaseControl(demand.deadline, self.clock)
            self.current, self.control = demand, control
            return demand, control

    def evidence(self, demand):
        spec = demand.spec
        if isinstance(spec, PreparedSpec):
            store = self.runner.prepared
            job = store.get_prepared(spec.id) if store is not None else None
        else:
            store = self.runner.store
            job = store.get(spec.id)
        if job is None or job.spec != spec or job.state != "ready":
            raise ValueError("Notation source no longer ready")
        before, after = store.notation_neighbors(spec)
        return WindowEvidence(SourceWindow.from_job(job), demand.duration_ms,
                              SourceWindow.from_job(before) if before is not None else None,
                              SourceWindow.from_job(after) if after is not None else None)

    def step(self, work):
        demand, control = work
        cooldown = FAILURE_COOLDOWN
        retry = False
        try:
            if control.cancelled():
                raise InterruptedError("Notation preparation cancelled")
            if not authorized(demand.guard):
                return
            with self.runner.store.worker() as fd:
                if control.cancelled():
                    raise InterruptedError("Notation preparation cancelled")
                if not authorized(demand.guard):
                    return
                evidence = self.evidence(demand)
                if control.cancelled():
                    raise InterruptedError("Notation preparation cancelled")
                value, _ = self.prepare(evidence, self.cache, control, fd,
                                        publish_allowed=lambda: authorized(demand.guard),
                                        relevance_store=self.relevance_store,
                                        current_evidence=lambda: self.evidence(demand))
                if not set(value["summary"]["withheld_reasons"]) - {"missing_neighbor"}:
                    cooldown = SUCCESS_COOLDOWN
        except InterruptedError:
            retry = True
        except Exception:
            print("notation_preparation deferred_or_failed", file=sys.stderr, flush=True)
        finally:
            with self.lock:
                key = demand.spec.id
                if not self.closed:
                    if retry and demand.deadline > self.clock() and authorized(demand.guard):
                        if key not in self.pending and len(self.pending) < MAX_PENDING:
                            self.pending[key] = demand
                    else:
                        self.recent[key] = self.clock() + cooldown
                        self.recent.move_to_end(key)
                        while len(self.recent) > MAX_RECENT:
                            self.recent.popitem(last=False)
                self.current = None
                self.control = None

    def preempt(self):
        with self.lock:
            if self.control is not None:
                self.control.cancel()

    def revoke_paired(self):
        with self.lock:
            for key, demand in list(self.pending.items()):
                if not authorized(demand.guard):
                    del self.pending[key]
            if self.current is not None and not authorized(self.current.guard):
                self.control.cancel()

    def close(self):
        with self.lock:
            self.closed = True
            self.pending.clear()
            self.recent.clear()
            if self.control is not None:
                self.control.cancel()
