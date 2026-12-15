from contextlib import nullcontext

from . import narrator_contract, narrator_jobs as jobs
from . import narrator_presentation, narrator_staging as staging
from .narrator_synthesis import SynthesisError, canonical


MAX_BATCH_SIZE = 7
REQUESTS_PER_ATTEMPT = 2


def check_mode(batch_size, contract):
    batched = contract is not None and contract.get("schema") == narrator_contract.BATCH_SCHEMA
    if batch_size is not None and (type(batch_size) is not int or not 1 <= batch_size <= MAX_BATCH_SIZE):
        raise SynthesisError("Invalid exclusive narration batch size")
    if batched != (batch_size is not None):
        raise SynthesisError("Exclusive batch execution requires its own runtime contract and explicit batch size")


class NeedsRender(Exception):
    def __init__(self, segment, layout, piece, route):
        self.segment, self.layout, self.piece, self.route = segment, layout, piece, route


class BatchScheduler:
    def __init__(self, run, directory, job, batch_size):
        self.run, self.directory, self.job = run, directory, job
        self.batch_size = batch_size
        self.store = staging.StagedAttempts(directory, job, run.plan, run.policy, run.context)
        self.staged = {}
        self.rendered = self.reused = self.reconciled = self.windows = self.relayouts = 0
        self.render_s = 0.0
        self.peak_staged = self.peak_bytes = 0

    def refresh(self):
        rows, size = self.store.inventory()
        self.staged = {row["segment_index"]: row for row in rows}
        self.peak_staged = max(self.peak_staged, len(rows))
        self.peak_bytes = max(self.peak_bytes, size)

    def recover(self):
        self.store.recover_temporary()
        self.refresh()
        for index, record in list(self.staged.items()):
            segment = self.store.segment(index)
            found = jobs.read_attempt(self.directory, self.job, segment, record["layout"],
                                      record["piece"], record["route"]["attempt"])
            if found is not None:
                self.store.retire_committed(record)
                self.reconciled += 1
            elif (jobs.verified_segment(self.directory, self.job, segment) is not None
                  or jobs.review_request(self.directory, self.job, segment) is not None):
                raise SynthesisError("Unverified staging conflicts with a terminal segment")
        self.refresh()
        self.reused = len(self.staged)

    @staticmethod
    def request_render(directory, job, segment, layout, piece, route, chosen):
        raise NeedsRender(segment, layout, piece, route)

    def discover(self, segment):
        try:
            self.run.segment(self.directory, self.job, segment, attempt=self.request_render, finalize=False)
        except NeedsRender as pending:
            return pending
        return None

    def matches(self, record, pending):
        return (record["segment_index"] == pending.segment["index"]
                and canonical(record["layout"]) == canonical(pending.layout)
                and record["piece"] == pending.piece
                and canonical(record["route"]) == canonical(pending.route)
                and record["rounds"] == jobs.regeneration_rounds(self.directory, pending.segment["index"]))

    def stage(self, pending):
        index = pending.segment["index"]
        record = self.staged.get(index)
        if record is not None:
            if not self.matches(record, pending):
                raise SynthesisError("Staged attempt no longer matches the next policy route")
            return
        raw, render = self.run.render_attempt(pending.segment, pending.layout, pending.piece, pending.route)
        self.store.put(index, pending.layout, pending.piece, pending.route, raw, render)
        self.rendered += 1
        self.render_s += render["render_s"]
        self.run.peak_mlx_bytes = max(self.run.peak_mlx_bytes, render["peak_mlx_bytes"])
        self.refresh()

    def verify(self, directory, job, segment, layout, piece, route, chosen):
        index = segment["index"]
        record = self.staged.get(index)
        pending = NeedsRender(segment, layout, piece, route)
        if record is None:
            raise pending
        if not self.matches(record, pending):
            raise SynthesisError("Staged attempt does not match the ordered verification route")
        saved, raw = self.store.read(self.store.path(record))
        if saved != record:
            raise SynthesisError("Staged attempt changed before verification")
        verified = self.run.verify_attempt(directory, job, segment, layout, piece, route,
                                           raw, record["render"], record["context"], chosen)
        self.relayouts += ("over-cap" in verified[0]["verification"]["reasons"]
                           and layout["level"] < narrator_presentation.MAX_LEVEL)
        self.store.retire_committed(record)
        del self.staged[index]
        return verified

    def verify_segment(self, segment):
        """A re-layout is derived again from saved attempts on every visit and resume, until the next level has
        an attempt of its own. Count it once: in the run that commits the over-cap attempt causing it."""
        try:
            return self.run.segment(self.directory, self.job, segment, attempt=self.verify)
        finally:
            self.run.relayouts = self.relayouts

    def execute(self, accepted, review, max_new, stop, completed):
        generated = 0
        segments = self.run.plan["segments"]
        def stopped():
            return stop is not None and stop.exists()
        while generated < max_new and not stopped():
            cohort = []
            for segment in segments:
                if segment["index"] not in accepted and segment["index"] not in review:
                    cohort.append(segment)
                    if len(cohort) >= min(self.batch_size, max_new - generated):
                        break
            if not cohort:
                break
            for segment in cohort:
                if stopped():
                    return
                pending = self.discover(segment)
                if pending is not None:
                    self.stage(pending)
                elif segment["index"] in self.staged:
                    raise SynthesisError("Staged attempt conflicts with completed policy history")
            if stopped():
                return
            requests = REQUESTS_PER_ATTEMPT * sum(segment["index"] in self.staged for segment in cohort)
            window = self.run.verifier.exclusive_batch(self.run.renderer, requests) if requests else nullcontext()
            with window:
                self.windows += int(bool(requests))
                for segment in cohort:
                    if stopped():
                        return
                    try:
                        outcome = self.verify_segment(segment)
                    except NeedsRender:
                        break
                    completed(segment, outcome)
                    generated += 1

    def metrics(self):
        return {"batch_size": self.batch_size, "rendered_attempts": self.rendered,
                "resumed_attempts": self.reused, "reconciled_attempts": self.reconciled,
                "verification_windows": self.windows, "new_render_s": self.render_s,
                "peak_staged_attempts": self.peak_staged, "peak_staged_bytes": self.peak_bytes,
                "remaining_staged_attempts": len(self.staged)}
