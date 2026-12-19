"""Experimental, resumable recovery execution; never a production checkpoint or delivery."""
import argparse
from collections import Counter
import os
from pathlib import Path
import tempfile
import sys

from . import narrator_acoustic_evidence as acoustic, narrator_contract as contracts
from . import narrator_equivalence_v3 as equivalence, narrator_jobs as jobs
from . import narrator_policy as policies, narrator_recovery_plan as recovery
from . import narrator_verifier as verifier
from .narrator_qualification import canonical, is_digest, sha
from .narrator_segmentation import join_wavs
from .narrator_synthesis import (SynthesisError, atomic_bytes, audio_info, bounded_audio,
                                 ensure_regular_destination, job_lock, read_object, seal)

SCHEMA = "fitbaus.narrator-recovery-trial/v1"
RECEIPT = "fitbaus.narrator-recovery-trial-piece/v1"
TARGET = "strict-dual-text-trial-v1"
MAX_RETRIES = 2
MAX_RECEIPT = 2 * 1024 * 1024


def sealed(value, key):
    return seal({k: v for k, v in value.items() if k != key}, key)


def write_once(path, value):
    ensure_regular_destination(path)
    if path.exists():
        if read_object(path, recovery.MAX_PLAN_BYTES) != value:
            raise SynthesisError("Trial artifact identity changed")
    else:
        atomic_bytes(path, canonical(value))


def comparison(expected, transcript):
    if not isinstance(transcript, str):
        raise SynthesisError("Recognizer did not return text")
    try:
        return {"edits": equivalence.compare(expected, transcript)["edits"], "scorable": True}
    except (ValueError, OverflowError):
        return {"edits": [], "scorable": False}


def evaluate(policy, expected, raw, render, primary_text, independent_text):
    info = audio_info(raw)
    rules = policy["verification"]
    seconds = info["frames"] / info["sample_rate"]
    ratio = verifier.duration_ratio(expected, seconds)
    quiet = verifier.silences(verifier.pcm(raw))
    reasons = []
    if render.get("token_limited") is not False:
        reasons.append("token-limit-or-unknown")
    if seconds > policy["segmentation"]["max_audio_s"]:
        reasons.append("over-cap")
    if ratio < rules["min_duration_ratio"]:
        reasons.append("duration-short")
    if ratio > rules["max_duration_ratio"]:
        reasons.append("duration-long")
    if (quiet["leading_s"] > verifier.MAX_LEADING_SILENCE_S or
            max(quiet["internal_s"], quiet["trailing_s"]) > rules["max_silence_s"]):
        reasons.append("silence")
    first, second = comparison(expected, primary_text), comparison(expected, independent_text)
    def signature(edit):
        return tuple(edit.get(k) for k in ("kind", "start", "end", "expected", "heard"))
    shared = sorted({signature(e) for e in first["edits"] if e["kind"] != "variant"} &
                    {signature(e) for e in second["edits"] if e["kind"] != "variant"}, key=repr)
    match = all(r["scorable"] and not r["edits"] for r in (first, second))
    return {"candidate": not reasons and match, "physical_reasons": reasons,
            "primary": first, "independent": second, "shared_defects": [list(x) for x in shared],
            "audio": info, "acceptance_authorized": False}


def identity(manifest, primary, independent, renderer_identity):
    if (not isinstance(primary, dict) or not isinstance(independent, dict)
            or primary.get("engine") == independent.get("engine")
            or primary.get("model_sha256") == independent.get("model_sha256")
            or not all(is_digest(x.get("model_sha256")) for x in (primary, independent))
            or primary.get("source_conditioning") is not False
            or independent.get("source_conditioning") is not False):
        raise SynthesisError("Two distinct unconditioned recognizers are required")
    directory = Path(__file__).resolve().parent
    names = ("narrator_recovery_trial.py", "narrator_recovery_plan.py", "narrator_acoustic_evidence.py",
             "narrator_equivalence.py", "narrator_equivalence_v3.py", "narrator_lexicon.py",
             "narrator_verifier.py", "narrator_lab_text.py", "narrator_fidelity.py",
             "narrator_presentation.py", "narrator_presentation_v5_candidate.py",
             "narrator_segmentation.py", "narrator_linguistic_resources.py")
    return seal({"schema": SCHEMA, "target": TARGET, "recovery_sha256": manifest["recovery_sha256"],
                 "parent_job_id": manifest["parent_job_id"], "plan_sha256": manifest["parent_plan_sha256"],
                 "primary": primary, "independent": independent, "renderer": renderer_identity,
                 "implementation": {name: sha((directory / name).read_bytes()) for name in names},
                 "max_retries_per_piece": MAX_RETRIES, "acceptance_authorized": False}, "trial_id")


