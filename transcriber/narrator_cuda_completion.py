import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys

from . import narrator_cuda_execution as execution
from . import narrator_cuda_generation as generation
from . import narrator_cuda_job as research
from . import narrator_policy
from .gpu_ownership import GpuOwnershipError
from .narrator_qualification import MAX_JSON_BYTES, QualificationError, canonical, is_digest, sha
from .narrator_reference import NarratorError
from .narrator_segmentation import join_wavs
from .narrator_synthesis import (
    MAX_REVIEW_BYTES, PLANNER_V2, SynthesisError, atomic_bytes, ensure_regular_destination,
    job_lock, read_object, verify_plan,
)

STORE = "cuda-narrator-completion"
REQUEST = "fitbaus.cuda-recovery-request/v1"
RESULT = "fitbaus.cuda-recovery-result/v1"
COMPLETION = "fitbaus.cuda-completion/v1"
LIMIT = research.MAX_STAGE_JSON
HARD_REASONS = frozenset(("token-limit", "over-cap", "duration-short", "duration-long", "silence"))


def seal(row, key):
    return {**row, key: sha(canonical(row))}


def write_new(path, row, quota):
    ensure_regular_destination(path)
    if path.exists():
        if read_object(path, MAX_JSON_BYTES) != row:
            raise SynthesisError("Retained CUDA completion evidence changed")
        return
    raw = canonical(row)
    if len(raw) > MAX_JSON_BYTES:
        raise SynthesisError("CUDA completion metadata exceeds limit")
    quota.reserve(len(raw))
    atomic_bytes(path, raw)


class NoWorkers:
    def generate(self, *args):
        raise SynthesisError("Completed evidence cannot generate audio")

    def verify(self, *args):
        raise SynthesisError("Completed evidence cannot launch verification")


@contextmanager
def opened(root, plan_digest, expected_job):
    if not is_digest(plan_digest) or not is_digest(expected_job):
        raise SynthesisError("Specify the exact execution plan and job identities")
    root = Path(root)
    base = execution.private_root(root) / plan_digest
    overlay = root / STORE / plan_digest
    if (not base.is_dir() or base.is_symlink() or not (base / "job.lock").is_file()
            or overlay.is_symlink() or overlay.parent.is_symlink()):
        raise SynthesisError("Invalid CUDA completion workspace")
    with job_lock(base):
        execution.retained_bytes(base)
        source = read_object(base / "source.json", MAX_JSON_BYTES)
        review = read_object(base / "review.json", MAX_REVIEW_BYTES)
        plan = verify_plan(source, review, read_object(base / "plan.json", MAX_JSON_BYTES), (PLANNER_V2,))
        job = read_object(base / "job.json", LIMIT)
        expected = execution.identity(source, review, plan, job["model_sha256"],
                                      job["reference_profile_sha256"], job["verifier_sha256"],
                                      job["worker_runtimes"], execution.implementation_identity())
        if job != expected or job["job_id"] != expected_job or plan["plan_sha256"] != plan_digest:
            raise SynthesisError("Restore the exact execution code and input identities")
        if execution.marker_prefix(base, plan) != plan["segment_count"]:
            raise SynthesisError("Finish original execution before resolving review passages")
        for name in ("generation-runtime", "verifier-runtime"):
            read_object(base / (name + ".json"), LIMIT)
        if overlay.exists():
            if not overlay.is_dir():
                raise SynthesisError("Invalid completion directory")
            execution.retained_bytes(overlay)
        yield base, overlay, job, plan


def original_rows(base, job, plan):
    previous = None
    for segment in plan["segments"]:
        before = previous
        evidence, previous = research.run_segment(base, job, plan, segment, previous, NoWorkers(),
                                                  replay_only=True)
        row = {"job_id": job["job_id"], "segment_index": segment["index"],
               "text_sha256": segment["text_sha256"], **evidence}
        if read_object(base / f'{segment["index"]:06d}.json', LIMIT) != row:
            raise SynthesisError("Original CUDA segment evidence changed")
        yield segment, row, before, previous


