from collections import OrderedDict
import threading
import time

from .audiobookshelf import SourceError
from .jobs import MAX_ATTEMPTS, QueueError
from .runner import RunControl

CREDENTIAL_TTL_SECONDS = 600
RECONCILE_INTERVAL_SECONDS = 5


class Dispatcher:
    def __init__(self, runner, capacity, credential_ttl=CREDENTIAL_TTL_SECONDS, clock=time.monotonic, background=None, qualification=None, notation=None):
        self.runner = runner
        self.background = background
        self.qualification = qualification
        self.notation = notation
        self.capacity = capacity
        self.credential_ttl = credential_ttl
        self.clock = clock
        self.pending = OrderedDict()
        self.current = None
        self.current_guard = None
        self.control = None
        self.closed = False
        self.condition = threading.Condition()
        self.thread = threading.Thread(target=self._work, name="transcriber-worker", daemon=True)
        self.thread.start()

    def _expire(self):
        if self.background is not None:
            self.background.expire()
        now = self.clock()
        for job_id, (_, deadline, guard) in list(self.pending.items()):
            if deadline <= now or (guard is not None and not guard()):
                del self.pending[job_id]

    def schedule(self, job, token, retry=False, *, guard=None):
        job_id = job.spec.id
        with self.condition:
            self._expire()
            if self.closed:
                raise QueueError("worker_unavailable")
            if guard is not None and not guard():
                raise SourceError("unauthorized")
            if job.state == "ready":
                return job, False
            job = self.runner.store.get(job_id)
            if job.state == "ready":
                return job, False
            if job_id == self.current:
                return job, True
            if job.state == "failed" and not retry:
                return job, False
            if job.state != "failed" and job.attempts >= MAX_ATTEMPTS:
                return job, False
            if job_id not in self.pending and len(self.pending) + int(self.current is not None) >= self.capacity:
                raise QueueError("queue_full")
            if job.state == "failed":
                job = self.runner.store.requeue_failed(job_id)
                if job.state == "ready":
                    return job, False
                if job.state != "queued" or job.attempts >= MAX_ATTEMPTS:
                    return job, False
            self.pending[job_id] = (token, self.clock() + self.credential_ttl, guard)
            if self.background is not None:
                self.background.preempt()
            if self.qualification is not None:
                self.qualification.preempt()
            if self.notation is not None:
                self.notation.preempt()
            self.condition.notify()
            return job, True

    def offer_notation(self, job, duration_ms, guard=None):
        if self.notation is None:
            return
        try:
            with self.condition:
                if not self.closed and self.notation.offer(job, duration_ms, guard):
                    if self.background is not None:
                        self.background.preempt()
                    if self.qualification is not None:
                        self.qualification.preempt()
                    self.condition.notify()
        except Exception:
            pass

    def dispatch_state(self, job):
        with self.condition:
            self._expire()
            if job.state == "ready":
                return "idle"
            if job.spec.id == self.current:
                return "processing"
            if job.spec.id in self.pending:
                return "scheduled"
            if job.state in ("queued", "running"):
                return "awaiting_credentials" if job.state == "queued" else "external_or_interrupted"
            return "idle"

    def cancel(self, job_id, token):
        job = self.runner.cancellable(job_id, token)
        with self.condition:
            if job_id == self.current:
                if self.control is None or not self.control.cancel():
                    raise QueueError("job_not_cancellable")
                return True
            self.runner.store.cancel(job.spec.id)
            self.pending.pop(job_id, None)
            return False

    def revoke_paired(self):
        with self.condition:
            for job_id, (_, _, guard) in list(self.pending.items()):
                if guard is not None and not guard():
                    self.pending.pop(job_id, None)
            if self.current_guard is not None and not self.current_guard():
                if self.control is not None:
                    self.control.cancel()
            if self.notation is not None:
                self.notation.revoke_paired()
            self.condition.notify_all()

    def wake(self):
        with self.condition:
            self.condition.notify()

    def _work(self):
        next_reconcile = 0
        reconcile_after = ""
        while True:
            with self.condition:
                if self.closed:
                    return
            now = time.monotonic()
            if now >= next_reconcile:
                next_reconcile = now + RECONCILE_INTERVAL_SECONDS
                reconcile_after = self.runner.reconcile_queued(reconcile_after)
            job_id = None
            background_work = None
            qualification_work = None
            notation_work = None
            with self.condition:
                while not self.closed:
                    self._expire()
                    if self.pending:
                        job_id, (token, deadline, guard) = self.pending.popitem(last=False)
                        if deadline <= self.clock() or (guard is not None and not guard()):
                            continue
                        self.current = job_id
                        self.current_guard = guard
                        self.control = RunControl()
                        control = self.control
                        break
                    if self.notation is not None:
                        notation_work = self.notation.take()
                        if notation_work is not None:
                            break
                    if self.qualification is not None:
                        control = RunControl()
                        try:
                            qualification_work = self.qualification.take(control)
                        except Exception:
                            qualification_work = None
                        if qualification_work is not None:
                            break
                    if self.background is not None:
                        control = RunControl()
                        try:
                            background_work = self.background.take(control)
                        except Exception:
                            background_work = None
                        if background_work is not None:
                            break
                    self.condition.wait(timeout=1)
                    break
                if self.closed:
                    return
            if notation_work is not None:
                self.notation.step(notation_work)
                continue
            if qualification_work is not None:
                self.qualification.step(qualification_work, control)
                continue
            if background_work is not None:
                job, token = background_work
                try:
                    self.background.step(job, token, control)
                except Exception:
                    pass
                finally:
                    token = None
                    background_work = None
                continue
            if job_id is None:
                continue
            try:
                self.runner.run(job_id, token, control)
            except Exception:
                pass
            finally:
                token = None
                with self.condition:
                    self.current = None
                    self.current_guard = None
                    guard = None
                    self.control = None

    def close(self):
        with self.condition:
            self.closed = True
            self.pending.clear()
            if self.background is not None:
                self.background.close()
            if self.qualification is not None:
                self.qualification.close()
            if self.notation is not None:
                self.notation.close()
            if self.control is not None:
                self.control.cancel()
            self.condition.notify_all()
        self.thread.join(timeout=5)
