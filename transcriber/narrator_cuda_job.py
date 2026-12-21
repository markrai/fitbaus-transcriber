import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from . import narrator_cuda_generation as generation
from . import narrator_cuda_verifier as verification
from . import narrator_edges, narrator_policy, narrator_presentation, narrator_verifier
from .gpu_ownership import GpuOwnershipError, supervise, verify_worker
from .narrator_qualification import MAX_JSON_BYTES, QualificationError, canonical, is_digest, read_json, sha
from .narrator_reference import NarratorError, bounded_read
from .narrator_segmentation import join_wavs
from .narrator_synthesis import (
    MAX_REVIEW_BYTES, MAX_SEGMENT_CHARS, PLANNER_V2, SynthesisError, atomic_bytes,
    audio_info, bounded_audio, ensure_regular_destination, job_lock, read_object, verify_plan,
)


JOB_SCHEMA = "fitbaus.narrator-cuda-policy-job/v1"
ATTEMPT_SCHEMA = "fitbaus.narrator-cuda-context-verification/v1"
RUN_SCHEMA = "fitbaus.narrator-cuda-policy-run/v1"
STORE = "cuda-parity-research"
MAX_SEGMENTS = 8
MAX_STAGE_JSON = 262144
ROOT = Path(__file__).resolve().parents[1]


def target():
    return narrator_policy.registered(generation.TARGET)


def digest_code():
    package = Path(__file__).resolve().parent
    files = [*package.glob("narrator*.py"), package / "gpu_ownership.py"]
    resources = package / "narrator_resources"
    if resources.is_dir():
        files.extend(path for path in resources.rglob("*") if path.is_file())
    return sha(canonical({p.relative_to(package).as_posix(): sha(p.read_bytes()) for p in sorted(files)}))


def interpreter_identity(python):
    python = Path(python)
    if not python.is_absolute() or not python.is_file():
        raise SynthesisError("Configure an absolute existing worker Python")
    script = ("import importlib.metadata as m,json,platform,sys;"
              "print(json.dumps({'python':sys.version,'platform':platform.platform(),"
              "'packages':sorted((d.metadata.get('Name',''),d.version) for d in m.distributions())}))")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    env.pop("FITBAUS_GPU_OWNER_TOKEN", None)
    result = subprocess.run([str(python), "-B", "-c", script], check=True, cwd=ROOT, env=env,
                            capture_output=True, timeout=30)
    return sha(canonical(json.loads(result.stdout)))


def job_identity(plan, model, reference, verifier, runtimes, implementation):
    if not isinstance(runtimes, dict) or set(runtimes) != {"generation", "verification"}:
        raise SynthesisError("CUDA job requires both worker identities")
    if not all(is_digest(value) for value in (plan.get("plan_sha256"), model, reference,
                                             verifier, implementation, *runtimes.values())):
        raise SynthesisError("CUDA job requires bound plan, assets, implementation and runtimes")
    if plan.get("policy") != PLANNER_V2 or not 1 <= plan.get("segment_count", 0) <= MAX_SEGMENTS:
        raise SynthesisError("CUDA parity requires a reviewed sentence-chunks-v2 fixture of at most eight segments")
    row = {
        "schema": JOB_SCHEMA, "backend": "cuda", "research_only": True, "synthesis_qualified": False,
        "plan_sha256": plan["plan_sha256"], "model_sha256": model,
        "reference_profile_sha256": reference, "verifier_sha256": verifier,
        "target_policy_sha256": narrator_policy.policy_identity(target()),
        "codec": generation.CODEC, "verifier_engine": "faster-whisper-ctranslate2",
        "worker_runtimes": runtimes, "implementation_sha256": implementation,
        "segment_count": plan["segment_count"],
    }
    return {**row, "job_id": sha(canonical(row))}


def piece_text(segment, span, policy):
    spoken, edits = narrator_presentation.present_piece(segment, span, policy["presentation"]["name"])
    if sha(spoken.encode("utf-8")) != span["spoken_sha256"]:
        raise SynthesisError("Prepared text differs from shared layout")
    evidence = narrator_presentation.presentation_evidence(
        segment["text"][span["start"]:span["end"]], spoken, edits, policy["presentation"]["name"])
    return spoken, evidence