def candidate(directory, job, segment, layout, piece, route, scope):
    name = f'{segment["index"]:06d}.l{layout["level"]}.p{piece:02d}.a{route["attempt"]:02d}'
    path = directory / name
    spoken = research.piece_text(segment, layout["pieces"][piece], research.target())[0]
    receipt, raw = research.checked_generation(path, job, spoken, route)
    record = read_object(path / "verification.json", LIMIT)
    return {"piece": piece, "attempt": route["attempt"], "round": route["rounds"],
            "scope": scope, "path": name + "/passage.wav",
            "audio_sha256": receipt["audio_sha256"], "verification_sha256": record["record_sha256"],
            "disposition": record["verdict"]["disposition"], "reasons": record["verdict"]["reasons"]}, raw, spoken


def original_pieces(base, job, segment, row):
    layout = row["layout"]
    policy = research.target()
    selected, pool = {}, []
    accepted = iter(row["accepted_attempts"])
    for piece, span in enumerate(layout["pieces"]):
        found = None
        for index in range(narrator_policy.round_size(policy, span["content_class"])):
            route = generation.attempt_settings(span["content_class"], index)
            item = candidate(base, job, segment, layout, piece, route, "base")
            pool.append(item[0])
            if item[0]["disposition"] == "accept":
                found = item
                break
            if item[0]["disposition"] == "review":
                break
        if piece not in row["review_pieces"]:
            if found is None or next(accepted, None) != found[0]["verification_sha256"]:
                raise SynthesisError("Original accepted CUDA piece identity changed")
            selected[piece] = found
        elif found is not None:
            raise SynthesisError("Original review piece identity changed")
    if next(accepted, None) is not None:
        raise SynthesisError("Unexpected original accepted CUDA piece")
    return selected, pool


def get_candidate(base, segment_dir, job, segment, layout, entry):
    scope = entry["scope"]
    directory = base if scope == "base" else segment_dir / scope
    if scope != "base" and (not scope.isdecimal() or len(scope) != 6):
        raise SynthesisError("Invalid recovery attempt scope")
    span = layout["pieces"][entry["piece"]]
    route = generation.attempt_settings(span["content_class"], entry["attempt"], entry["round"])
    item = candidate(directory, job, segment, layout, entry["piece"], route, scope)
    if item[0] != entry:
        raise SynthesisError("Retained recovery candidate changed")
    return item


def approvable(entry):
    return not HARD_REASONS.intersection(entry["reasons"])


def request_for(job, row, number, action, *, piece=None, audio=None, verification=None):
    body = {"schema": REQUEST, "job_id": job["job_id"], "segment_index": row["segment_index"],
            "original_marker_sha256": sha(canonical(row)), "operation": number, "action": action,
            "implementation_sha256": sha(Path(__file__).read_bytes())}
    if action == "approve":
        if type(piece) is not int or not is_digest(audio) or not is_digest(verification):
            raise SynthesisError("Approval must identify one listened-to WAV and verification record")
        body.update(piece=piece, audio_sha256=audio, verification_sha256=verification,
                    operator_confirmed_listening=True)
    elif action != "regenerate":
        raise SynthesisError("Invalid recovery operation")
    return seal(body, "request_sha256")


