from contextlib import contextmanager
import ctypes
import json
import os
import resource
import signal
import subprocess
import sys
import time

from .background import PreparedSpec
from .contract import AudioIdentity
from .inference_process import terminate_group
from .jobs import Job, JobSpec, MAX_RESULT_BYTES
from .notation_window import (MAX_WINDOW_BYTES, SourceWindow, WindowEvidence, build_window,
                              digest, validate_payload)
from .resources import MIB, snapshot
from .stem_relevance import (MAX_OBSERVATION_BYTES, decode_observation, encode_observation,
                             matches_context, observation_context, observe_matches, observe_window)
from .stem.notation_render import renderer_identity
from .visual_delivery import canonical

MAX_REQUEST_BYTES = 3 * MAX_RESULT_BYTES + 16384
TIMEOUT_SECONDS = 90
POLL_SECONDS = 0.1
REQUIRED_AVAILABLE_BYTES = 896 * MIB


class NotationWorkerError(RuntimeError):
    pass


def encode_source(source):
    if source is None:
        return None
    return {"profile": source.spec.profile, "window": source.window.to_json(),
            "parent_id": source.spec.parent_id if isinstance(source.spec, PreparedSpec) else None}


def decode_source(value):
    if value is None:
        return None
    if set(value) != {"profile", "window", "parent_id"}:
        raise ValueError("Invalid notation worker source")
    w = value["window"]
    coverage = w["coverage"]
    args = (AudioIdentity(w["source_id"], w["item_id"], w["audio_revision"]),
            coverage["start_ms"], coverage["end_ms"], value["profile"])
    parent = value["parent_id"]
    if parent is not None and (not isinstance(parent, str) or len(parent) != 64
                               or any(c not in "0123456789abcdef" for c in parent)):
        raise ValueError("Invalid notation worker parent")
    spec = JobSpec(*args) if parent is None else PreparedSpec(*args, parent)
    return SourceWindow.from_job(Job(spec, "ready", 0, None, canonical(w).decode("ascii")))


def encode_request(evidence, binding):
    value = {"current": encode_source(evidence.current), "duration_ms": evidence.duration_ms,
             "preceding": encode_source(evidence.preceding), "following": encode_source(evidence.following),
             "binding": binding}
    raw = canonical(value)
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("Notation worker input exceeds budget")
    return raw


def decode_request(raw):
    if not 0 < len(raw) <= MAX_REQUEST_BYTES:
        raise ValueError("Notation worker input exceeds budget")
    value = json.loads(raw)
    if set(value) != {"current", "duration_ms", "preceding", "following", "binding"}:
        raise ValueError("Invalid notation worker input")
    evidence = WindowEvidence(decode_source(value["current"]), value["duration_ms"],
                              decode_source(value["preceding"]), decode_source(value["following"]))
    binding = value["binding"]
    if evidence.binding(binding["policy"]["renderer"]) != binding:
        raise ValueError("Invalid notation worker binding")
    return evidence, binding


@contextmanager
def memory_file(name):
    with os.fdopen(os.memfd_create(name, os.MFD_CLOEXEC), "w+b") as stream:
        yield stream