def context_for(plan, segment, layout, piece, chosen, previous, policy):
    span = layout["pieces"][piece]
    before = None
    context_text = ""
    raw = None
    kind = "silence"
    boundary = segment.get("start_boundary") if piece == 0 else None
    if piece:
        before = segment["text"][:span["start"]]
        if len(chosen) == piece:
            previous_span = layout["pieces"][piece - 1]
            context_text = piece_text(segment, previous_span, policy)[0]
            raw, kind = chosen[-1][0], "previous-piece"
    elif segment["index"] and plan["segments"][segment["index"] - 1]["section_index"] == segment["section_index"]:
        before = plan["segments"][segment["index"] - 1]["text"]
        if previous is not None:
            raw, context_text, kind = previous[0], previous[1], "previous-segment"
    elif boundary is None:
        boundary = "section"
    return {
        "inside": narrator_edges.opens_inside_sentence(before, boundary, segment["text"][span["start"]:span["end"]]),
        "context_text": context_text if raw is not None else "",
        "context": kind,
        "context_audio_sha256": sha(raw) if raw is not None else None,
    }, raw


def contextual_verdict(receipt, raw, spoken, context, context_audio, verifier, scratch):
    settings, info = verification.checked_input(receipt, raw, spoken)
    if (not isinstance(context, dict) or set(context) !=
            {"inside", "context_text", "context", "context_audio_sha256"}
            or type(context["inside"]) is not bool or not isinstance(context["context_text"], str)
            or context["context"] not in ("silence", "previous-piece", "previous-segment")
            or (context["context"] == "silence") != (context_audio is None)
            or context["context_audio_sha256"] != (sha(context_audio) if context_audio is not None else None)
            or (context_audio is None and context["context_text"])):
        raise SynthesisError("Invalid CUDA corroboration context")
    policy = target()
    limits = policy["verification"]["content"]
    primary = Path(scratch) / "primary.wav"
    atomic_bytes(primary, raw)
    transcript = verifier.transcribe(primary)

    def corroborate():
        path = Path(scratch) / "corroborate.wav"
        atomic_bytes(path, narrator_edges.corroboration_probe(raw, context_audio, limits["context_s"], limits["pad_s"]))
        return {"transcript": verifier.transcribe(path), "context": context["context"]}

    verdict = narrator_verifier.verdict(
        policy, settings["content_class"], spoken, transcript, raw,
        {"audio_s": info["frames"] / info["sample_rate"], "token_limited": False},
        {"inside": context["inside"], "context_text": context["context_text"], "corroborate": corroborate})
    row = {"schema": ATTEMPT_SCHEMA, "generation_sha256": sha(canonical(receipt)),
           "audio_sha256": info["audio_sha256"], "context_sha256": sha(canonical(context)),
           "verifier": verifier.identity, "verdict": verdict}
    return {**row, "record_sha256": sha(canonical(row))}


def checked_verdict(record, receipt, context, job):
    if not isinstance(record, dict):
        raise SynthesisError("Invalid retained CUDA verification")
    body = {k: v for k, v in record.items() if k != "record_sha256"}
    identity = record.get("verifier")
    verdict = record.get("verdict")
    if (set(body) != {"schema", "generation_sha256", "audio_sha256", "context_sha256", "verifier", "verdict"}
            or record.get("schema") != ATTEMPT_SCHEMA or record.get("record_sha256") != sha(canonical(body))
            or record.get("generation_sha256") != sha(canonical(receipt))
            or record.get("audio_sha256") != receipt["audio_sha256"]
            or record.get("context_sha256") != sha(canonical(context))
            or not isinstance(identity, dict) or identity.get("model_sha256") != job["verifier_sha256"]
            or identity.get("engine") != job["verifier_engine"] or identity.get("model") != verification.MODEL
            or identity.get("options") != verification.OPTIONS or identity.get("compute_type") != "float16"
            or not isinstance(verdict, dict) or verdict.get("policy") != "risk-v3"
            or verdict.get("content_class") != receipt["settings"]["content_class"]
            or verdict.get("disposition") not in ("accept", "reject", "review")
            or type(verdict.get("passed")) is not bool or not isinstance(verdict.get("reasons"), list)
            or verdict["passed"] != (verdict["disposition"] == "accept")
            or verdict["passed"] == bool(verdict["reasons"])):
        raise SynthesisError("Retained CUDA verification identity or verdict changed")
    return verdict