def run_operation(base, segment_dir, directory, job, plan, segment, row, previous, selected, pool,
                  request, rounds, workers, quota, replay):
    layout = row["layout"]
    action = request["action"]
    additions = []
    if action == "approve":
        piece = request["piece"]
        matches = [entry for entry in pool if entry["piece"] == piece
                   and entry["audio_sha256"] == request["audio_sha256"]
                   and entry["verification_sha256"] == request["verification_sha256"] and approvable(entry)]
        if piece in selected or len(matches) != 1:
            raise SynthesisError("Approval does not identify an unresolved verified candidate")
        item = get_candidate(base, segment_dir, job, segment, layout, matches[0])
        selected[piece] = item
        additions.append({"piece": piece, "candidate": item[0], "authority": "operator-listened"})
    else:
        if rounds > narrator_policy.MAX_REGENERATION_ROUNDS:
            raise SynthesisError("CUDA regeneration round limit reached")
        policy = research.target()
        for name in ("generation-runtime", "verifier-runtime"):
            path = directory / (name + ".json")
            value = read_object(base / (name + ".json"), LIMIT)
            if replay:
                if read_object(path, LIMIT) != value:
                    raise SynthesisError("Recovery worker runtime differs from original")
            else:
                write_new(path, value, quota)
        for piece, span in enumerate(layout["pieces"]):
            if piece in selected:
                continue
            spoken = research.piece_text(segment, span, policy)[0]
            chosen = [(selected[i][1], selected[i][2], selected[i][0]["verification_sha256"])
                      for i in range(piece) if i in selected]
            context, context_audio = research.context_for(plan, segment, layout, piece, chosen, previous, policy)
            size = narrator_policy.round_size(policy, span["content_class"])
            for index in range(rounds * size, (rounds + 1) * size):
                route = generation.attempt_settings(span["content_class"], index, rounds)
                raw, digest, verdict = research.attempt(directory, job, segment, layout, piece, route,
                                                        spoken, context, context_audio, workers, replay)
                item = candidate(directory, job, segment, layout, piece, route, directory.name)
                if (item[1] != raw or item[0]["verification_sha256"] != digest
                        or item[0]["disposition"] != verdict["disposition"]):
                    raise SynthesisError("Recovery attempt evidence differs")
                pool.append(item[0])
                if verdict["passed"]:
                    selected[piece] = item
                    additions.append({"piece": piece, "candidate": item[0], "authority": "risk-v3"})
                    break
                if verdict["disposition"] == "review" or "over-cap" in verdict["reasons"]:
                    break
    result = seal({"schema": RESULT, "request_sha256": request["request_sha256"],
                   "additions": additions,
                   "unresolved": [i for i in range(len(layout["pieces"])) if i not in selected]},
                  "result_sha256")
    if replay:
        if read_object(directory / "result.json", LIMIT) != result:
            raise SynthesisError("Retained recovery result changed")
    else:
        write_new(directory / "result.json", result, quota)
    return result


def resolve(base, overlay, job, plan, segment, row, previous, *, action=None, piece=None,
            audio=None, verification=None, workers=None, quota=None):
    selected, pool = original_pieces(base, job, segment, row)
    authorities = {i: "risk-v3" for i in selected}
    segment_dir = overlay / f'{segment["index"]:06d}'
    rounds = number = 0
    pending = None
    if segment_dir.exists():
        if segment_dir.is_symlink() or not segment_dir.is_dir():
            raise SynthesisError("Invalid segment recovery directory")
        entries = sorted(segment_dir.iterdir())
        for directory in entries:
            if directory.name != f"{number:06d}" or directory.is_symlink() or not directory.is_dir():
                raise SynthesisError("Noncontiguous recovery operation history")
            if directory == entries[-1] and not any(directory.iterdir()):
                break
            request = read_object(directory / "request.json", LIMIT)
            expected = request_for(job, row, number, request["action"], piece=request.get("piece"),
                                   audio=request.get("audio_sha256"), verification=request.get("verification_sha256"))
            if request != expected or len(selected) == len(row["layout"]["pieces"]):
                raise SynthesisError("Invalid recovery request history")
            rounds += request["action"] == "regenerate"
            result_path = directory / "result.json"
            ensure_regular_destination(result_path)
            if not result_path.exists():
                if directory != entries[-1]:
                    raise SynthesisError("Incomplete recovery operation before later evidence")
                pending = request
                break
            result = run_operation(base, segment_dir, directory, job, plan, segment, row, previous,
                                   selected, pool, request, rounds, NoWorkers(), None, True)
            authorities.update((entry["piece"], entry["authority"]) for entry in result["additions"])
            number += 1
    if action is not None:
        if (overlay / "completion.json").exists() or (overlay / "completion.json").is_symlink():
            raise SynthesisError("Sealed CUDA completion cannot be edited")
        if len(selected) == len(row["layout"]["pieces"]):
            raise SynthesisError("This segment is already resolved")
        request = request_for(job, row, number, action, piece=piece, audio=audio, verification=verification)
        if pending is not None:
            if request != pending:
                raise SynthesisError("Resume the incomplete recovery operation before another decision")
        else:
            if action == "regenerate" and rounds >= narrator_policy.MAX_REGENERATION_ROUNDS:
                raise SynthesisError("CUDA regeneration round limit reached")
            if action == "approve" and (piece in selected or not any(
                    entry["piece"] == piece and entry["audio_sha256"] == audio
                    and entry["verification_sha256"] == verification and approvable(entry) for entry in pool)):
                raise SynthesisError("Approval does not match an unresolved candidate")
            rounds += action == "regenerate"
        directory = segment_dir / f"{number:06d}"
        directory.mkdir(parents=True, exist_ok=True)
        write_new(directory / "request.json", request, quota)
        result = run_operation(base, segment_dir, directory, job, plan, segment, row, previous,
                               selected, pool, request, rounds, workers, quota, False)
        authorities.update((entry["piece"], entry["authority"]) for entry in result["additions"])
        pending = None
    unresolved = [i for i in range(len(row["layout"]["pieces"])) if i not in selected]
    if not unresolved and pending is None:
        raw, frames = join_wavs([selected[i][1] for i in range(len(selected))])
        complete = {"audio_sha256": sha(raw), "frames": frames,
                    "pieces": [{"candidate": selected[i][0], "authority": authorities[i]}
                               for i in range(len(selected))]}
    else:
        complete = None
    return {"segment_index": segment["index"], "unresolved": unresolved, "rounds": rounds,
            "pending": pending, "candidates": [{**entry, "manual_approval_allowed": approvable(entry)}
                                                for entry in pool if entry["piece"] in unresolved],
            "complete": complete}


