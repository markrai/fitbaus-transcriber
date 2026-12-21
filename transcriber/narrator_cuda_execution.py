import argparse
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

from . import narrator_cuda_job as research
from . import narrator_cuda_generation as generation
from . import narrator_policy
from .gpu_ownership import GpuOwnershipError
from .narrator_qualification import MAX_JSON_BYTES, QualificationError, canonical, is_digest, read_json, sha
from .narrator_reference import NarratorError
from .narrator_synthesis import (
    MAX_AUDIO_BYTES, MAX_JOB_AUDIO_BYTES, MAX_REVIEW_BYTES, MAX_SEGMENTS, PLANNER_V2,
    SynthesisError, atomic_bytes, ensure_regular_destination, job_lock, read_object, verify_plan,
)

JOB_SCHEMA = "fitbaus.narrator-cuda-execution-job/v1"
RUN_SCHEMA = "fitbaus.narrator-cuda-execution-status/v1"
STORE = "cuda-narrator-execution"
MAX_BATCH = 512
DEFAULT_BATCH = 32
RESERVE_FREE = 64 * 1024 * 1024
STAGE_LIMIT = research.MAX_STAGE_JSON
GENERATION_BUDGET = MAX_AUDIO_BYTES + 65536 + STAGE_LIMIT
VERIFICATION_BUDGET = STAGE_LIMIT * 2
INPUTS = ("source", "review", "plan")
IMPLEMENTATION_MODULES = (
    "gpu_ownership", "narrator_breeze", "narrator_content", "narrator_cuda_baseline",
    "narrator_cuda_execution", "narrator_cuda_generation", "narrator_cuda_job",
    "narrator_cuda_verifier", "narrator_edges", "narrator_equivalence", "narrator_fidelity",
    "narrator_lab_text", "narrator_lexicon", "narrator_notes", "narrator_planner",
    "narrator_policy", "narrator_presentation", "narrator_qualification",
    "narrator_reference", "narrator_segmentation", "narrator_source", "narrator_synthesis",
    "narrator_verifier",
)


def implementation_identity():
    package = Path(__file__).resolve().parent
    files = [package / (name + ".py") for name in IMPLEMENTATION_MODULES]
    return sha(canonical({p.name: sha(p.read_bytes()) for p in files}))


def identity(source, review, plan, model, reference, verifier, runtimes, implementation):
    if (not isinstance(runtimes, dict) or set(runtimes) != {"generation", "verification"}
            or not all(is_digest(v) for v in (model, reference, verifier, implementation, *runtimes.values()))):
        raise SynthesisError("CUDA execution requires bound assets, implementation and worker environments")
    if (plan.get("policy") != PLANNER_V2 or type(plan.get("segment_count")) is not int
            or not 1 <= plan["segment_count"] <= MAX_SEGMENTS):
        raise SynthesisError("CUDA execution requires a bounded sentence-chunks-v2 plan")
    row = {
        "schema": JOB_SCHEMA, "backend": "cuda",
        "workbench_admitted": False, "synthesis_qualified": False,
        "waveform_authority": "retained-wav",
        "source_manifest_sha256": source["manifest_sha256"],
        "review_sha256": sha(canonical(review)), "plan_sha256": plan["plan_sha256"],
        "segment_count": plan["segment_count"],
        "model_sha256": model, "reference_profile_sha256": reference,
        "verifier_sha256": verifier, "worker_runtimes": dict(runtimes),
        "implementation_sha256": implementation,
        "target_policy_sha256": narrator_policy.policy_identity(research.target()),
        "codec": generation.CODEC, "verifier_engine": "faster-whisper-ctranslate2",
    }
    return {**row, "job_id": sha(canonical(row))}


def private_root(root):
    root = Path(root)
    if not root.is_absolute() or root.is_symlink():
        raise SynthesisError("Use an absolute private CUDA execution workspace")
    if root.resolve().is_relative_to(research.ROOT.resolve()):
        raise SynthesisError("CUDA execution workspace must be outside the checkout")
    if root.resolve() != root:
        raise SynthesisError("Use a canonical workspace path without symlink aliases")
    store = root / STORE
    if store.is_symlink() or (store.exists() and not store.is_dir()):
        raise SynthesisError("Invalid CUDA execution store")
    return store


