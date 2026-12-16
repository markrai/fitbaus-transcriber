import argparse
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback

from . import narrator_jobs as jobs
from . import narrator_mlx, narrator_mlx_runtime, narrator_policy as policies, narrator_presentation, narrator_verifier
from . import narrator_contract, narrator_edges, narrator_provenance
from .narrator_breeze import model_identity
from .narrator_qualification import MAX_JSON_BYTES, QualificationError, canonical, is_digest, read_json, sha
from .narrator_reference import (
    MAX_PROFILE_BYTES, MAX_TEXT_BYTES, MAX_WAV_BYTES, NarratorError, bounded_read, verify_reference,
)
from .narrator_synthesis import MAX_REVIEW_BYTES, PLANNERS, PLANNER_V2, PLANNER_NOTES, SynthesisError, atomic_bytes, verify_plan


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = jobs.RUN_SCHEMA
MAX_BATCH = 512


class PolicyRun:
    def __init__(self, policy, renderer, verifier, scratch, plan, context):
        if context is None:
            raise SynthesisError("New narration attempts must record their provenance")
        self.policy = policy
        self.plan = plan
        self.context = context
        self.renderer = renderer
        self.verifier = verifier
        self.scratch = Path(scratch)
        self.attempts = self.retries = self.fallbacks = self.relayouts = 0
        self.render_s = 0.0
        self.peak_mlx_bytes = 0
        self.reasons = {}

    def preceding(self, directory, job, segment, layout, piece, chosen):
        """Text before the piece in its section and the latest accepted audio before it, if any."""
        span = layout["pieces"][piece]
        if piece:
            before = layout["pieces"][piece - 1]
            context_text = segment["text"][before["start"]:before["end"]]
            presentation = self.policy["presentation"]["name"]
            if presentation in narrator_presentation.SPOKEN_PRESENTATIONS:
                context_text = narrator_presentation.present_piece(segment, before, presentation)[0]
            return (segment["text"][:span["start"]], context_text,
                    chosen[piece - 1][1] if len(chosen) >= piece else None, "previous-piece")
        index = segment["index"]
        if index == 0 or self.plan["segments"][index - 1]["section_index"] != segment["section_index"]:
            return None, "", None, "silence"
        previous = self.plan["segments"][index - 1]
        found = jobs.verified_segment(directory, job, previous)
        context_text = previous["text"]
        presentation = self.policy["presentation"]["name"]
        if found and presentation in narrator_presentation.SPOKEN_PRESENTATIONS:
            context_text = " ".join(narrator_presentation.present_piece(previous, span, presentation)[0]
                                    for span in found[1]["layout"]["pieces"])
        return previous["text"], context_text, found[0] if found else None, "previous-segment"

    def edge_context(self, directory, job, segment, layout, piece, chosen, raw):
        limits = self.policy["verification"].get("edges") or self.policy["verification"].get("content")
        if limits is None:
            return None
        before, context_text, context_audio, kind = self.preceding(directory, job, segment, layout, piece, chosen)
        boundary = segment.get("start_boundary") if piece == 0 else None
        if piece == 0 and boundary is None and before is None:
            boundary = "section"

        def corroborate():
            probe = self.scratch / "corroborate.wav"
            atomic_bytes(probe, narrator_edges.corroboration_probe(raw, context_audio, limits["context_s"],
                                                                   limits["pad_s"]))
            return {"transcript": self.verifier.transcribe(probe),
                    "context": kind if context_audio is not None else "silence"}
        span = layout["pieces"][piece]
        return {"inside": narrator_edges.opens_inside_sentence(before, boundary,
                                                               segment["text"][span["start"]:span["end"]]),
                "context_text": context_text if context_audio is not None else "", "corroborate": corroborate}

    def render_attempt(self, segment, layout, piece, route):
        span = layout["pieces"][piece]
        spoken, _ = narrator_presentation.present_piece(segment, span, self.policy["presentation"]["name"])
        if sha(spoken.encode("utf-8")) != span["spoken_sha256"]:
            raise SynthesisError("Spoken input differs from the sealed layout")
        return self.renderer.attempt(spoken, route)

    def attempt(self, directory, job, segment, layout, piece, route, chosen=()):
        raw, render = self.render_attempt(segment, layout, piece, route)
        return self.verify_attempt(directory, job, segment, layout, piece, route, raw, render, self.context, chosen)

    def verify_attempt(self, directory, job, segment, layout, piece, route, raw, render, context, chosen=()):
        span = layout["pieces"][piece]
        source = segment["text"][span["start"]:span["end"]]
        presentation = self.policy["presentation"]["name"]
        spoken, edits = narrator_presentation.present_piece(segment, span, presentation)
        if sha(spoken.encode("utf-8")) != span["spoken_sha256"]:
            raise SynthesisError("Spoken input differs from the sealed layout")
        probe = self.scratch / "verify.wav"
        atomic_bytes(probe, raw)
        transcript = self.verifier.transcribe(probe)
        expected = spoken if presentation in narrator_presentation.SPOKEN_PRESENTATIONS else source
        verdict = narrator_verifier.verdict(self.policy, span["content_class"], expected, transcript, raw, render,
                                            self.edge_context(directory, job, segment, layout, piece, chosen, raw))
        if presentation in narrator_presentation.SPOKEN_PRESENTATIONS:
            verdict["presentation"] = narrator_presentation.presentation_evidence(source, spoken, edits, presentation)
        provenance = narrator_provenance.attempt(context, job, self.plan, self.policy, segment, layout, piece,
                                                 route, raw, verdict)
        record = jobs.attempt_record(job, segment, layout, piece, route, raw, render, verdict, provenance)
        jobs.write_attempt(directory, record, raw)
        self.attempts += 1
        self.retries += route["attempt"] > 0
        self.fallbacks += route["route"] == "fallback"
        self.render_s += render["render_s"]
        self.peak_mlx_bytes = max(self.peak_mlx_bytes, render["peak_mlx_bytes"])
        for reason in verdict["reasons"]:
            self.reasons[reason] = self.reasons.get(reason, 0) + 1
        return record, raw

    def segment(self, directory, job, segment, *, attempt=None, finalize=True):
        attempt = self.attempt if attempt is None else attempt
        level = jobs.layout_level(directory, segment["index"])
        rounds = jobs.regeneration_rounds(directory, segment["index"])
        while True:
            layout = narrator_presentation.layout_segment(segment, self.policy, level)
            chosen, exhausted, relayout = [], [], False
            for piece, span in enumerate(layout["pieces"]):
                history = jobs.piece_attempts(directory, job, segment, layout, piece, jobs.MAX_ATTEMPT_FILES)
                passed = next((row for row in history if row[0]["outcome"] == "passed"), None)
                size = policies.round_size(self.policy, span["content_class"])
                while passed is None:
                    if (history and history[-1][0]["verification"].get("disposition") == "review"
                            and history[-1][0]["attempt"] // size >= rounds):
                        exhausted.append(piece)
                        break
                    if (level < narrator_presentation.MAX_LEVEL and history
                            and "over-cap" in history[-1][0]["verification"]["reasons"]):
                        relayout = True
                        break
                    route = policies.route(self.policy, span["content_class"], len(history), rounds)
                    if route is None:
                        exhausted.append(piece)
                        break
                    history.append(attempt(directory, job, segment, layout, piece, route, chosen))
                    if history[-1][0]["outcome"] == "passed":
                        passed = history[-1]
                if relayout:
                    break
                if passed is not None:
                    chosen.append(passed)
            if relayout:
                level += 1
                if finalize:
                    self.relayouts += 1
                continue
            if exhausted:
                rows = [record for piece in exhausted for record, _ in
                        jobs.piece_attempts(directory, job, segment, layout, piece, jobs.MAX_ATTEMPT_FILES)]
                if finalize:
                    jobs.mark_review(directory, job, segment, layout, rows,
                                     sorted({reason for row in rows for reason in row["verification"]["reasons"]}))
                return "needs_review"
            if finalize:
                jobs.commit_segment(directory, job, segment, layout, chosen)
            return "accepted"


def progress_printer():
    model = os.environ.get("FITBAUS_NARRATOR_PROGRESS_MODEL")
    if model is None:
        return None
    if not is_digest(model):
        raise SynthesisError("Invalid research progress model identity")

    def emit(event):
        print("FITBAUS_NARRATOR_PROGRESS " + canonical({**event, "model_sha256": model}).decode("ascii"),
              flush=True)
    return emit


def stop_path():
    value = os.environ.get("FITBAUS_NARRATOR_STOP_FILE")
    if value is None:
        return None
    if not value or "\x00" in value or not Path(value).is_absolute():
        raise SynthesisError("Invalid research stop-request path")
    return Path(value)


def run_policy_job(root, plan, profile_sha256, adapter_id, policy, renderer, verifier, *, max_new, context,
                   expected_job=None, progress=None, stop=None, contract=None, note_epub=None, note_review=None,
                   batch_size=None):
    if batch_size is not None or (contract is not None and contract.get("schema") == narrator_contract.BATCH_SCHEMA):
        from . import narrator_batch
        narrator_batch.check_mode(batch_size, contract)
    if contract is not None:
        schema, needed = contract.get("schema"), narrator_contract.CONTENT_SCHEMAS.get(policy["verification"]["name"])
        covered = schema == needed if needed else schema not in narrator_contract.CONTENT_SCHEMAS.values()
    if contract is not None and not covered:
        raise SynthesisError("The synthesis contract does not cover this policy's verification")
    if type(max_new) is not int or not 1 <= max_new <= MAX_BATCH:
        raise SynthesisError("Invalid segment budget")
    presentation = policy["presentation"]["name"]
    noted = presentation in narrator_presentation.NOTES_PRESENTATIONS
    if presentation in narrator_presentation.SPOKEN_PRESENTATIONS and not noted and plan.get("policy") != PLANNER_V2:
        raise SynthesisError("Spoken presentation requires sentence-chunks-v2")
    if noted != (plan.get("policy") == PLANNER_NOTES):
        raise SynthesisError("Note presentation requires sentence-notes-v1 and its matching policy")
    if noted:
        from .narrator_source import MAX_SOURCE_BYTES, prepare_epub
        if not isinstance(note_epub, bytes) or not 0 < len(note_epub) <= MAX_SOURCE_BYTES:
            raise SynthesisError("Note-aware synthesis requires the original bounded EPUB")
        if sha(note_epub) != plan.get("source_sha256"):
            raise SynthesisError("Original EPUB identity differs from the reviewed plan")
        source = prepare_epub(note_epub, note_references=True)
        verify_plan(source, note_review, plan, (PLANNER_NOTES,))
    elif note_epub is not None or note_review is not None:
        raise SynthesisError("Original EPUB evidence is reserved for note-aware synthesis")
    with tempfile.TemporaryDirectory(prefix="fitbaus-n5-verify-") as scratch, \
            jobs.open_policy_job(root, plan, profile_sha256, adapter_id, policy, expected_job,
                                 contract) as (directory, job):
        if context is None or context["implementation"]["adapter_sha256"] != adapter_id:
            raise SynthesisError("Attempt provenance does not belong to this worker")
        run = PolicyRun(policy, renderer, verifier, scratch, plan, context)
        scheduler = (narrator_batch.BatchScheduler(run, directory, job, batch_size) if batch_size is not None else None)
        if scheduler is not None:
            scheduler.recover()
        state = jobs.job_state(directory, job, plan)
        accepted, review = set(state["accepted"]), set(state["needs_review"])
        frames = state["audio_frames"]

        def report(generated, segment=None, outcome=None):
            if progress is not None:
                event = {"job_id": job["job_id"], "adapter_sha256": adapter_id, "plan_sha256": plan["plan_sha256"],
                         "policy": job["policy"], "segment_count": plan["segment_count"],
                         "completed_segments": len(accepted), "needs_review_segments": len(review),
                         "generated_segments": generated, "audio_frames": frames}
                if segment is not None:
                    event.update(last_segment=segment, last_outcome=outcome)
                progress(event)
        report(0)
        generated = 0

        def completed(segment, outcome):
            nonlocal generated, frames
            if outcome == "accepted":
                found = jobs.verified_segment(directory, job, segment)
                if found is None:
                    raise SynthesisError("Committed narration checkpoint failed verification")
                accepted.add(segment["index"])
                frames += found[1]["frames"]
            else:
                review.add(segment["index"])
            generated += 1
            report(generated, segment["index"], outcome)

        if scheduler is not None:
            scheduler.execute(accepted, review, max_new, stop, completed)
        else:
            for segment in plan["segments"]:
                if segment["index"] in accepted or segment["index"] in review:
                    continue
                if generated >= max_new or (stop is not None and stop.exists()):
                    break
                completed(segment, run.segment(directory, job, segment))
        pending = plan["segment_count"] - len(accepted) - len(review)
        outcome = ("research_complete" if len(accepted) == plan["segment_count"] else
                   "needs_review" if not pending else "paused")
        state = {"accepted": accepted, "needs_review": sorted(review), "pending": pending, "audio_frames": frames}
        return {"schema": SCHEMA, "job_id": job["job_id"], "policy": job["policy"],
                "policy_sha256": job["policy_sha256"], "adapter_sha256": adapter_id,
                "segment_count": plan["segment_count"], "completed_segments": len(state["accepted"]),
                "needs_review_segments": state["needs_review"], "pending_segments": state["pending"],
                "generated_segments": generated, "audio_frames": state["audio_frames"], "state": outcome,
                "attempts": run.attempts, "retries": run.retries, "fallback_attempts": run.fallbacks,
                "relayouts": run.relayouts, "rejection_reasons": run.reasons,
                "render_s": scheduler.render_s if scheduler is not None else run.render_s,
                "peak_mlx_bytes": run.peak_mlx_bytes, "research_only": True, "synthesis_qualified": False,
                **({"batch": scheduler.metrics()} if scheduler is not None else {})}


def contract_schema(policy, batch_size=None):
    """The contract that covers everything a policy's synthesis and verdicts depend on."""
    named = None if policy is None else policy["verification"]["name"]
    if named not in narrator_contract.CONTENT_SCHEMAS:
        return narrator_contract.SCHEMA if batch_size is None else narrator_contract.BATCH_SCHEMA
    if batch_size is not None:
        raise SynthesisError(named + " is available only with serial execution")
    return narrator_contract.CONTENT_SCHEMAS[named]


def job_identity(root, plan, model_sha256, verifier_identity, batch_size=None, policy=None):
    """New jobs are sealed under an explicit synthesis runtime contract. A plan whose saved job predates
    contracts (fitbaus.narrator-job/v2) keeps its whole-file adapter identity, exactly as before."""
    saved = jobs.plan_jobs(root, plan["plan_sha256"])
    if saved and saved[0]["schema"] == jobs.JOB_SCHEMA_V2 and batch_size is None:
        return None, narrator_mlx_runtime.adapter_identity(model_sha256, verifier_identity)
    contract = narrator_contract.contract(model_sha256, verifier_identity, schema=contract_schema(policy, batch_size))
    return contract, narrator_contract.identity(contract)


def policy_run(args):
    started = time.perf_counter()
    narrator_mlx.require_platform()
    policy = policies.require_runnable(policies.registered(args.policy))
    model = narrator_mlx.checked_model(args.model)
    hashing = time.perf_counter()
    if not is_digest(args.model_sha256) or model_identity(model) != args.model_sha256:
        raise SynthesisError("Local checkpoint does not match operator-bound model identity")
    model_hash_s = time.perf_counter() - hashing
    source = read_json(args.source, MAX_JSON_BYTES)
    review = read_json(args.review, MAX_REVIEW_BYTES)
    plan = read_json(args.plan, MAX_JSON_BYTES)
    verify_plan(source, review, plan, PLANNERS)
    note_epub = None
    original = getattr(args, "original_epub", None)
    if original is not None:
        from .narrator_source import source_bytes
        note_epub = source_bytes(original)
    if policy["presentation"]["name"] in narrator_presentation.NOTES_PRESENTATIONS and note_epub is None:
        raise SynthesisError("Note-aware synthesis requires --original-epub")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    swap_before = narrator_mlx_runtime.swap_counters()
    with tempfile.TemporaryDirectory(prefix="fitbaus-mlx-b1-") as temporary:
        directory = Path(temporary)
        profile, audio, text = (directory / name for name in ("profile.json", "b1.wav", "b1.txt"))
        for destination, original, limit in ((profile, args.profile, MAX_PROFILE_BYTES),
                                              (audio, args.reference_audio, MAX_WAV_BYTES),
                                              (text, args.reference_text, MAX_TEXT_BYTES)):
            destination.write_bytes(bounded_read(original, limit))
        try:
            bound = verify_reference(profile, audio, text)
        except NarratorError:
            raise SynthesisError("B1 reference verification failed") from None
        verifier = narrator_verifier.VerifierClient(args.verifier_python, policy["verification"]["model"], ROOT)
        try:
            batch_size = getattr(args, "batch_size", None)
            contract, adapter_id = job_identity(args.work_dir, plan, args.model_sha256, verifier.identity, batch_size,
                                                 policy)
            renderer = narrator_mlx_runtime.PolicyRenderer(model, audio, text.read_text(encoding="utf-8").strip(),
                                                           policy)
            context = narrator_provenance.worker_context(
                narrator_provenance.implementation(ROOT, adapter_id), args.model_sha256, verifier.identity)
            result = run_policy_job(args.work_dir, plan, sha(canonical(bound)), adapter_id, policy, renderer,
                                    verifier, max_new=args.max_new, context=context,
                                    expected_job=os.environ.get("FITBAUS_NARRATOR_EXPECTED_JOB"),
                                    progress=progress_printer(), stop=stop_path(), contract=contract,
                                    note_epub=note_epub, note_review=review if note_epub is not None else None,
                                    batch_size=batch_size)
        finally:
            verifier.close()
    swap_after = narrator_mlx_runtime.swap_counters()
    result["model_sha256"] = args.model_sha256
    result["implementation"] = {key: context["implementation"][key] for key in ("commit", "commit_state")}
    result["verifier"] = {key: verifier.identity[key] for key in ("engine", "model", "model_sha256", "packages")}
    result["performance"] = {
        "worker_s": time.perf_counter() - started, "model_hash_s": model_hash_s,
        "model_load_s": renderer.model_load_s, "model_loads": renderer.loads,
        "verifier_load_s": verifier.load_s, "verifier_starts": verifier.starts, "verify_s": verifier.verify_s, "render_s": result.pop("render_s"),
        "swapout_bytes": (swap_after["swapouts_bytes"] - swap_before["swapouts_bytes"]
                          if swap_before and swap_after else None),
        "memory_pressure_free_percent": narrator_mlx_runtime.memory_pressure_free_percent()}
    if batch_size is not None:
        result["performance"].update(renderer_releases=renderer.releases, renderer_release_s=renderer.release_s,
                                     last_release=renderer.last_release, verifier_batches=verifier.batches)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Native Breeze narration under a versioned, verified policy")
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("policy-run")
    for name in ("model", "work-dir", "profile", "reference-audio", "reference-text", "source", "review", "plan",
                 "verifier-python"):
        run.add_argument("--" + name, type=Path, required=True)
    run.add_argument("--model-sha256", required=True)
    run.add_argument("--policy", required=True)
    run.add_argument("--original-epub", type=Path)
    run.add_argument("--max-new", type=int, required=True)
    run.add_argument("--batch-size", type=int, choices=range(1, 8))
    run.add_argument("--accept-research-license", action="store_true")
    args = parser.parse_args(argv)
    if not args.accept_research_license:
        print("Explicit research-license acknowledgement required.", file=sys.stderr)
        return 1
    try:
        result = policy_run(args)
    except KeyboardInterrupt:
        print("Narration interrupted; committed checkpoints retained", file=sys.stderr)
        return 130
    except narrator_verifier.VerificationUnavailable as error:
        print("Local verification unavailable; narration paused and accepted audio retained: " + str(error),
              file=sys.stderr)
        return 3
    except (SynthesisError, NarratorError, QualificationError, OSError, ImportError, RuntimeError, ValueError,
            RecursionError, AttributeError, TypeError, KeyError):
        traceback.print_exc(file=sys.stderr)
        return 1
    print(canonical(result).decode("ascii"))
    return 0


def launch_cli(argv=None):
    from .gpu_ownership import launch
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == "policy-run" and not any(a in ("-h", "--help") for a in arguments):
        return launch("narrator", ["mlx-policy", *arguments])
    return main(arguments)


if __name__ == "__main__":
    raise SystemExit(launch_cli())
