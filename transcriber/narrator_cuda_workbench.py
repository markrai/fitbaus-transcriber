import argparse
import os
from pathlib import Path
import sys

from . import narrator_cuda_completion as completion
from . import narrator_cuda_execution as execution
from . import narrator_cuda_job as research
from . import narrator_policy
from .narrator_qualification import MAX_JSON_BYTES, canonical, is_digest, sha
from .narrator_synthesis import (
    MAX_REVIEW_BYTES, PLANNER_V2, SynthesisError, atomic_bytes, audio_info, job_lock,
    read_object, verify_plan,
)

SCHEMA = "fitbaus.cuda-workbench-report/v1"


def scan(root, plan_digest, expected_job=None, *, preview_index=None):
    if not is_digest(plan_digest) or (expected_job is not None and not is_digest(expected_job)):
        raise SynthesisError("Invalid CUDA scan identity")
    base = execution.private_root(root) / plan_digest
    if base.is_symlink() or not base.is_dir():
        raise SynthesisError("Missing CUDA execution directory")
    with job_lock(base):
        execution.retained_bytes(base)
        source = read_object(base / "source.json", MAX_JSON_BYTES)
        review = read_object(base / "review.json", MAX_REVIEW_BYTES)
        plan = verify_plan(source, review, read_object(base / "plan.json", MAX_JSON_BYTES), (PLANNER_V2,))
        job = read_object(base / "job.json", execution.STAGE_LIMIT)
        actual = execution.identity(source, review, plan, job["model_sha256"], job["reference_profile_sha256"],
                                    job["verifier_sha256"], job["worker_runtimes"],
                                    execution.implementation_identity())
        if (job != actual or plan["plan_sha256"] != plan_digest
                or expected_job not in (None, job["job_id"])):
            raise SynthesisError("CUDA execution identity changed")
        prefix = execution.marker_prefix(base, plan)
        overlay = Path(root) / completion.STORE / plan_digest
        if overlay.is_symlink() or overlay.parent.is_symlink():
            raise SynthesisError("Invalid CUDA recovery store")
        if overlay.exists():
            execution.retained_bytes(overlay)
            if prefix != plan["segment_count"]:
                raise SynthesisError("Recovery cannot precede original execution")
        if prefix:
            for name in ("generation-runtime", "verifier-runtime"):
                read_object(base / (name + ".json"), execution.STAGE_LIMIT)
        accepted, flagged, pending = [], [], []
        frames = 0
        previous = preview = None
        for segment in plan["segments"][:prefix]:
            index = segment["index"]
            before = previous
            evidence, previous = research.run_segment(base, job, plan, segment, before, completion.NoWorkers(),
                                                      replay_only=True)
            row = {"job_id": job["job_id"], "segment_index": index,
                   "text_sha256": segment["text_sha256"], **evidence}
            if read_object(base / f"{index:06d}.json", execution.STAGE_LIMIT) != row:
                raise SynthesisError("CUDA checkpoint changed")
            if row["outcome"] == "accepted":
                if (overlay / f"{index:06d}").exists():
                    raise SynthesisError("Recovery targets an accepted segment")
                accepted.append(index)
                frames += row["frames"]
                if index == preview_index:
                    preview = previous[0]
            else:
                resolved = completion.resolve(base, overlay, job, plan, segment, row, before) if prefix == plan["segment_count"] else None
                if resolved and resolved["complete"]:
                    accepted.append(index)
                    frames += resolved["complete"]["frames"]
                else:
                    flagged.append(index)
                    if resolved and resolved["pending"]:
                        pending.append({"index": index, "action": resolved["pending"]["action"]})
        if preview_index is not None:
            if preview is None:
                raise SynthesisError("CUDA preview audio is not an original accepted checkpoint")
            return job["job_id"], preview
        return {"schema": SCHEMA, "job_id": job["job_id"], "plan_sha256": plan_digest,
                "model_sha256": job["model_sha256"], "reference_profile_sha256": job["reference_profile_sha256"],
                "verifier_sha256": job["verifier_sha256"], "accepted": accepted, "flagged": flagged,
                "pending": pending, "processed": prefix, "segment_count": plan["segment_count"],
                "audio_frames": frames}


