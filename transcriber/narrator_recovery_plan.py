"""Read-only recovery planning for a completed or paused sealed narration job."""
import argparse
from collections import Counter
from pathlib import Path
import re

from . import narrator_jobs as jobs, narrator_presentation as presentation
from . import narrator_presentation_v5_candidate as candidate, narrator_repair_routing as routing
from .narrator_linguistic_resources import Catalog, ROOT
from .narrator_qualification import canonical, is_digest, sha
from .narrator_synthesis import (MAX_SEGMENTS, SynthesisError, read_object, seal, audio_info)

SCHEMA = "fitbaus.narrator-recovery-plan/v1"
TARGET = "spoken-v5-candidate-v1+risk-v3c"
MAX_PLAN_BYTES = 128 * 1024 * 1024


def checked_plan(plan, job):
    if not isinstance(plan, dict) or not isinstance(plan.get("segments"), list):
        raise SynthesisError("Invalid parent plan")
    if (plan.get("plan_sha256") != job["plan_sha256"]
            or seal({k: v for k, v in plan.items() if k != "plan_sha256"}, "plan_sha256") != plan
            or plan.get("segment_count") != job["segment_count"]
            or len(plan["segments"]) != job["segment_count"]
            or not 1 <= len(plan["segments"]) <= MAX_SEGMENTS):
        raise SynthesisError("Parent plan identity mismatch")
    for index, segment in enumerate(plan["segments"]):
        if (not isinstance(segment, dict) or type(segment.get("index")) is not int
                or segment["index"] != index or not isinstance(segment.get("text"), str)
                or sha(segment["text"].encode("utf-8")) != segment.get("text_sha256")
                or type(segment.get("start_char")) is not int or type(segment.get("end_char")) is not int
                or segment["start_char"] < 0
                or segment["end_char"] - segment["start_char"] != len(segment["text"])):
            raise SynthesisError("Parent segment identity mismatch")
    return plan


def snapshot(directory):
    """Detect concurrent writes; not a replacement for reading and validating all retained evidence."""
    result = {}
    for path in sorted(directory.iterdir()):
        if path.is_symlink() or not path.is_file():
            raise SynthesisError("Unexpected non-regular file in parent job")
        stat = path.stat()
        result[path.name] = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return result


def ref(record, raw):
    return {"stem": jobs.stem(record["segment_index"], record["piece"], record["attempt"], record["layout_level"]),
            "piece": record["piece"], "attempt": record["attempt"], "layout_level": record["layout_level"],
            "record_sha256": sha(canonical(record)), "audio_sha256": sha(raw),
            "spoken_sha256": record["spoken_sha256"], "frames": record["frames"],
            "outcome": record["outcome"], "reasons": record["verification"]["reasons"]}


def projection(policy, segment, span, catalog):
    old, _ = presentation.present_piece(segment, span, policy["presentation"]["name"])
    source = segment["text"][span["start"]:span["end"]]
    if sha(old.encode("utf-8")) != span["spoken_sha256"]:
        raise SynthesisError("Original spoken representation does not match the layout")
    if segment.get("note_omissions"):
        proposed = {"spoken": None, "risks": [{"kind": "sealed-note-omissions"}]}
    else:
        try:
            proposed = candidate.propose(source, catalog,
                                         section_start=span["start"] == 0 and presentation.opens_section(segment))
        except SynthesisError:
            proposed = {"spoken": None, "risks": [{"kind": "candidate-presentation-unavailable"}]}
    proposed_text = proposed["spoken"]
    return {"start": span["start"], "end": span["end"], "source_sha256": sha(source.encode("utf-8")),
            "original_spoken": old, "candidate_spoken": proposed_text,
            "candidate_spoken_sha256": sha(proposed_text.encode("utf-8")) if proposed_text is not None else None,
            "presentation_changed": None if proposed_text is None else old != proposed_text,
            "risks": proposed["risks"]}


def inspect_piece(directory, job, policy, segment, layout, piece, catalog):
    span = layout["pieces"][piece]
    proposed = projection(policy, segment, span, catalog)
    history = jobs.piece_attempts(directory, job, segment, layout, piece, jobs.MAX_ATTEMPT_FILES)
    records = [ref(record, raw) for record, raw in history]
    reasons = sorted({reason for record in records for reason in record["reasons"]})
    action = routing.recommend(accepted=False, reasons=reasons,
                               presentation_risks=proposed["risks"], retained_candidates=len(records))
    return {"piece": piece, **proposed, "attempts": records, "recommendation": action}