def worker_environment():
    return {"PATH": os.environ.get("PATH", os.defpath), "HOME": "/tmp",
            "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
            "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}


def supervise(evidence, binding, cancelled, lock_fd, *, timeout=TIMEOUT_SECONDS, command=None,
              on_observation=None, recognition_only=False):
    if cancelled():
        raise InterruptedError("Notation preparation cancelled")
    if not 0 < timeout <= TIMEOUT_SECONDS:
        raise ValueError("Invalid notation worker timeout")
    raw = encode_request(evidence, binding)
    if (recognition_only and on_observation is None) or (command is not None and on_observation is not None):
        raise ValueError("Invalid observation worker mode")
    command = command or [sys.executable, "-m", "transcriber.notation_worker", str(os.getpid())]
    process = None
    completed = False
    try:
        with (memory_file("fitbaus-notation-input") as input_file,
              memory_file("fitbaus-notation-output") as output,
              memory_file("fitbaus-relevance-output") as observation_file):
            fds = (lock_fd,)
            if on_observation is not None:
                observation_context(evidence)
                fds += (observation_file.fileno(),)
                command = [*command, str(observation_file.fileno()), "recognition" if recognition_only else "render"]
            input_file.write(raw)
            input_file.flush()
            input_file.seek(0)
            deadline = time.monotonic() + timeout
            process = subprocess.Popen(command, stdin=input_file, stdout=output, stderr=subprocess.DEVNULL,
                                       env=worker_environment(), start_new_session=True,
                                       pass_fds=fds)
            while True:
                if cancelled():
                    raise InterruptedError("Notation preparation cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise NotationWorkerError("notation_worker_timeout")
                try:
                    process.wait(timeout=min(POLL_SECONDS, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            if cancelled():
                raise InterruptedError("Notation preparation cancelled")
            if time.monotonic() >= deadline:
                raise NotationWorkerError("notation_worker_timeout")
            if on_observation is not None:
                size = os.fstat(observation_file.fileno()).st_size
                if 0 < size <= MAX_OBSERVATION_BYTES:
                    observation_file.seek(0)
                    try:
                        row = decode_observation(observation_file.read(MAX_OBSERVATION_BYTES + 1))
                        if not matches_context(row, evidence):
                            raise ValueError("Observation context mismatch")
                    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
                        row = None
                    if row is not None:
                        on_observation(row)
                else:
                    row = None
                if recognition_only:
                    if process.returncode != 0 or row is None:
                        raise NotationWorkerError("notation_observation_failed")
                    completed = True
                    return None
            if process.returncode != 0:
                raise NotationWorkerError("notation_worker_failed")
            if not 0 < os.fstat(output.fileno()).st_size <= MAX_WINDOW_BYTES:
                raise NotationWorkerError("notation_worker_output_limit")
            output.seek(0)
            raw = output.read(MAX_WINDOW_BYTES + 1)
            try:
                value = json.loads(raw)
                if validate_payload(value, evidence, binding) != raw:
                    raise ValueError("Noncanonical notation worker output")
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
                raise NotationWorkerError("notation_worker_invalid_output") from None
            completed = True
            return value
    except InterruptedError:
        raise
    except OSError:
        raise NotationWorkerError("notation_worker_unavailable") from None
    finally:
        if process is not None and not completed:
            terminate_group(process)


def prepare_supervised(evidence, cache, control, lock_fd, *, identity=renderer_identity,
                       sampler=snapshot, execute=supervise, publish_allowed=lambda: True,
                       relevance_store=None, current_evidence=None):
    if control.cancelled() or not publish_allowed():
        raise InterruptedError("Notation preparation cancelled")
    binding = evidence.binding(identity())
    key = digest(canonical(binding))
    observation_needed = False
    if relevance_store is not None:
        try:
            scope, start, *_ = observation_context(evidence)
            existing = relevance_store.get(scope, start)
            observation_needed = existing is None or not matches_context(existing, evidence)
        except Exception:
            observation_needed = False

    def capture(row):
        if not publish_allowed():
            raise InterruptedError("Notation preparation cancelled")
        with control.gate:
            if control.cancelled():
                raise InterruptedError("Notation preparation cancelled")
            try:
                latest = current_evidence() if current_evidence is not None else evidence
                if matches_context(row, latest):
                    relevance_store.put(row)
            except Exception:
                print("stem_relevance publication_deferred", file=sys.stderr, flush=True)

    cached = cache.get(key)
    if cached is not None:
        validate_payload(cached, evidence, binding)
        if control.cancelled() or not publish_allowed():
            raise InterruptedError("Notation preparation cancelled")
        if observation_needed:
            try:
                available = sampler().available
                if available is not None and available >= REQUIRED_AVAILABLE_BYTES:
                    execute(evidence, binding, control.cancelled, lock_fd,
                            on_observation=capture, recognition_only=True)
            except InterruptedError:
                raise
            except Exception:
                print("stem_relevance backfill_deferred", file=sys.stderr, flush=True)
        return cached, True
    available = sampler().available
    if available is None or available < REQUIRED_AVAILABLE_BYTES:
        raise NotationWorkerError("notation_resources_unavailable")
    options = {"on_observation": capture} if observation_needed else {}
    value = execute(evidence, binding, control.cancelled, lock_fd, **options)
    validate_payload(value, evidence, binding)
    if not publish_allowed():
        raise InterruptedError("Notation preparation cancelled")
    with control.gate:
        if control.cancelled():
            raise InterruptedError("Notation preparation cancelled")
        if evidence.binding(identity()) != binding:
            raise NotationWorkerError("notation_renderer_changed")
        if not set(value["summary"]["withheld_reasons"]) - {"missing_neighbor"}:
            cache.put(key, value)
    return value, False


def parent_guard(parent):
    if os.getpgrp() != os.getpid():
        raise RuntimeError("Notation worker requires a private process group")

    def parent_gone(signum, frame):
        os.killpg(os.getpgrp(), signal.SIGKILL)

    signal.signal(signal.SIGTERM, parent_gone)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "Cannot install notation parent guard")
    if os.getppid() != parent:
        parent_gone(None, None)


def worker(parent, observation_fd=None, recognition_only=False):
    parent_guard(parent)
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_WINDOW_BYTES, MAX_WINDOW_BYTES))
    evidence, binding = decode_request(sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1))

    def write_observation(row):
        with os.fdopen(observation_fd, "wb") as stream:
            stream.write(encode_observation(row))
            stream.flush()

    if recognition_only:
        write_observation(observe_window(evidence))
        return
    def capture(matches):
        try:
            write_observation(observe_matches(evidence, matches))
        except Exception:
            pass

    value = build_window(evidence, binding, on_recognized=capture if observation_fd is not None else None)
    sys.stdout.buffer.write(validate_payload(value, evidence, binding))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    worker(int(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) == 4 else None,
           len(sys.argv) == 4 and sys.argv[3] == "recognition")