def retained_bytes(directory):
    total = 0
    def fail(error):
        raise error

    for parent, dirs, files in os.walk(directory, followlinks=False, onerror=fail):
        for name in dirs + files:
            path = Path(parent) / name
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise SynthesisError("Invalid linked or special CUDA execution evidence")
            total += info.st_size
            if total > MAX_JOB_AUDIO_BYTES:
                raise SynthesisError("CUDA execution retained evidence exceeds job quota")
    return total


class Quota:
    def __init__(self, directory):
        self.directory = directory
        self.used = retained_bytes(directory)

    def reserve(self, size):
        if (self.used + size > MAX_JOB_AUDIO_BYTES
                or shutil.disk_usage(self.directory).free < RESERVE_FREE + size):
            raise SynthesisError("CUDA execution storage budget exhausted; retained evidence preserved")
        self.used += size


class BudgetWorkers:
    def __init__(self, workers, quota):
        self.workers = workers
        self.quota = quota

    def generate(self, output, spoken, route):
        self.quota.reserve(GENERATION_BUDGET)
        self.workers.generate(output, spoken, route)

    def verify(self, directory, spoken, context, context_audio):
        self.quota.reserve(VERIFICATION_BUDGET)
        return self.workers.verify(directory, spoken, context, context_audio)


def commit_inputs(directory, job, inputs, quota):
    marker = directory / "job.json"
    ensure_regular_destination(marker)
    if marker.exists():
        if read_object(marker, STAGE_LIMIT) != job:
            raise SynthesisError("Existing CUDA execution identity differs; restore original code and assets")
        for key, value in inputs.items():
            path = directory / (key + ".json")
            ensure_regular_destination(path)
            limit = MAX_REVIEW_BYTES if key == "review" else MAX_JSON_BYTES
            if canonical(read_object(path, limit)) != canonical(value):
                raise SynthesisError("Retained CUDA execution input differs from reviewed input")
        return
    allowed = {"job.lock", *(key + ".json" for key in INPUTS)}
    if any(path.name not in allowed for path in directory.iterdir()):
        raise SynthesisError("Unsealed CUDA execution directory contains unexpected evidence")
    for key, value in inputs.items():
        path = directory / (key + ".json")
        ensure_regular_destination(path)
        raw = canonical(value)
        limit = MAX_REVIEW_BYTES if key == "review" else MAX_JSON_BYTES
        if len(raw) > limit:
            raise SynthesisError("Canonical CUDA execution input exceeds retained limit")
        if path.exists():
            if canonical(read_object(path, limit)) != raw:
                raise SynthesisError("Interrupted input sealing found different reviewed input")
        else:
            quota.reserve(len(raw))
            atomic_bytes(path, raw)
    raw = canonical(job)
    quota.reserve(len(raw))
    atomic_bytes(marker, raw)


def marker_prefix(directory, plan):
    count = 0
    gap = False
    for segment in plan["segments"]:
        path = directory / f'{segment["index"]:06d}.json'
        ensure_regular_destination(path)
        if path.exists():
            if gap:
                raise SynthesisError("CUDA execution checkpoint prefix contains a gap")
            count += 1
        else:
            gap = True
    for path in directory.iterdir():
        if ".l" in path.name and ".p" in path.name and ".a" in path.name:
            stem = path.name.split(".", 1)[0]
            if not stem.isdecimal() or int(stem) > count or int(stem) >= plan["segment_count"]:
                raise SynthesisError("CUDA execution contains attempts beyond its checkpoint prefix")
    return count