def build(directory, plan, *, control_count=12):
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir() or not is_digest(directory.name):
        raise SynthesisError("Expected an exact parent job directory")
    if type(control_count) is not int or not 0 <= control_count <= 100:
        raise SynthesisError("Invalid control count")
    before = snapshot(directory)
    job = jobs.sealed_job(read_object(directory / "job.json", 16384), directory.name)
    if job["schema"] != jobs.JOB_SCHEMA_V3:
        raise SynthesisError("Recovery planning requires a contract-bound v3 job")
    checked_plan(plan, job)
    policy = jobs.read_policy(directory, job)
    contract = jobs.read_contract(directory, job)
    if policy["verification"]["name"] != "risk-v3":
        raise SynthesisError("Recovery planning currently covers risk-v3 parents only")
    catalog = Catalog()
    rows, accepted, requests = [], [], []
    for segment in plan["segments"]:
        index = segment["index"]
        checkpoint = jobs.verified_segment(directory, job, segment)
        review = jobs.review_request(directory, job, segment)
        row = {"segment_index": index, "text_sha256": segment["text_sha256"],
               "section_index": segment["section_index"], "acceptance_authorized": False}
        if checkpoint is not None:
            raw, marker = checkpoint
            row.update(state="parent-accepted", action="reverify-inherited-candidate",
                       checkpoint_sha256=sha(canonical(marker)), audio_sha256=sha(raw),
                       frames=marker["frames"], decision=marker["decision"], layout=marker["layout"],
                       pieces=marker["pieces"])
            row["presentation_projections"] = [
                {"piece": i, **projection(policy, segment, span, catalog)}
                for i, span in enumerate(marker["layout"]["pieces"])]
            row["exact_presentation_candidate"] = all(
                item["presentation_changed"] is False and not item["risks"]
                for item in row["presentation_projections"])
            accepted.append((segment, marker))
        elif review is not None:
            layout = presentation.layout_segment(segment, policy, jobs.layout_level(directory, index))
            if jobs.layout_identity(layout) != review["layout_sha256"]:
                raise SynthesisError("Review layout identity mismatch")
            pieces = [inspect_piece(directory, job, policy, segment, layout, i, catalog)
                      for i in range(len(layout["pieces"]))]
            by_hash = {a["record_sha256"]: a for p in pieces for a in p["attempts"]}
            seen, review_reasons = set(), set()
            for a in review["attempts"]:
                retained = by_hash.get(a["record_sha256"])
                if (retained is None or a["record_sha256"] in seen
                        or any(retained[k] != a[k] for k in ("piece", "attempt", "outcome"))):
                    raise SynthesisError("Review attempt identity mismatch")
                seen.add(a["record_sha256"])
                review_reasons.update(retained["reasons"])
            if not seen or sorted(review_reasons) != review["reasons"]:
                raise SynthesisError("Review reasons do not match retained records")
            row.update(state="parent-review", action="adjudicate-or-repair",
                       review_sha256=sha(canonical(review)), layout=layout, reasons=review["reasons"], pieces=pieces)
            for piece in pieces:
                for a in piece["attempts"]:
                    requests.append({**a, "segment_index": index, "role": "review",
                                     "expected_spoken": piece["original_spoken"]})
        else:
            row.update(state="parent-pending", action="synthesis-required")
        rows.append(row)

    controls = sorted(accepted, key=lambda item: sha(canonical([job["job_id"], item[0]["index"]])))
    for segment, marker in controls[:control_count]:
        for chosen in marker["pieces"]:
            piece = chosen["piece"]
            record, raw = jobs.read_attempt(directory, job, segment, marker["layout"], piece, chosen["attempt"])
            old, _ = presentation.present_piece(segment, marker["layout"]["pieces"][piece],
                                                 policy["presentation"]["name"])
            requests.append({**ref(record, raw), "segment_index": segment["index"], "role": "accepted-control",
                             "expected_spoken": old})
    if before != snapshot(directory):
        raise SynthesisError("Parent job changed while planning; retry only when idle")
    return seal({"schema": SCHEMA, "parent_job_id": job["job_id"], "parent_plan_sha256": plan["plan_sha256"],
                 "parent_policy_sha256": job["policy_sha256"], "parent_contract_sha256": job["adapter_sha256"],
                 "parent_verifier": contract["verification"]["verifier"],
                 "target_candidate": TARGET, "resource_identity": catalog.summary()["identity"],
                 "resource_manifest_sha256": sha((ROOT / "manifest.json").read_bytes()),
                 "candidate_implementation_sha256": sha(Path(candidate.__file__).read_bytes()),
                 "routing_implementation_sha256": sha(Path(routing.__file__).read_bytes()),
                 "acceptance_authorized": False, "counts": dict(Counter(r["state"] for r in rows)),
                 "segments": rows, "acoustic_requests": requests}, "recovery_sha256")


def checked_recovery(value):
    if (not isinstance(value, dict) or value.get("schema") != SCHEMA
            or value.get("acceptance_authorized") is not False
            or not is_digest(value.get("parent_job_id"))
            or seal({k: v for k, v in value.items() if k != "recovery_sha256"}, "recovery_sha256") != value):
        raise SynthesisError("Invalid recovery manifest")
    return value


def write_new(path, value, directory):
    path = Path(path)
    if path.resolve().is_relative_to(Path(directory).resolve()):
        raise SynthesisError("Recovery output must be outside the parent job")
    with path.open("xb") as stream:
        stream.write(canonical(value) + b"\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--controls", type=int, default=12)
    args = parser.parse_args()
    value = build(args.job, read_object(args.plan, MAX_PLAN_BYTES), control_count=args.controls)
    write_new(args.out, value, args.job)
    print(value["recovery_sha256"], value["counts"], "acoustic requests:", len(value["acoustic_requests"]))


if __name__ == "__main__":
    main()