def checked_generation(directory, job, spoken, route):
    if directory.is_symlink() or not directory.is_dir():
        raise SynthesisError("Invalid CUDA generation directory")
    receipt = read_object(directory / "receipt.json", 65536)
    raw = bounded_audio(directory / "passage.wav")
    settings, _ = verification.checked_input(receipt, raw, spoken)
    if (settings != route or receipt["model_sha256"] != job["model_sha256"]
            or receipt["reference_profile_sha256"] != job["reference_profile_sha256"]
            or not isinstance(receipt.get("runtime"), dict)
            or receipt["adapter_sha256"] != generation.adapter_identity(
                job["model_sha256"], job["reference_profile_sha256"], receipt["runtime"], settings)):
        raise SynthesisError("Retained CUDA generation identity changed")
    return receipt, raw


def bind_observed(directory, name, identity):
    path = directory / (name + ".json")
    ensure_regular_destination(path)
    if path.exists():
        if canonical(read_object(path, MAX_STAGE_JSON)) != canonical(identity):
            raise SynthesisError("CUDA worker runtime changed; use the original environment")
    else:
        atomic_bytes(path, canonical(identity))


def stage_command(python, module, arguments):
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
           "PYTHONPATH": str(ROOT)}
    env.pop("FITBAUS_GPU_OWNER_TOKEN", None)
    # Not subprocess.run: on Ctrl-C it kills the stage after 0.25 s, and the stage is the GPU supervisor,
    # which must outlive its worker to release the reservation. The worker shares the process group and
    # receives the same interrupt, so waiting for the stage to exit is bounded by the worker's own exit.
    process = subprocess.Popen([str(python), "-B", "-m", module, *map(str, arguments)], cwd=ROOT, env=env)
    try:
        returncode = process.wait()
    except KeyboardInterrupt:
        print("Waiting for the CUDA stage to exit and release its GPU reservation.", file=sys.stderr)
        process.wait()
        raise
    if returncode:
        raise SynthesisError("CUDA worker did not complete; retained evidence can be resumed")


class Workers:
    def __init__(self, args):
        self.args = args

    def generate(self, output, spoken, route):
        a = self.args
        with tempfile.TemporaryDirectory(prefix="cuda-spoken-") as temp:
            path = Path(temp) / "spoken.txt"
            atomic_bytes(path, spoken.encode("utf-8"))
            stage_command(a.breeze_python, "transcriber.narrator_cuda_generation", [
                "--breeze-checkout", a.breeze_checkout, "--model", a.model, "--model-sha256", a.model_sha256,
                "--profile", a.profile, "--reference-audio", a.reference_audio, "--reference-text", a.reference_text,
                "--reference-profile-sha256", a.reference_profile_sha256, "--spoken-text", path,
                "--content-class", route["content_class"], "--attempt", route["attempt"], "--rounds", route["rounds"],
                "--accept-research-license", "--output", output])

    def verify(self, directory, spoken, context, context_audio):
        a = self.args
        with tempfile.TemporaryDirectory(prefix="cuda-context-") as temp:
            root = Path(temp)
            text, details, result = root / "spoken.txt", root / "context.json", root / "verification.json"
            atomic_bytes(text, spoken.encode("utf-8"))
            atomic_bytes(details, canonical(context))
            args = ["verify-piece", "--generation", directory, "--spoken-text", text, "--context", details,
                    "--verifier-model", a.verifier_model, "--verifier-sha256", a.verifier_sha256,
                    "--confirm-turbo-checkpoint", "--output", result]
            if context_audio is not None:
                audio = root / "context.wav"
                atomic_bytes(audio, context_audio)
                args.extend(["--context-audio", audio])
            stage_command(a.verifier_python, "transcriber.narrator_cuda_job", args)
            return read_object(result, MAX_STAGE_JSON)


