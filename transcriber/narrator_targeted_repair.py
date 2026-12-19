"""Bounded source-preserving repair candidates from repeated retained evidence.

No parent writes, new production policy, additional ASR models or automatic acceptance.
"""
import argparse
from collections import Counter
import os
from pathlib import Path
import re
import sys
import tempfile

from . import narrator_completion as completion, narrator_contract as contracts
from . import narrator_jobs as jobs, narrator_literary_repair as repair
from . import narrator_policy as policies, narrator_presentation as presentation
from . import narrator_recovery_plan as recovery, narrator_verifier as verifier
from . import narrator_equivalence_v3 as equivalence, narrator_edges
from .narrator_content import STOCK_PHRASES
from .narrator_qualification import canonical, sha
from .narrator_synthesis import (SynthesisError, atomic_bytes, audio_info, bounded_audio, job_lock,
                                 read_object, seal, ensure_regular_destination)

SCHEMA = "fitbaus.narrator-targeted-repair-plan/v1"
RUN = "fitbaus.narrator-targeted-repair-run/v1"
MAX_TASKS = 32
MAX_ATTEMPTS = 2
MAX_NEW = 16
MAX_RECORD = 2 * 1024 * 1024


def words(text):
    return tuple(re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)*", text.casefold().replace("’", "'")))


def contains(sequence, part):
    return bool(part) and any(sequence[i:i+len(part)] == part for i in range(len(sequence)-len(part)+1))


def repeated(history, predicate):
    """Every saved take must be rejected, and at least two takes must show the same specific finding, each in both
    readings where a second reading exists. One take garbling the same spot differently does not cancel the finding."""
    if len(history) < 2 or any(record["outcome"] != "rejected" for record, _ in history):
        return False

    def shows(record):
        evidence = record["verification"].get("checks", {}).get("content") or {}
        second = evidence.get("second")
        return (any(predicate(e) for e in evidence.get("differences") or [])
                and (second is None or any(predicate(e) for e in second.get("differences", []))))
    return sum(shows(record) for record, _ in history) >= 2


def proposed_task(segment, row, piece, policy, history):
    span = row["layout"]["pieces"][piece]
    start, end = span["start"], span["end"]
    name = policy["presentation"]["name"]
    if span["content_class"] != "prose" or name in presentation.NOTES_PRESENTATIONS:
        return None
    source = segment["text"][start:end]
    brackets = [words(m.group(1)) for m in repair.BRACKETS.finditer(source)
                if repair.literary(m.group(1))]
    missing_brackets = any(repeated(history, lambda e: e["kind"] == "missing"
                                    and contains(words(e["expected"]), part)) for part in brackets)
    spoken_quote = repeated(history, lambda e: e["kind"] == "extra"
                            and words(e["heard"]) in (("quote",), ("unquote",), ("end", "quote")))
    if missing_brackets or spoken_quote:
        projection = repair.propose(segment, start, end, name, brackets=missing_brackets, quotes=spoken_quote)
        if projection["repair_edits"]:
            return {"kind": "literary-delimiters", "pieces": [piece], "projections": [projection]}
    if repair.START_I.match(source) and repeated(history, lambda e: e["kind"] == "missing"
                                                and e["start"] == 0 and words(e["expected"]) == ("i",)):
        suggestion = repair.opening_boundary(segment, row["layout"], piece, policy)
        if suggestion is not None:
            return {"kind": "opening-boundary", "pieces": suggestion["replaced_pieces"],
                    "projections": suggestion["projections"]}
    return None