def retained(directory, job, segment, row, piece):
    layout = row["layout"]
    if row["state"] == "parent-accepted":
        choices = [row["pieces"][piece]["attempt"]]
    else:
        choices = [a["attempt"] for a in row["pieces"][piece]["attempts"]]
    for attempt in choices:
        found = jobs.read_attempt(directory, job, segment, layout, piece, attempt)
        if found is None:
            raise SynthesisError("Recovery attempt missing")
        record, raw = found
        source = recovery.ref(record, raw)
        if row["state"] == "parent-accepted":
            if source["record_sha256"] != row["pieces"][piece]["record_sha256"]:
                raise SynthesisError("Inherited checkpoint attempt changed")
        elif source != next(a for a in row["pieces"][piece]["attempts"] if a["attempt"] == attempt):
            raise SynthesisError("Retained review attempt changed")
        yield source, raw, record["render"]


def receipt(path, trial, origin, expected, raw, render, primary, independent, policy):
    marker = path.with_name(path.name + ".json")
    audio = path.with_name(path.name + ".wav")
    ensure_regular_destination(marker)
    ensure_regular_destination(audio)
    if marker.exists():
        value = read_object(marker, MAX_RECEIPT)
        if (sealed(value, "receipt_sha256") != value or value.get("schema") != RECEIPT
                or value.get("trial_id") != trial["trial_id"] or value.get("origin") != origin
                or value.get("expected_sha256") != sha(expected.encode("utf-8"))
                or value.get("render") != render
                or value.get("evaluation") != evaluate(policy, expected, raw, render,
                                                       value["primary_text"], value["independent_text"])):
            raise SynthesisError("Saved recovery receipt differs from its inputs")
        if value["evaluation"]["candidate"] and sha(bounded_audio(audio)) != sha(raw):
            raise SynthesisError("Saved candidate audio changed")
        return value
    primary_text = primary.transcribe(raw)["transcript"]
    independent_text = independent.transcribe(raw)["transcript"]
    evaluation = evaluate(policy, expected, raw, render, primary_text, independent_text)
    value = seal({"schema": RECEIPT, "trial_id": trial["trial_id"], "origin": origin,
                  "expected_sha256": sha(expected.encode("utf-8")), "render": render,
                  "primary_text": primary_text, "independent_text": independent_text,
                  "evaluation": evaluation, "acceptance_authorized": False}, "receipt_sha256")
    if evaluation["candidate"]:
        atomic_bytes(audio, raw)
    atomic_bytes(marker, canonical(value))
    return value


def chosen(path, value):
    return {"receipt": path.with_name(path.name + ".json").name, "audio": path.with_name(path.name + ".wav").name,
            "receipt_sha256": value["receipt_sha256"], "audio_sha256": value["evaluation"]["audio"]["audio_sha256"],
            "origin": value["origin"]}


def retryable(value):
    evidence = value["evaluation"]
    physical = set(evidence["physical_reasons"])
    if physical & {"over-cap", "token-limit-or-unknown", "duration-long"}:
        return False
    return bool(evidence["shared_defects"] or physical & {"duration-short", "silence"})