def target(base, job, plan, index):
    if type(index) is not int or not 0 <= index < plan["segment_count"]:
        raise SynthesisError("Invalid CUDA review passage")
    found = None
    for item in completion.original_rows(base, job, plan):
        if item[0]["index"] == index:
            found = item
    segment, row, previous, _ = found
    if row["outcome"] != "needs_review":
        raise SynthesisError("Only original review passages may be changed")
    return segment, row, previous


def detail(base, overlay, job, plan, segment, row, previous):
    state = completion.resolve(base, overlay, job, plan, segment, row, previous)
    pieces = []
    reasons = set()
    for piece in state["unresolved"]:
        span = row["layout"]["pieces"][piece]
        attempts = []
        for entry in state["candidates"]:
            if entry["piece"] != piece:
                continue
            candidate = {k: v for k, v in entry.items() if k != "manual_approval_allowed"}
            item, raw, _ = completion.get_candidate(base, overlay / f'{segment["index"]:06d}', job,
                                                     segment, row["layout"], candidate)
            directory = base if item["scope"] == "base" else overlay / f'{segment["index"]:06d}' / item["scope"]
            record = read_object(directory / Path(item["path"]).parent / "verification.json", completion.LIMIT)
            reasons.update(item["reasons"])
            attempts.append({"attempt": item["attempt"], "precision": "bf16",
                             "audio_s": audio_info(raw)["frames"] / 24000,
                             "outcome": "passed" if item["disposition"] == "accept" else item["disposition"],
                             "reasons": item["reasons"], "transcript": record["verdict"].get("transcript", ""),
                             "audio_sha256": item["audio_sha256"], "verification_sha256": item["verification_sha256"],
                             "manual_approval_allowed": entry["manual_approval_allowed"]})
        pieces.append({"piece": piece, "text": segment["text"][span["start"]:span["end"]],
                       "content_class": span["content_class"], "attempts": attempts})
    return {"job_id": job["job_id"], "index": segment["index"], "cuda": True,
            "text": segment["text"], "section_index": segment["section_index"], "pieces": pieces,
            "reasons": sorted(reasons), "pending": state["pending"],
            "regeneration_rounds_left": max(0, narrator_policy.MAX_REGENERATION_ROUNDS - state["rounds"]
                                             + int(bool(state["pending"] and state["pending"]["action"] == "regenerate")))}