def attempt(directory, job, segment, layout, piece, route, spoken, context, context_audio, workers, replay_only=False):
    name = f'{segment["index"]:06d}.l{layout["level"]}.p{piece:02d}.a{route["attempt"]:02d}'
    path = directory / name
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise SynthesisError("Invalid CUDA attempt destination")
    if not path.exists():
        if replay_only:
            raise SynthesisError("Completed CUDA segment is missing generation evidence")
        with tempfile.TemporaryDirectory(prefix=".stage-", dir=directory) as temp:
            output = Path(temp) / "generation"
            workers.generate(output, spoken, route)
            receipt, _ = checked_generation(output, job, spoken, route)
            bind_observed(directory, "generation-runtime", receipt["runtime"])
            os.replace(output, path)
            fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    receipt, raw = checked_generation(path, job, spoken, route)
    bind_observed(directory, "generation-runtime", receipt["runtime"])
    marker = path / "verification.json"
    ensure_regular_destination(marker)
    if marker.exists():
        record = read_object(marker, MAX_STAGE_JSON)
    else:
        if replay_only:
            raise SynthesisError("Completed CUDA segment is missing verification evidence")
        record = workers.verify(path, spoken, context, context_audio)
        checked_verdict(record, receipt, context, job)
        bind_observed(directory, "verifier-runtime", record["verifier"])
        atomic_bytes(marker, canonical(record))
    verdict = checked_verdict(record, receipt, context, job)
    bind_observed(directory, "verifier-runtime", record["verifier"])
    return raw, record["record_sha256"], verdict


def run_segment(directory, job, plan, segment, previous, workers, replay_only=False):
    policy = target()
    for level in range(narrator_presentation.MAX_LEVEL + 1):
        layout = narrator_presentation.layout_segment(segment, policy, level)
        chosen, exhausted = [], []
        relayout = False
        for piece, span in enumerate(layout["pieces"]):
            spoken, _ = piece_text(segment, span, policy)
            context, context_audio = context_for(plan, segment, layout, piece, chosen, previous, policy)
            accepted = None
            for index in range(narrator_policy.round_size(policy, span["content_class"])):
                route = generation.attempt_settings(span["content_class"], index)
                raw, digest, verdict = attempt(directory, job, segment, layout, piece, route,
                                               spoken, context, context_audio, workers, replay_only)
                if verdict["passed"]:
                    accepted = (raw, spoken, digest)
                    break
                if verdict["disposition"] == "review":
                    break
                if "over-cap" in verdict["reasons"] and level < narrator_presentation.MAX_LEVEL:
                    relayout = True
                    break
            if relayout:
                break
            if accepted is None:
                exhausted.append(piece)
            else:
                chosen.append(accepted)
        if relayout:
            continue
        outcome = "needs_review" if exhausted else "accepted"
        evidence = {"layout": layout, "outcome": outcome, "review_pieces": exhausted,
                    "accepted_attempts": [row[2] for row in chosen]}
        if exhausted:
            return evidence, None
        raw, frames = join_wavs([row[0] for row in chosen])
        evidence.update(audio_sha256=sha(raw), frames=frames)
        return evidence, (raw, " ".join(row[1] for row in chosen))
    raise SynthesisError("CUDA layout exhausted")


def run(root, job, plan, workers):
    root = Path(root)
    store = root / STORE
    if root.is_symlink() or store.is_symlink():
        raise SynthesisError("CUDA research store cannot be a symlink")
    directory = store / job["job_id"]
    outcomes, previous = [], None
    with job_lock(directory):
        marker = directory / "job.json"
        ensure_regular_destination(marker)
        if marker.exists():
            if read_object(marker, MAX_STAGE_JSON) != job:
                raise SynthesisError("CUDA job identity changed")
        else:
            if any(path.name != "job.lock" for path in directory.iterdir()):
                raise SynthesisError("Unexpected uninitialized CUDA job files")
            atomic_bytes(marker, canonical(job))
        for segment in plan["segments"]:
            path = directory / f'{segment["index"]:06d}.json'
            ensure_regular_destination(path)
            evidence, previous = run_segment(directory, job, plan, segment, previous, workers, replay_only=path.exists())
            row = {"job_id": job["job_id"], "segment_index": segment["index"],
                   "text_sha256": segment["text_sha256"], **evidence}
            if path.exists():
                if read_object(path, MAX_STAGE_JSON) != row:
                    raise SynthesisError("Retained CUDA segment marker changed")
            else:
                atomic_bytes(path, canonical(row))
            outcomes.append(row["outcome"])
    return {"schema": RUN_SCHEMA, "job_id": job["job_id"], "research_only": True,
            "synthesis_qualified": False, "accepted": outcomes.count("accepted"),
            "needs_review": outcomes.count("needs_review"), "segment_count": len(outcomes)}


