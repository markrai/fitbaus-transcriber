import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile

from . import narrator_jobs as jobs, narrator_policy as policies, narrator_presentation as presentation
from . import narrator_provenance as provenance
from .narrator_synthesis import MAX_AUDIO_BYTES, SynthesisError, audio_info, canonical, read_object, seal, sha


SCHEMA = "fitbaus.narrator-unverified-attempt/v1"
MAX_STAGED_ATTEMPTS = 16
MAX_STAGED_BYTES = 64 * 1024 * 1024
MAX_HEADER_BYTES = jobs.MAX_RECORD_BYTES
MAX_FILE_BYTES = MAX_HEADER_BYTES + 1 + MAX_AUDIO_BYTES
PREFIX = ".unverified-"
NAME = re.compile(r"\.unverified-([0-9]{6})\.l([0-9])\.p([0-9]{2})\.a([0-9]{2})\.stage")
TEMP = re.compile(r"\.unverified-tmp-[a-z0-9_]{8}")
RENDER_KEYS = {"render_s", "tokens", "token_limited", "audio_s", "peak_mlx_bytes",
               "active_mlx_bytes", "cache_mlx_bytes", "swapout_delta_bytes"}


def sync_directory(directory):
    if os.name != "nt":
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def regular_file(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            or not 0 < info.st_size <= MAX_FILE_BYTES):
        raise SynthesisError("Invalid unverified attempt storage")
    return info


def checked_render(render, raw):
    if not isinstance(render, dict) or set(render) != RENDER_KEYS:
        raise SynthesisError("Invalid staged render measurements")
    info = audio_info(raw)
    if (any(type(render[key]) not in (int, float) or not math.isfinite(render[key]) or render[key] < 0
            for key in ("render_s", "audio_s"))
            or render["audio_s"] != info["frames"] / info["sample_rate"]
            or any(type(render[key]) is not int or render[key] < 0 for key in
                   ("tokens", "peak_mlx_bytes", "active_mlx_bytes", "cache_mlx_bytes"))
            or type(render["token_limited"]) is not bool
            or (render["swapout_delta_bytes"] is not None
                and type(render["swapout_delta_bytes"]) is not int)):
        raise SynthesisError("Invalid staged render measurements")
    return info