def approve(base, overlay, job, plan, segment, row, previous, choices, quota):
    state = completion.resolve(base, overlay, job, plan, segment, row, previous)
    if not isinstance(choices, list) or len(choices) != len(state["unresolved"]):
        raise SynthesisError("Select exactly one listened-to candidate for each unresolved CUDA piece")
    selected = []
    for piece, choice in zip(state["unresolved"], choices):
        if (not isinstance(choice, dict) or set(choice) != {"piece", "attempt", "audio_sha256", "verification_sha256"}
                or type(choice["piece"]) is not int or choice["piece"] != piece
                or type(choice["attempt"]) is not int):
            raise SynthesisError("Invalid CUDA candidate selection")
        matches = [item for item in state["candidates"]
                   if all(item[key] == value for key, value in choice.items()) and item["manual_approval_allowed"]]
        if len(matches) != 1:
            raise SynthesisError("CUDA candidate is stale or cannot be manually approved")
        selected.append(choice)
    for choice in selected:
        completion.resolve(base, overlay, job, plan, segment, row, previous, action="approve",
                           piece=choice["piece"], audio=choice["audio_sha256"],
                           verification=choice["verification_sha256"], quota=quota)
    return {"job_id": job["job_id"], "index": segment["index"], "state": "accepted"}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Private WSL CUDA Workbench bridge")
    parser.add_argument("action", choices=("scan", "preview", "detail", "audio", "approve", "regenerate"))
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--expected-job")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--index", type=int)
    parser.add_argument("--piece", type=int)
    parser.add_argument("--attempt", type=int)
    parser.add_argument("--choices", type=Path)
    for name in ("breeze-python", "verifier-python", "breeze-checkout", "model", "profile",
                 "reference-audio", "reference-text", "verifier-model"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--accept-research-license", action="store_true")
    parser.add_argument("--confirm-turbo-checkpoint", action="store_true")
    args = parser.parse_args(argv)
    try:
        if sys.platform != "linux" or os.environ.get("FITBAUS_GPU_OWNER_TOKEN") is not None:
            raise SynthesisError("Run the CUDA bridge in WSL outside GPU ownership")
        if not args.output.is_absolute() or args.output.exists() or args.output.is_symlink():
            raise SynthesisError("CUDA bridge report must be a new private file")
        if args.action == "scan":
            result = scan(args.work_dir, args.plan_sha256, args.expected_job)
        elif args.action == "preview":
            if type(args.index) is not int or args.index < 0:
                raise SynthesisError("Invalid CUDA preview index")
            job_id, raw = scan(args.work_dir, args.plan_sha256, args.expected_job, preview_index=args.index)
            wav = args.output.with_suffix(".wav")
            if wav.exists() or wav.is_symlink():
                raise SynthesisError("CUDA bridge WAV must be new")
            atomic_bytes(wav, raw)
            result = {"job_id": job_id, "audio_sha256": sha(raw), "audio_bytes": len(raw)}
        else:
            with completion.opened(args.work_dir, args.plan_sha256, args.expected_job) as (base, overlay, job, plan):
                segment, row, previous = target(base, job, plan, args.index)
                if args.action == "detail":
                    result = detail(base, overlay, job, plan, segment, row, previous)
                elif args.action == "audio":
                    state = completion.resolve(base, overlay, job, plan, segment, row, previous)
                    matches = [entry for entry in state["candidates"]
                               if entry["piece"] == args.piece and entry["attempt"] == args.attempt]
                    if len(matches) != 1:
                        raise SynthesisError("CUDA attempt audio unavailable")
                    entry = {k: v for k, v in matches[0].items() if k != "manual_approval_allowed"}
                    _, raw, _ = completion.get_candidate(base, overlay / f'{segment["index"]:06d}',
                                                         job, segment, row["layout"], entry)
                    wav = args.output.with_suffix(".wav")
                    if wav.exists() or wav.is_symlink():
                        raise SynthesisError("CUDA bridge WAV must be new")
                    atomic_bytes(wav, raw)
                    result = {"job_id": job["job_id"], "audio_sha256": sha(raw), "audio_bytes": len(raw)}
                else:
                    quota = execution.Quota(base)
                    if overlay.exists():
                        quota.used += execution.retained_bytes(overlay)
                    if args.action == "approve":
                        choices = read_object(args.choices, completion.LIMIT)
                        result = approve(base, overlay, job, plan, segment, row, previous, choices, quota)
                    else:
                        names = ("breeze_python", "verifier_python", "breeze_checkout", "model", "profile",
                                 "reference_audio", "reference_text", "verifier_model")
                        if (not all(getattr(args, name) is not None for name in names)
                                or not args.accept_research_license or not args.confirm_turbo_checkpoint):
                            raise SynthesisError("CUDA regeneration requires original pinned workers")
                        runtimes = {"generation": research.interpreter_identity(args.breeze_python),
                                    "verification": research.interpreter_identity(args.verifier_python)}
                        if runtimes != job["worker_runtimes"]:
                            raise SynthesisError("CUDA recovery worker environments changed")
                        for name in ("model_sha256", "reference_profile_sha256", "verifier_sha256"):
                            setattr(args, name, job[name])
                        state = completion.resolve(base, overlay, job, plan, segment, row, previous,
                                                   action="regenerate",
                                                   workers=execution.BudgetWorkers(research.Workers(args), quota),
                                                   quota=quota)
                        result = {"job_id": job["job_id"], "segment_index": segment["index"],
                                  "unresolved": state["unresolved"]}
        raw = canonical(result)
        if len(raw) > MAX_JSON_BYTES:
            raise SynthesisError("CUDA bridge report exceeds limit")
        atomic_bytes(args.output, raw)
        print(canonical({"job_id": result["job_id"], "report_sha256": sha(raw)}).decode("ascii"), flush=True)
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        print(str(error) if isinstance(error, SynthesisError) else
              "CUDA Workbench bridge failed; retained evidence preserved", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