def verify_piece(args):
    if args.output.exists() or args.output.is_symlink():
        raise SynthesisError("Verification output must be new")
    receipt = read_object(args.generation / "receipt.json", 65536)
    raw = bounded_audio(args.generation / "passage.wav")
    spoken = bounded_read(args.spoken_text, MAX_SEGMENT_CHARS * 4).decode("utf-8")
    context = read_object(args.context, MAX_STAGE_JSON)
    context_audio = bounded_read(args.context_audio, 16 * 1024 * 1024) if args.context_audio else None
    verification.checked_input(receipt, raw, spoken)
    os.environ["HF_HUB_OFFLINE"] = os.environ["TRANSFORMERS_OFFLINE"] = "1"
    verifier = verification.TurboVerifier(args.verifier_model, args.verifier_sha256)
    with tempfile.TemporaryDirectory(prefix="cuda-verify-piece-") as scratch:
        result = contextual_verdict(receipt, raw, spoken, context, context_audio, verifier, scratch)
    atomic_bytes(args.output, canonical(result))


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="Bounded CUDA parity research job")
    sub = parser.add_subparsers(dest="action", required=True)
    execute = sub.add_parser("run")
    for name in ("source", "review", "plan", "work-dir", "breeze-python", "verifier-python",
                 "breeze-checkout", "model", "profile", "reference-audio", "reference-text", "verifier-model"):
        execute.add_argument("--" + name, type=Path, required=True)
    for name in ("model-sha256", "reference-profile-sha256", "verifier-sha256"):
        execute.add_argument("--" + name, required=True)
    execute.add_argument("--accept-research-license", action="store_true", required=True)
    execute.add_argument("--confirm-turbo-checkpoint", action="store_true", required=True)
    execute.add_argument("--expected-job")
    verify = sub.add_parser("verify-piece")
    for name in ("generation", "spoken-text", "context", "verifier-model", "output"):
        verify.add_argument("--" + name, type=Path, required=True)
    verify.add_argument("--context-audio", type=Path)
    verify.add_argument("--verifier-sha256", required=True)
    verify.add_argument("--confirm-turbo-checkpoint", action="store_true", required=True)
    args = parser.parse_args(arguments)
    try:
        if sys.platform != "linux":
            raise SynthesisError("Run the CUDA parity job in Linux/WSL2")
        if args.action == "verify-piece":
            if os.environ.get("FITBAUS_GPU_OWNER_TOKEN") is None:
                return supervise("narrator", [sys.executable, "-B", "-m",
                                              "transcriber.narrator_cuda_job", *arguments])
            verify_worker("narrator")
            verify_piece(args)
            return 0
        if os.environ.get("FITBAUS_GPU_OWNER_TOKEN") is not None:
            raise SynthesisError("Do not run the orchestrator under another GPU reservation")
        plan = verify_plan(read_json(args.source, MAX_JSON_BYTES), read_json(args.review, MAX_REVIEW_BYTES),
                           read_json(args.plan, MAX_JSON_BYTES), (PLANNER_V2,))
        runtimes = {"generation": interpreter_identity(args.breeze_python),
                    "verification": interpreter_identity(args.verifier_python)}
        job = job_identity(plan, args.model_sha256, args.reference_profile_sha256, args.verifier_sha256,
                           runtimes, digest_code())
        if args.expected_job is not None and args.expected_job != job["job_id"]:
            raise SynthesisError("CUDA job identity changed; resume refused")
        print(canonical({"job_id": job["job_id"], "research_only": True}).decode("ascii"), flush=True)
        print(canonical(run(args.work_dir, job, plan, Workers(args))).decode("ascii"))
        return 0
    except KeyboardInterrupt:
        return 130
    except (SynthesisError, NarratorError, QualificationError, GpuOwnershipError, OSError,
            subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        print(str(error) if isinstance(error, (SynthesisError, GpuOwnershipError)) else
              "CUDA parity job failed; retained research evidence was not deleted", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