def complete_book(base, overlay, job, plan, quota, *, seal_book=False):
    entries, unresolved = [], []
    if overlay.exists():
        for path in overlay.iterdir():
            if path.name == "completion.json":
                ensure_regular_destination(path)
            elif (not path.is_dir() or not path.name.isdecimal() or len(path.name) != 6
                  or int(path.name) >= plan["segment_count"]):
                raise SynthesisError("Unexpected CUDA completion evidence")
    for segment, row, previous, original in original_rows(base, job, plan):
        index = segment["index"]
        if row["outcome"] == "accepted":
            if (overlay / f"{index:06d}").exists():
                raise SynthesisError("Recovery evidence targets an already accepted segment")
            if original is None:
                raise SynthesisError("Missing original accepted audio")
            selected, _ = original_pieces(base, job, segment, row)
            raw, frames = join_wavs([selected[i][1] for i in range(len(selected))])
            if raw != original[0] or sha(raw) != row["audio_sha256"] or frames != row["frames"]:
                raise SynthesisError("Original accepted segment audio changed")
            completion = {"audio_sha256": sha(raw), "frames": frames,
                          "pieces": [{"candidate": selected[i][0], "authority": "risk-v3"}
                                     for i in range(len(selected))]}
        else:
            state = resolve(base, overlay, job, plan, segment, row, previous)
            completion = state["complete"]
        if completion is None:
            unresolved.append(index)
        else:
            entries.append({"segment_index": index, "text_sha256": segment["text_sha256"],
                            "original_marker_sha256": sha(canonical(row)), **completion})
    if unresolved:
        if (overlay / "completion.json").exists():
            raise SynthesisError("Previously sealed completion no longer resolves")
        return {"job_id": job["job_id"], "state": "needs_review", "unresolved_segments": unresolved,
                "completed_segments": len(entries), "workbench_admitted": False}
    ledger = seal({"schema": COMPLETION, "job_id": job["job_id"], "plan_sha256": plan["plan_sha256"],
                   "implementation_sha256": sha(Path(__file__).read_bytes()), "segments": entries,
                   "workbench_admitted": False, "publication_authorized": False}, "completion_sha256")
    path = overlay / "completion.json"
    ensure_regular_destination(path)
    if path.exists():
        if read_object(path, MAX_JSON_BYTES) != ledger:
            raise SynthesisError("Retained CUDA completion ledger changed")
    elif seal_book:
        overlay.mkdir(parents=True, exist_ok=True)
        write_new(path, ledger, quota)
    return {"job_id": job["job_id"], "state": "resolved", "completed_segments": len(entries),
            "completion_sha256": ledger["completion_sha256"], "sealed": path.exists(),
            "workbench_admitted": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Resolve reviewed CUDA execution without rewriting original evidence")
    parser.add_argument("action", choices=("inspect", "regenerate", "approve", "seal"))
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--expected-job", required=True)
    parser.add_argument("--segment", type=int)
    parser.add_argument("--piece", type=int)
    parser.add_argument("--audio-sha256")
    parser.add_argument("--verification-sha256")
    parser.add_argument("--confirm-listened", action="store_true")
    for name in ("breeze-python", "verifier-python", "breeze-checkout", "model", "profile",
                 "reference-audio", "reference-text", "verifier-model"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--accept-research-license", action="store_true")
    parser.add_argument("--confirm-turbo-checkpoint", action="store_true")
    args = parser.parse_args(argv)
    try:
        if sys.platform != "linux" or os.environ.get("FITBAUS_GPU_OWNER_TOKEN") is not None:
            raise SynthesisError("Run CUDA completion in WSL2 outside a GPU reservation")
        with opened(args.work_dir, args.plan_sha256, args.expected_job) as (base, overlay, job, plan):
            workers = NoWorkers()
            if args.action == "regenerate":
                names = ("breeze_python", "verifier_python", "breeze_checkout", "model", "profile",
                         "reference_audio", "reference_text", "verifier_model")
                if (not all(getattr(args, name) is not None for name in names)
                        or not args.accept_research_license or not args.confirm_turbo_checkpoint):
                    raise SynthesisError("Regeneration requires the original worker assets and acknowledgements")
                runtimes = {"generation": research.interpreter_identity(args.breeze_python),
                            "verification": research.interpreter_identity(args.verifier_python)}
                if runtimes != job["worker_runtimes"]:
                    raise SynthesisError("Recovery worker environments differ from original")
                for name in ("model_sha256", "reference_profile_sha256", "verifier_sha256"):
                    setattr(args, name, job[name])
                workers = research.Workers(args)
            if args.action == "approve" and not args.confirm_listened:
                raise SynthesisError("Listen to the exact retained WAV before explicit approval")
            quota = execution.Quota(base)
            if overlay.exists():
                quota.used += execution.retained_bytes(overlay)
            if args.action == "seal" or (args.action == "inspect" and args.segment is None):
                result = complete_book(base, overlay, job, plan, quota, seal_book=args.action == "seal")
            else:
                if args.segment is None or not 0 <= args.segment < plan["segment_count"]:
                    raise SynthesisError("Specify an exact review segment index")
                target = None
                for item in original_rows(base, job, plan):
                    if item[0]["index"] == args.segment:
                        target = item
                segment, row, previous, _ = target
                if row["outcome"] != "needs_review":
                    raise SynthesisError("Only original review segments may be changed")
                if args.action != "inspect" and (overlay / "completion.json").exists():
                    raise SynthesisError("Sealed CUDA completion cannot be edited")
                action = None if args.action == "inspect" else args.action
                result = resolve(base, overlay, job, plan, segment, row, previous, action=action,
                                 piece=args.piece, audio=args.audio_sha256, verification=args.verification_sha256,
                                 workers=execution.BudgetWorkers(workers, quota), quota=quota)
                result.update(job_id=job["job_id"], source_text=segment["text"],
                              base_directory=str(base), recovery_directory=str(overlay / f"{args.segment:06d}"))
            print(canonical(result).decode("ascii"), flush=True)
            return 0
    except KeyboardInterrupt:
        return 130
    except (SynthesisError, NarratorError, QualificationError, GpuOwnershipError, OSError,
            subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        print(str(error) if isinstance(error, (SynthesisError, GpuOwnershipError)) else
              "CUDA completion stopped; retained evidence was not deleted", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