def make_plan(directory, plan):
    directory = Path(directory)
    before = recovery.snapshot(directory)
    job, policy, _ = completion.parent(directory, plan)
    if policy["verification"]["name"] != "risk-v3":
        raise SynthesisError("Targeted repair requires risk-v3 evidence")
    template = completion.template(directory, plan)
    tasks, held = [], []
    projected_spans = 0
    for row in template["reviews"]:
        segment = plan["segments"][row["segment_index"]]
        used = set()
        for piece in row["pieces"]:
            if piece["choice"] is not None:
                continue
            index = piece["piece"]
            if index in used:
                continue
            history = jobs.piece_attempts(directory, job, segment, row["layout"], index, jobs.MAX_ATTEMPT_FILES)
            task = proposed_task(segment, row, index, policy, history)
            if (task is None or used.intersection(task["pieces"])
                    or projected_spans + len(task["projections"]) > MAX_TASKS):
                held.append({"segment_index": segment["index"], "piece": index,
                             "reason": "no-supported-repair-or-budget"})
                continue
            inputs = [a for i in task["pieces"] for a in row["pieces"][i]["attempts"]]
            consumed = {a["attempt"] for a in inputs}
            routes = []
            for slot in range(MAX_ATTEMPTS):
                attempt = max(consumed, default=-1) + 1 + slot
                route = policies.route(policy, "prose", attempt, policies.MAX_REGENERATION_ROUNDS)
                if route is not None:
                    routes.append(route)
            if not routes:
                held.append({"segment_index": segment["index"], "piece": index, "reason": "route-budget-exhausted"})
                continue
            used.update(task["pieces"])
            projected_spans += len(task["projections"])
            held = [h for h in held if h["segment_index"] != segment["index"] or h["piece"] not in used]
            tasks.append(seal({**task, "segment_index": segment["index"], "review_sha256": row["review_sha256"],
                               "input_attempts": inputs, "routes": routes}, "task_sha256"))
    if before != recovery.snapshot(directory):
        raise SynthesisError("Parent changed during repair planning")
    return seal({"schema": SCHEMA, "parent_job_id": job["job_id"], "plan_sha256": plan["plan_sha256"],
                 "template_sha256": sha(canonical(template)), "tasks": tasks, "held": held,
                 "acceptance_authorized": False}, "repair_plan_sha256")


def evaluate(policy, expected, raw, render, first, padded):
    info = audio_info(raw)
    duration = info["frames"] / info["sample_rate"]
    rules = policy["verification"]
    quiet = verifier.silences(verifier.pcm(raw))
    ratio = verifier.duration_ratio(expected, duration)
    physical = []
    if render.get("token_limited") is not False:
        physical.append("token-limit-or-unknown")
    if duration > policy["segmentation"]["max_audio_s"]:
        physical.append("over-cap")
    if not rules["min_duration_ratio"] <= ratio <= rules["max_duration_ratio"]:
        physical.append("duration")
    if (quiet["leading_s"] > verifier.MAX_LEADING_SILENCE_S
            or max(quiet["internal_s"], quiet["trailing_s"]) > rules["max_silence_s"]):
        physical.append("silence")
    try:
        readings, set_aside = zip(*(reportable(expected, text) for text in (first, padded)))
        readings, set_aside = list(readings), list(set_aside)
    except (ValueError, OverflowError):
        readings = set_aside = None
    return {"audio": info, "physical_reasons": physical, "readings": readings, "set_aside": set_aside,
            "candidate": not physical and readings == [[], []],
            "acceptance_authorized": False}


def reportable(expected, text):
    """(edits that could be defects, edits set aside) under the production content rule: spelling or name variants
    and a closing stock phrase ("Thank you") are recogniser artefacts, not narration defects."""
    result = equivalence.compare(expected, text)
    found, aside = [], []
    for row in result["edits"]:
        stock = (row["kind"] == "extra" and row["start"] == result["reference_units"]
                 and "".join(c for c in row["heard"].lower() if c.isalpha()) in STOCK_PHRASES)
        (aside if row["kind"] == "variant" or stock else found).append(row)
    return found, aside


def write_once(path, value):
    ensure_regular_destination(path)
    if path.exists():
        if read_object(path, completion.MAX) != value:
            raise SynthesisError("Saved repair identity changed")
    else:
        atomic_bytes(path, canonical(value))