def run(directory, plan, manifest, workspace, primary, independent, *, renderer=None,
        renderer_identity=None, max_new=0, preview=False):
    if type(max_new) is not int or not 0 <= max_new <= 512 or (max_new and renderer is None):
        raise SynthesisError("Invalid trial render budget")
    if (renderer is None) != (renderer_identity is None):
        raise SynthesisError("Renderer identity required")
    directory, workspace = Path(directory), Path(workspace)
    if workspace.is_symlink() or workspace.resolve().is_relative_to(directory.parent.resolve()):
        raise SynthesisError("Use a separate recovery workspace outside the parent job store")
    recovery.checked_recovery(manifest)
    controls = len({r["segment_index"] for r in manifest["acoustic_requests"] if r["role"] == "accepted-control"})
    if recovery.build(directory, plan, control_count=controls) != manifest:
        raise SynthesisError("Recovery manifest no longer matches the parent or implementation")
    before = recovery.snapshot(directory)
    job = jobs.sealed_job(read_object(directory / "job.json", 16384), directory.name)
    policy = jobs.read_policy(directory, job)
    trial = identity(manifest, primary.identity, independent.identity, renderer_identity)
    target = workspace / trial["trial_id"]
    if target.is_symlink():
        raise SynthesisError("Invalid recovery workspace")
    rendered = 0
    results = []
    with job_lock(target):
        write_once(target / "trial.json", trial)
        for segment, row in zip(plan["segments"], manifest["segments"]):
            index = segment["index"]
            status = {"segment_index": index, "section_index": segment["section_index"],
                      "parent_state": row["state"], "pieces": [], "acceptance_authorized": False}
            if row["state"] == "parent-pending":
                status["state"] = "hold-pending-layout"
                results.append(status)
                continue
            projections = row["presentation_projections"] if row["state"] == "parent-accepted" else row["pieces"]
            for piece, projected in enumerate(projections):
                prefix = f"{index:06d}.p{piece:02d}"
                result = {"piece": piece, "state": "hold", "selected": None}
                if projected["presentation_changed"] is not False or projected["risks"]:
                    result["state"] = "hold-presentation"
                    status["pieces"].append(result)
                    continue
                expected = projected["original_spoken"]
                history = []
                for source, raw, render in retained(directory, job, segment, row, piece):
                    origin = {"kind": "parent-attempt", "parent_job_id": job["job_id"], **source}
                    path = target / (prefix + f".parent{source['attempt']:02d}")
                    value = receipt(path, trial, origin, expected, raw, render, primary, independent, policy)
                    history.append(value)
                    if value["evaluation"]["candidate"]:
                        result.update(state="retained-candidate", selected=chosen(path, value))
                        break
                if result["selected"] is None and row["state"] == "parent-review" and renderer is not None:
                    span = row["layout"]["pieces"][piece]
                    retained_count = len(row["pieces"][piece]["attempts"])
                    for slot in range(MAX_RETRIES):
                        path = target / (prefix + f".retry{slot:02d}")
                        reservation = target / (prefix + f".retry{slot:02d}.reserved.json")
                        ensure_regular_destination(reservation)
                        offset = retained_count + slot
                        route = policies.route(policy, span["content_class"], offset, policies.MAX_REGENERATION_ROUNDS)
                        if route is None:
                            break
                        origin = {"kind": "trial-render", "route": route, "segment_index": index,
                                  "piece": piece, "slot": slot}
                        reserved = {"trial_id": trial["trial_id"], "origin": origin}
                        raw_path = target / (prefix + f".retry{slot:02d}.render.wav")
                        render_path = target / (prefix + f".retry{slot:02d}.render.json")
                        if reservation.exists():
                            if read_object(reservation, MAX_RECEIPT) != reserved:
                                raise SynthesisError("Retry reservation identity changed")
                            if not render_path.exists():
                                continue
                            saved = read_object(render_path, MAX_RECEIPT)
                            raw = bounded_audio(raw_path)
                            if saved.get("audio_sha256") != sha(raw) or saved.get("origin") != origin:
                                raise SynthesisError("Retained trial render changed")
                            render = saved["render"]
                        else:
                            if rendered >= max_new or not history or not retryable(history[-1]):
                                break
                            write_once(reservation, reserved)
                            rendered += 1
                            try:
                                raw, render = renderer.attempt(expected, route)
                                audio_info(raw)
                            finally:
                                renderer.release()
                            ensure_regular_destination(raw_path)
                            atomic_bytes(raw_path, raw)
                            write_once(render_path, {"origin": origin, "audio_sha256": sha(raw), "render": render})
                        value = receipt(path, trial, origin, expected, raw, render, primary, independent, policy)
                        history.append(value)
                        if value["evaluation"]["candidate"]:
                            result.update(state="rendered-candidate", selected=chosen(path, value))
                            break
                if result["selected"] is None and result["state"] == "hold":
                    result["state"] = ("hold-parent-accepted" if row["state"] == "parent-accepted"
                                       else "hold-resegment" if history and any(
                                           "over-cap" in x["evaluation"]["physical_reasons"] or
                                           "token-limit-or-unknown" in x["evaluation"]["physical_reasons"] for x in history)
                                       else "hold-unresolved")
                status["pieces"].append(result)
            status["state"] = ("candidate-complete" if status["pieces"] and all(
                p["selected"] is not None for p in status["pieces"]) else "hold")
            results.append(status)
        primary.finish()
        independent.finish()
        if before != recovery.snapshot(directory):
            raise SynthesisError("Parent changed during trial")
        report = seal({"trial": trial, "segments": results, "counts": dict(Counter(r["state"] for r in results)),
                       "complete": all(r["state"] == "candidate-complete" for r in results),
                       "acceptance_authorized": False}, "report_sha256")
        if preview and report["complete"]:
            assemble_preview(target, plan, report)
        ensure_regular_destination(target / "status.json")
        atomic_bytes(target / "status.json", canonical(report))
    return target, report


