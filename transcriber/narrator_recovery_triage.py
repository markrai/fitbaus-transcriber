"""Join sealed recovery and acoustic reports into a deterministic, non-authorizing triage ledger."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from . import narrator_recovery_plan as recovery
from .narrator_acoustic_evidence import SCHEMA as EVIDENCE_SCHEMA
from .narrator_qualification import canonical, sha
from .narrator_synthesis import SynthesisError, read_object, seal

SCHEMA = "fitbaus.narrator-recovery-triage/v1"
STATUSES = ("no-edits", "variant-only", "differences", "unscorable")


def request_key(request):
    return request["segment_index"], request["piece"], request["layout_level"], request["attempt"]


def triage(manifest, evidence):
    recovery.checked_recovery(manifest)
    if (not isinstance(evidence, dict) or evidence.get("schema") != EVIDENCE_SCHEMA
            or evidence.get("parent_job_id") != manifest["parent_job_id"]
            or evidence.get("recovery_sha256") != manifest["recovery_sha256"]
            or evidence.get("acceptance_authorized") is not False
            or seal({k: v for k, v in evidence.items() if k != "evidence_sha256"}, "evidence_sha256") != evidence):
        raise SynthesisError("Acoustic evidence does not match recovery manifest")
    requests = manifest["acoustic_requests"]
    expected = {request_key(r): r for r in requests}
    if len(expected) != len(requests):
        raise SynthesisError("Duplicate recovery request")
    found = {}
    for row in evidence["rows"]:
        key = request_key(row["request"])
        if (key in found or expected.get(key) != row["request"]
                or row["comparison"] not in STATUSES or row.get("acceptance_authorized") is not False):
            raise SynthesisError("Invalid or duplicate acoustic evidence row")
        found[key] = row
    if (evidence["total_requests"] != len(expected) or evidence["processed_requests"] != len(found)
            or evidence["complete"] is not (len(found) == len(expected))):
        raise SynthesisError("Acoustic evidence completeness disagrees with rows")

    control_counts = Counter()
    per_piece = defaultdict(list)
    for key, request in sorted(expected.items()):
        row = found.get(key)
        status = row["comparison"] if row else "not-probed"
        if request["role"] == "accepted-control":
            control_counts[status] += 1
        elif request["role"] == "review":
            per_piece[key[:2]].append({"stem": request["stem"], "record_sha256": request["record_sha256"],
                                      "audio_sha256": request["audio_sha256"], "comparison": status})
        else:
            raise SynthesisError("Unknown acoustic request role")

    segments = []
    for segment in manifest["segments"]:
        index = segment["segment_index"]
        state = segment["state"]
        row = {"segment_index": index, "state": state, "acceptance_authorized": False}
        if state == "parent-accepted":
            row["action"] = ("reverify-exact-presentation-candidate" if segment["exact_presentation_candidate"]
                             else "assess-presentation-change")
        elif state == "parent-pending":
            row["action"] = "synthesis-required"
        elif state == "parent-review":
            pieces = []
            for piece in segment["pieces"]:
                readings = per_piece[(index, piece["piece"])]
                matching = [r for r in readings if r["comparison"] == "no-edits"]
                if piece["presentation_changed"] is not False or piece["risks"]:
                    action = "assess-presentation-change"
                elif matching:
                    action = "target-reverification-candidate"
                elif not readings:
                    action = "no-retained-attempt"
                elif any(r["comparison"] == "not-probed" for r in readings):
                    action = "collect-remaining-evidence"
                else:
                    action = "unresolved-acoustic-disagreement"
                pieces.append({"piece": piece["piece"], "action": action,
                               "matching_attempts": matching, "readings": readings,
                               "acceptance_authorized": False})
            row["pieces"] = pieces
            row["action"] = ("target-reverification-candidates" if pieces and all(
                p["action"] == "target-reverification-candidate" for p in pieces) else "unresolved")
        else:
            raise SynthesisError("Unknown recovery segment state")
        segments.append(row)
    return seal({"schema": SCHEMA, "parent_job_id": manifest["parent_job_id"],
                 "recovery_sha256": manifest["recovery_sha256"], "evidence_sha256": evidence["evidence_sha256"],
                 "accepted_control_comparisons": dict(sorted(control_counts.items())),
                 "counts": dict(Counter(r["action"] for r in segments)),
                 "acceptance_authorized": False, "segments": segments}, "triage_sha256")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", type=Path, required=True)
    parser.add_argument("--recovery", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    manifest = read_object(args.recovery, recovery.MAX_PLAN_BYTES)
    evidence = read_object(args.evidence, recovery.MAX_PLAN_BYTES)
    result = triage(manifest, evidence)
    if args.job.name != result["parent_job_id"]:
        raise SynthesisError("Wrong parent job directory")
    recovery.write_new(args.out, result, args.job)
    print(result["triage_sha256"], result["counts"])


if __name__ == "__main__":
    main()