def run(root, source, review, plan, job, workers, *, max_new=DEFAULT_BATCH, progress=None, stop=None):
    if type(max_new) is not int or not 1 <= max_new <= MAX_BATCH:
        raise SynthesisError("Invalid CUDA execution segment budget")
    plan = verify_plan(source, review, plan, (PLANNER_V2,))
    expected = identity(source, review, plan, job["model_sha256"], job["reference_profile_sha256"],
                        job["verifier_sha256"], job["worker_runtimes"], job["implementation_sha256"])
    if job != expected:
        raise SynthesisError("Invalid CUDA execution job identity")
    directory = private_root(root) / job["plan_sha256"]
    accepted = needs_review = new = 0
    previous = None
    with job_lock(directory):
        quota = Quota(directory)
        commit_inputs(directory, job, {"source": source, "review": review, "plan": plan}, quota)
        prefix = marker_prefix(directory, plan)
        bounded = BudgetWorkers(workers, quota)
        for segment in plan["segments"]:
            index = segment["index"]
            replay = index < prefix
            if not replay and (new >= max_new or (stop is not None and stop())):
                break
            marker = directory / f"{index:06d}.json"
            if not replay:
                quota.reserve(STAGE_LIMIT)
            evidence, previous = research.run_segment(directory, job, plan, segment, previous, bounded,
                                                      replay_only=replay)
            row = {"job_id": job["job_id"], "segment_index": index,
                   "text_sha256": segment["text_sha256"], **evidence}
            if row["outcome"] not in ("accepted", "needs_review"):
                raise SynthesisError("Unexpected CUDA segment outcome")
            if replay:
                if read_object(marker, STAGE_LIMIT) != row:
                    raise SynthesisError("Retained CUDA execution segment marker changed")
            else:
                atomic_bytes(marker, canonical(row))
                new += 1
            accepted += row["outcome"] == "accepted"
            needs_review += row["outcome"] == "needs_review"
            if progress is not None:
                progress(status(job, accepted, needs_review, new, replay))
    return status(job, accepted, needs_review, new, False)


def status(job, accepted, needs_review, new, replay):
    processed = accepted + needs_review
    state = ("needs_review" if needs_review else "all_accepted") if processed == job["segment_count"] else "paused"
    return {"schema": RUN_SCHEMA, "job_id": job["job_id"], "plan_sha256": job["plan_sha256"],
            "workbench_admitted": False, "synthesis_qualified": False, "state": state,
            "accepted": accepted, "needs_review": needs_review, "processed": processed,
            "remaining": job["segment_count"] - processed, "new_segments": new, "replaying": replay}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Private CUDA full-plan execution; not Workbench admission")
    for name in ("source", "review", "plan", "work-dir", "breeze-python", "verifier-python",
                 "breeze-checkout", "model", "profile", "reference-audio", "reference-text", "verifier-model"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("model-sha256", "reference-profile-sha256", "verifier-sha256"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--accept-research-license", action="store_true", required=True)
    parser.add_argument("--confirm-turbo-checkpoint", action="store_true", required=True)
    parser.add_argument("--expected-job")
    parser.add_argument("--max-new", type=int, default=DEFAULT_BATCH)
    parser.add_argument("--stop-file", type=Path)
    args = parser.parse_args(argv)
    try:
        if sys.platform != "linux" or os.environ.get("FITBAUS_GPU_OWNER_TOKEN") is not None:
            raise SynthesisError("Run the CUDA orchestrator in WSL2 outside any GPU reservation")
        if args.stop_file is not None and (not args.stop_file.is_absolute() or args.stop_file.is_symlink()):
            raise SynthesisError("Use an absolute, non-symlink stop request path")
        source = read_json(args.source, MAX_JSON_BYTES)
        review = read_json(args.review, MAX_REVIEW_BYTES)
        plan = verify_plan(source, review, read_json(args.plan, MAX_JSON_BYTES), (PLANNER_V2,))
        runtimes = {"generation": research.interpreter_identity(args.breeze_python),
                    "verification": research.interpreter_identity(args.verifier_python)}
        job = identity(source, review, plan, args.model_sha256, args.reference_profile_sha256,
                       args.verifier_sha256, runtimes, implementation_identity())
        if args.expected_job is not None and args.expected_job != job["job_id"]:
            raise SynthesisError("CUDA execution job identity changed; resume refused")
        print(canonical(job).decode("ascii"), flush=True)

        def progress(row):
            print("FITBAUS_CUDA_EXECUTION_PROGRESS " + canonical(row).decode("ascii"), flush=True)

        stop = (lambda: args.stop_file.exists()) if args.stop_file is not None else None
        result = run(args.work_dir, source, review, plan, job, research.Workers(args),
                     max_new=args.max_new, progress=progress, stop=stop)
        print(canonical(result).decode("ascii"), flush=True)
        return 0
    except KeyboardInterrupt:
        return 130
    except (SynthesisError, NarratorError, QualificationError, GpuOwnershipError, OSError,
            subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        print(str(error) if isinstance(error, (SynthesisError, GpuOwnershipError)) else
              "CUDA execution stopped; retained evidence was not deleted", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