def assemble_preview(target, plan, report):
    from .workbench.audiobook import assemble_checkpoint_program

    def load(index):
        row = report["segments"][index]
        parts = []
        for piece in row["pieces"]:
            selected = piece["selected"]
            value = read_object(target / selected["receipt"], MAX_RECEIPT)
            raw = bounded_audio(target / selected["audio"])
            if (sealed(value, "receipt_sha256") != value or value["receipt_sha256"] != selected["receipt_sha256"]
                    or sha(raw) != selected["audio_sha256"] or not value["evaluation"]["candidate"]):
                raise SynthesisError("Trial preview candidate changed")
            parts.append(raw)
        return join_wavs(parts)[0]
    output = target / "EXPERIMENTAL-program.wav"
    ensure_regular_destination(output)
    chapters, seconds = assemble_checkpoint_program(plan["segments"], load, output, {})
    import hashlib
    digest = hashlib.sha256()
    with output.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    ensure_regular_destination(target / "EXPERIMENTAL-program.json")
    atomic_bytes(target / "EXPERIMENTAL-program.json", canonical(
        {"report_sha256": report["report_sha256"], "audio_sha256": digest.hexdigest(),
         "chapters": chapters, "seconds": seconds, "acceptance_authorized": False}))


def verifier_command(path):
    """The configured verifier interpreter as an absolute path, without following symlinks.

    A virtual environment's python is a symlink to the base interpreter; resolving it would leave the environment
    and its verifier packages behind (FR.4B)."""
    return str(Path(path).absolute())


class PrimaryProbe:
    def __init__(self, client, scratch):
        self.client, self.scratch = client, scratch
        self.identity = {**client.identity, "source_conditioning": False}

    def transcribe(self, raw):
        atomic_bytes(self.scratch, raw)
        return {"transcript": self.client.transcribe(self.scratch)}

    def finish(self):
        self.client.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("job", "plan", "recovery", "workspace", "verifier-python", "vosk-model"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--vosk-model-sha256", required=True)
    parser.add_argument("--max-new", type=int, default=0)
    for name in ("model", "profile", "reference-audio", "reference-text"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--accept-research-license", action="store_true")
    args = parser.parse_args(argv)
    if not args.accept_research_license:
        parser.error("Explicit research license acknowledgement required")
    from . import narrator_mlx, narrator_mlx_runtime
    from .narrator_breeze import model_identity
    from .narrator_reference import verify_reference
    narrator_mlx.require_platform()
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    job = jobs.sealed_job(read_object(args.job / "job.json", 16384), args.job.name)
    policy = jobs.read_policy(args.job, job)
    saved_contract = jobs.read_contract(args.job, job)
    plan = read_object(args.plan, recovery.MAX_PLAN_BYTES)
    manifest = recovery.checked_recovery(read_object(args.recovery, recovery.MAX_PLAN_BYTES))
    if any((args.model, args.profile, args.reference_audio, args.reference_text)) and not all(
            (args.model, args.profile, args.reference_audio, args.reference_text)):
        parser.error("Rendering requires all model and B1 reference inputs")
    if args.max_new and not args.model:
        parser.error("Rendering requires model and B1 reference inputs")
    secondary = acoustic.VoskProbe(args.vosk_model, args.vosk_model_sha256)
    client = verifier.VerifierClient(verifier_command(args.verifier_python), policy["verification"]["model"],
                                     Path(__file__).resolve().parents[1])
    renderer = renderer_identity = None
    try:
        with tempfile.TemporaryDirectory(prefix="fitbaus-recovery-trial-") as temporary:
            primary = PrimaryProbe(client, Path(temporary) / "verify.wav")
            if args.model:
                model = narrator_mlx.checked_model(args.model)
                digest = model_identity(model)
                profile = verify_reference(args.profile, args.reference_audio, args.reference_text)
                if sha(canonical(profile)) != job["reference_profile_sha256"]:
                    raise SynthesisError("Original voice profile required")
                if digest != saved_contract["synthesis"]["model_sha256"]:
                    raise SynthesisError("Original model required")
                current = contracts.contract(digest, client.identity, schema=saved_contract["schema"])
                if contracts.changes(saved_contract, current):
                    raise SynthesisError("Original synthesis and verifier contract required for trial renders")
                renderer = narrator_mlx_runtime.PolicyRenderer(model, args.reference_audio,
                    args.reference_text.read_text(encoding="utf-8").strip(), policy)
                renderer_identity = {"contract_sha256": contracts.identity(current),
                                     "reference_profile_sha256": job["reference_profile_sha256"],
                                     "model_sha256": digest}
            target, report = run(args.job, plan, manifest, args.workspace, primary, secondary,
                                 renderer=renderer, renderer_identity=renderer_identity,
                                 max_new=args.max_new, preview=args.preview)
            print(str(target), report["counts"], "experimental candidate completion:", report["complete"])
    finally:
        client.close()
        if renderer is not None:
            renderer.release()
    return 0


if __name__ == "__main__":
    from .gpu_ownership import launch
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        raise SystemExit(main())
    raise SystemExit(launch("narrator", ["mlx-recovery-trial", *sys.argv[1:]]))