def run(directory, plan, repair_plan, workspace, renderer, probe, runtime, *, max_new=MAX_NEW):
    directory, workspace = Path(directory), Path(workspace)
    if type(max_new) is not int or not 0 <= max_new <= MAX_NEW:
        raise SynthesisError("Invalid targeted repair invocation budget")
    if (workspace.is_symlink() or workspace.resolve().is_relative_to(directory.parent.parent.resolve())
            or workspace.resolve().is_relative_to(Path(__file__).resolve().parents[1])):
        raise SynthesisError("Use a separate private repair workspace")
    before = recovery.snapshot(directory)
    job, policy, contract = completion.parent(directory, plan)
    if repair_plan != make_plan(directory, plan):
        raise SynthesisError("Repair plan no longer matches retained evidence")
    identity = seal({"schema": RUN, "repair_plan_sha256": repair_plan["repair_plan_sha256"],
                     "parent_job_id": job["job_id"], "runtime": runtime,
                     "implementation": {p.name: sha(p.read_bytes()) for p in (
                         Path(__file__), Path(repair.__file__), Path(equivalence.__file__))},
                     "acceptance_authorized": False}, "run_id")
    target = workspace / identity["run_id"]
    results, rendered = [], 0
    with job_lock(target):
        write_once(target / "run.json", identity)
        assets = target / "assets"
        if assets.is_symlink():
            raise SynthesisError("Invalid repair asset directory")
        assets.mkdir(exist_ok=True)
        for task in repair_plan["tasks"]:
            chosen = []
            for part, projection in enumerate(task["projections"]):
                expected = projection["spoken"]
                selected = None
                for slot, route in enumerate(task["routes"]):
                    stem = task["task_sha256"] + f".p{part:02d}.a{slot:02d}"
                    reserved, wav_path, render_path, result_path = (
                        target / (stem + suffix) for suffix in (".reserved.json", ".wav", ".render.json", ".result.json"))
                    for path in (reserved, wav_path, render_path, result_path):
                        ensure_regular_destination(path)
                    reservation = {"run_id": identity["run_id"], "task_sha256": task["task_sha256"],
                                   "part": part, "route": route, "projection_sha256": projection["repair_sha256"]}
                    if reserved.exists():
                        if read_object(reserved, MAX_RECORD) != reservation:
                            raise SynthesisError("Retry reservation changed")
                        if not render_path.exists():
                            if result_path.exists():
                                raise SynthesisError("Repair result without a committed render")
                            continue
                        saved = read_object(render_path, MAX_RECORD)
                        raw = bounded_audio(wav_path)
                        if saved.get("reservation") != reservation or saved.get("audio") != audio_info(raw):
                            raise SynthesisError("Saved repair render changed")
                        render = saved["render"]
                    else:
                        if render_path.exists() or result_path.exists() or wav_path.exists():
                            raise SynthesisError("Unreserved repair output")
                        if rendered >= max_new:
                            break
                        write_once(reserved, reservation)
                        rendered += 1
                        try:
                            raw, render = renderer.attempt(expected, route)
                            info = audio_info(raw)
                        finally:
                            renderer.release()
                        atomic_bytes(wav_path, raw)
                        write_once(render_path, {"reservation": reservation, "audio": info, "render": render})
                    if result_path.exists():
                        record = read_object(result_path, MAX_RECORD)
                        first, padded = record["first"], record["padded"]
                    else:
                        first = probe(raw)
                        padded = probe(narrator_edges.corroboration_probe(raw, None,
                            policy["verification"]["content"]["context_s"], policy["verification"]["content"]["pad_s"]))
                    evaluation = evaluate(policy, expected, raw, render, first, padded)
                    value = seal({"reservation": reservation, "audio_sha256": sha(raw), "render": render,
                                  "first": first, "padded": padded, "evaluation": evaluation},
                                 "receipt_sha256")
                    write_once(result_path, value)
                    if evaluation["candidate"]:
                        asset = assets / (sha(raw) + ".wav")
                        ensure_regular_destination(asset)
                        if asset.exists():
                            if bounded_audio(asset) != raw:
                                raise SynthesisError("Repair asset changed")
                        else:
                            atomic_bytes(asset, raw)
                        selected = {"projection": projection, "audio_sha256": sha(raw),
                                    "basis": "external-evidence",
                                    "note": "Exact two-reading repair candidate; same recognizer, not listening or production verification.",
                                    "render_evidence": {"run_id": identity["run_id"], "receipt": value}}
                        break
                if selected is None:
                    break
                chosen.append(selected)
            results.append({"task_sha256": task["task_sha256"], "segment_index": task["segment_index"],
                            "pieces": task["pieces"], "state": "candidate" if len(chosen) == len(task["projections"]) else "hold",
                            "replacement_candidates": chosen if len(chosen) == len(task["projections"]) else [],
                            "acceptance_authorized": False})
        if before != recovery.snapshot(directory):
            raise SynthesisError("Parent changed during targeted repair")
        report = seal({"run": identity, "tasks": results, "counts": dict(Counter(r["state"] for r in results)),
                       "acceptance_authorized": False}, "report_sha256")
        ensure_regular_destination(target / "report.json")
        atomic_bytes(target / "report.json", canonical(report))
    return target, report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("plan")
    r = sub.add_parser("run")
    for command in (p, r):
        command.add_argument("--job", type=Path, required=True)
        command.add_argument("--plan", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    for name in ("repair-plan", "workspace", "model", "profile", "reference-audio", "reference-text", "verifier-python"):
        r.add_argument("--"+name, type=Path, required=True)
    r.add_argument("--max-new", type=int, default=MAX_NEW)
    r.add_argument("--accept-research-license", action="store_true")
    args = parser.parse_args(argv)
    plan = read_object(args.plan, completion.MAX)
    if args.action == "plan":
        recovery.write_new(args.out, make_plan(args.job, plan), args.job)
        return 0
    if not args.accept_research_license:
        parser.error("Explicit research license acknowledgement required")
    from . import narrator_mlx, narrator_mlx_runtime
    from .narrator_breeze import model_identity
    from .narrator_reference import verify_reference, bounded_read, MAX_PROFILE_BYTES, MAX_WAV_BYTES, MAX_TEXT_BYTES
    narrator_mlx.require_platform()
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    job, policy, saved = completion.parent(args.job, plan)
    repair_plan = read_object(args.repair_plan, completion.MAX)
    if repair_plan != make_plan(args.job, plan):
        raise SynthesisError("Repair plan changed")
    if not repair_plan["tasks"]:
        print("No evidence-supported targeted repairs; no inference performed.")
        return 0
    model = narrator_mlx.checked_model(args.model)
    digest = model_identity(model)
    client = verifier.VerifierClient(str(args.verifier_python.absolute()), policy["verification"]["model"],
                                     Path(__file__).resolve().parents[1])
    renderer = None
    try:
        current = contracts.contract(digest, client.identity, schema=saved["schema"])
        if contracts.changes(saved, current):
            raise SynthesisError("Original synthesis/verifier/runtime contract required")
        with tempfile.TemporaryDirectory(prefix="fitbaus-targeted-repair-") as temp:
            folder = Path(temp)
            profile, audio, text = (folder / name for name in ("profile.json", "b1.wav", "b1.txt"))
            for dest, original, limit in ((profile,args.profile,MAX_PROFILE_BYTES),
                                          (audio,args.reference_audio,MAX_WAV_BYTES),
                                          (text,args.reference_text,MAX_TEXT_BYTES)):
                dest.write_bytes(bounded_read(original, limit))
            bound = verify_reference(profile, audio, text)
            if sha(canonical(bound)) != job["reference_profile_sha256"]:
                raise SynthesisError("Original B1 voice reference required")
            renderer = narrator_mlx_runtime.PolicyRenderer(model, audio, text.read_text(encoding="utf-8").strip(), policy)
            def probe(raw):
                path = folder / "probe.wav"
                atomic_bytes(path, raw)
                return client.transcribe(path)
            runtime = {"contract_sha256": contracts.identity(current), "reference_profile_sha256": job["reference_profile_sha256"],
                       "verifier": client.identity}
            target, report = run(args.job, plan, repair_plan, args.workspace, renderer, probe, runtime, max_new=args.max_new)
            print(canonical({"job_id": job["job_id"], "run_id": target.name,
                             "report_sha256": report["report_sha256"]}).decode("ascii"), flush=True)
    finally:
        client.close()
        if renderer is not None:
            renderer.release()
    return 0


if __name__ == "__main__":
    from .gpu_ownership import launch
    if len(sys.argv) > 1 and sys.argv[1] == "run" and not any(a in ("-h", "--help") for a in sys.argv[1:]):
        raise SystemExit(launch("narrator", ["mlx-targeted-repair", *sys.argv[1:]]))
    raise SystemExit(main())