class StagedAttempts:
    def __init__(self, directory, job, plan, policy, context):
        """All operations require the caller to hold the existing narration job lock."""
        self.directory = Path(directory)
        self.job = jobs.sealed_job(job, self.directory.name)
        if (self.directory.is_symlink() or not self.directory.is_dir()
                or job["schema"] not in jobs.VERSIONED_JOB_SCHEMAS
                or jobs.sealed_job(read_object(self.directory / "job.json", 16384), self.directory.name) != job
                or plan["plan_sha256"] != job["plan_sha256"]
                or seal({k: v for k, v in plan.items() if k != "plan_sha256"}, "plan_sha256") != plan
                or plan["segment_count"] != job["segment_count"]
                or len(plan["segments"]) != job["segment_count"]
                or jobs.read_policy(self.directory, job) != policy):
            raise SynthesisError("Unverified attempt store belongs to another job or plan")
        self.plan, self.policy = plan, policy
        self.context = self.checked_context(context)
        if job["schema"] == jobs.JOB_SCHEMA_V3:
            contract = jobs.read_contract(self.directory, job)
            if (contract["synthesis"]["model_sha256"] != context["model_sha256"]
                    or contract["verification"]["verifier"] != {key: context["verifier"].get(key)
                                                              for key in contract["verification"]["verifier"]}):
                raise SynthesisError("Unverified attempt context differs from sealed contract")

    def checked_context(self, context):
        if not isinstance(context, dict) or set(context) != {"implementation", "model_sha256", "verifier"}:
            raise SynthesisError("Invalid staged rendering provenance")
        value = provenance.worker_context(context["implementation"], context["model_sha256"], context["verifier"])
        if value["implementation"]["adapter_sha256"] != self.job["adapter_sha256"]:
            raise SynthesisError("Staged rendering provenance belongs to another runtime")
        return value

    def segment(self, index):
        if type(index) is not int or not 0 <= index < self.job["segment_count"]:
            raise SynthesisError("Invalid staged segment")
        segment = self.plan["segments"][index]
        if segment["index"] != index or segment["text_sha256"] != sha(segment["text"].encode("utf-8")):
            raise SynthesisError("Staged segment disagrees with its plan")
        return segment

    def record(self, index, layout, piece, route, rounds, raw, render, context):
        segment = self.segment(index)
        jobs.checked_layout(segment, layout)
        if (layout != presentation.layout_segment(segment, self.policy, layout["level"])
                or type(piece) is not int or not 0 <= piece < len(layout["pieces"])
                or not isinstance(route, dict) or type(route.get("attempt")) is not int
                or canonical(route) != canonical(policies.route(self.policy, layout["pieces"][piece]["content_class"],
                                                               route["attempt"], rounds))):
            raise SynthesisError("Staged layout or retry route disagrees with the policy")
        span = layout["pieces"][piece]
        spoken, _ = presentation.present_piece(segment, span, self.policy["presentation"]["name"])
        if sha(spoken.encode("utf-8")) != span["spoken_sha256"]:
            raise SynthesisError("Staged spoken text differs from the sealed layout")
        identity = self.checked_context(context)
        if (identity["model_sha256"] != self.context["model_sha256"]
                or identity["verifier"] != self.context["verifier"]):
            raise SynthesisError("Staged model or verifier identity changed")
        return seal({"schema": SCHEMA, "job_id": self.job["job_id"], "plan_sha256": self.job["plan_sha256"],
                     "policy_sha256": self.job["policy_sha256"], "segment_index": index,
                     "text_sha256": segment["text_sha256"], "layout": layout,
                     "layout_sha256": jobs.layout_identity(layout), "piece": piece, "route": route,
                     "rounds": rounds, "context": identity, "render": render,
                     "audio": checked_render(render, raw)}, "stage_id")

    def path(self, record):
        return self.directory / (PREFIX + jobs.stem(record["segment_index"], record["piece"],
                                                     record["route"]["attempt"], record["layout"]["level"]) + ".stage")

    def read(self, path):
        path = Path(path)
        if path.parent != self.directory or NAME.fullmatch(path.name) is None:
            raise SynthesisError("Invalid unverified attempt path")
        info = regular_file(path)
        with path.open("rb") as stream:
            header = stream.readline(MAX_HEADER_BYTES + 1)
            raw = stream.read(MAX_AUDIO_BYTES + 1)
        if (not header.endswith(b"\n") or len(header) > MAX_HEADER_BYTES + 1
                or len(raw) > MAX_AUDIO_BYTES or len(header) + len(raw) != info.st_size):
            raise SynthesisError("Truncated or oversized unverified attempt")
        try:
            record = json.loads(header)
            expected = self.record(record["segment_index"], record["layout"], record["piece"],
                                   record["route"], record["rounds"], raw, record["render"], record["context"])
            if canonical(record) != canonical(expected) or self.path(expected) != path:
                raise SynthesisError("Unverified attempt identity or audio changed")
        except (KeyError, TypeError, ValueError, RecursionError):
            raise SynthesisError("Invalid or changed unverified attempt") from None
        return expected, raw

    def recover_temporary(self):
        temporary = []
        for entry in os.scandir(self.directory):
            if not entry.name.startswith(PREFIX + "tmp-"):
                continue
            if TEMP.fullmatch(entry.name) is None or len(temporary) >= MAX_STAGED_ATTEMPTS:
                raise SynthesisError("Unexpected unverified temporary storage")
            path = self.directory / entry.name
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE_BYTES
                    or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
                raise SynthesisError("Invalid unverified temporary storage")
            temporary.append(path)
        for path in temporary:
            path.unlink()
        if temporary:
            sync_directory(self.directory)
        return len(temporary)

    def inventory(self):
        paths, size = [], 0
        for entry in os.scandir(self.directory):
            if not entry.name.startswith(PREFIX):
                continue
            if NAME.fullmatch(entry.name) is None:
                raise SynthesisError("Recover unverified temporary storage before scheduling")
            path = self.directory / entry.name
            size += regular_file(path).st_size
            paths.append(path)
            if len(paths) > MAX_STAGED_ATTEMPTS or size > MAX_STAGED_BYTES:
                raise SynthesisError("Unverified attempt storage exceeds its bounds")
        records, segments = [], set()
        for path in sorted(paths):
            record, _ = self.read(path)
            if record["segment_index"] in segments:
                raise SynthesisError("Multiple staged attempts for one segment")
            segments.add(record["segment_index"])
            records.append(record)
        return records, size

    def put(self, index, layout, piece, route, raw, render):
        segment = self.segment(index)
        rounds = jobs.regeneration_rounds(self.directory, index)
        record = self.record(index, layout, piece, route, rounds, raw, render, self.context)
        path = self.path(record)
        records, size = self.inventory()
        if path.exists() or path.is_symlink():
            previous, previous_raw = self.read(path)
            if previous != record or previous_raw != raw:
                raise SynthesisError("Unverified attempt already staged with different evidence")
            return previous
        if any(row["segment_index"] == index for row in records):
            raise SynthesisError("Resolve the existing staged attempt for this segment first")
        if (jobs.verified_segment(self.directory, self.job, segment) is not None
                or jobs.review_request(self.directory, self.job, segment) is not None):
            raise SynthesisError("Cannot stage a terminal segment")
        history = jobs.piece_attempts(self.directory, self.job, segment, layout, piece, jobs.MAX_ATTEMPT_FILES)
        if len(history) != route["attempt"] or any(row[0]["outcome"] == "passed" for row in history):
            raise SynthesisError("Staged attempt is not the next unverified retry")
        header = canonical(record)
        payload = header + b"\n" + raw
        if (len(header) > MAX_HEADER_BYTES or len(records) >= MAX_STAGED_ATTEMPTS
                or size + len(payload) > MAX_STAGED_BYTES):
            raise SynthesisError("Unverified attempt staging budget exhausted")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.directory, prefix=PREFIX + "tmp-", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            sync_directory(self.directory)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return record

    def retire_committed(self, record):
        """Remove a staging envelope only after matching committed verification evidence exists."""
        path = self.path(record)
        saved, raw = self.read(path)
        if saved != record:
            raise SynthesisError("Unverified attempt identity changed before retirement")
        segment = self.segment(saved["segment_index"])
        layout, piece, route = saved["layout"], saved["piece"], saved["route"]
        found = jobs.read_attempt(self.directory, self.job, segment, layout, piece, route["attempt"])
        if found is None:
            raise SynthesisError("Cannot retire audio without committed verification")
        verified, verified_raw = found
        evidence = provenance.attempt(saved["context"], self.job, self.plan, self.policy, segment, layout,
                                      piece, route, raw, verified["verification"])
        expected = jobs.attempt_record(self.job, segment, layout, piece, route, raw, saved["render"],
                                       verified["verification"], evidence)
        if verified != expected or verified_raw != raw:
            raise SynthesisError("Committed verification disagrees with staged rendering evidence")
        path.unlink()
        sync_directory(self.directory)
