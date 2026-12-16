from contextlib import contextmanager
import os
from pathlib import Path
import re

from . import narrator_contract, narrator_policy, narrator_provenance
from .narrator_policy import LEGACY_ROUTE, MAX_REGENERATION_ROUNDS, checked_policy, policy_identity, policy_key
from .narrator_qualification import canonical, is_digest, sha
from .narrator_segmentation import join_wavs
from .narrator_synthesis import (
    CHECKPOINT_SCHEMA, JOB_SCHEMA, MAX_AUDIO_BYTES, SynthesisError, atomic_bytes, audio_info,
    bounded_audio, checkpoint, ensure_regular_destination, job_lock, read_object, seal,
)


JOB_SCHEMA_V2 = "fitbaus.narrator-job/v2"
JOB_SCHEMA_V3 = "fitbaus.narrator-job/v3"
VERSIONED_JOB_SCHEMAS = (JOB_SCHEMA_V2, JOB_SCHEMA_V3)
CHECKPOINT_SCHEMA_V2 = "fitbaus.narrator-segment-checkpoint/v2"
ATTEMPT_SCHEMA = "fitbaus.narrator-piece-attempt/v1"
ATTEMPT_SCHEMA_V2 = "fitbaus.narrator-piece-attempt/v2"
ATTEMPT_KEYS = frozenset({"schema", "job_id", "policy_sha256", "segment_index", "text_sha256", "layout_sha256",
                          "layout_level", "piece", "start", "end", "content_class", "spoken_sha256", "attempt",
                          "route", "precision", "seed", "audio_sha256", "frames", "render", "verification",
                          "outcome"})
REVIEW_SCHEMA = "fitbaus.narrator-segment-review/v1"
RUN_SCHEMA = "fitbaus.narrator-policy-run/v1"
V1_KEYS = {"schema", "plan_sha256", "reference_profile_sha256", "adapter_sha256", "segment_count",
           "research_only", "synthesis_qualified", "job_id"}
V2_KEYS = V1_KEYS | {"policy_sha256", "policy", "checkpoint_schema"}
V3_KEYS = V2_KEYS | {"contract_schema"}
MAX_RECORD_BYTES = 262_144
MAX_PIECES = 32
MAX_ATTEMPT_FILES = 100
DECISIONS = ("verified", "human-accepted")
OUTCOMES = ("passed", "rejected")
STORE = "narrator-research"
ATTEMPT_FILE = re.compile(r"([0-9]{6})\.l([0-9])\.p([0-9]{2})\.a([0-9]{2})\.(wav|json)")
MAX_LAYOUT_LEVEL = 9


class JobIdentityError(SynthesisError):
    pass


def sealed_job(row, job_id=None):
    if not isinstance(row, dict) or row.get("schema") not in (JOB_SCHEMA, *VERSIONED_JOB_SCHEMAS):
        raise JobIdentityError("Unknown narration job format")
    keys = {JOB_SCHEMA: V1_KEYS, JOB_SCHEMA_V2: V2_KEYS, JOB_SCHEMA_V3: V3_KEYS}[row["schema"]]
    if (set(row) != keys or (job_id is not None and row["job_id"] != job_id)
            or not all(is_digest(row[key]) for key in
                       ("job_id", "plan_sha256", "reference_profile_sha256", "adapter_sha256"))
            or type(row["segment_count"]) is not int or row["segment_count"] < 1
            or row["research_only"] is not True or row["synthesis_qualified"] is not False
            or seal({k: v for k, v in row.items() if k != "job_id"}, "job_id") != row):
        raise JobIdentityError("Narration job identity cannot be verified")
    if row["schema"] == JOB_SCHEMA_V3 and row["contract_schema"] not in narrator_contract.SCHEMAS:
        raise JobIdentityError("Narration job contract cannot be verified")
    if row["schema"] in VERSIONED_JOB_SCHEMAS and (
            not is_digest(row["policy_sha256"]) or row["checkpoint_schema"] != CHECKPOINT_SCHEMA_V2
            or not isinstance(row["policy"], str) or not row["policy"]):
        raise JobIdentityError("Narration job policy identity cannot be verified")
    return row


def job_route(job):
    sealed_job(job)
    return LEGACY_ROUTE if job["schema"] == JOB_SCHEMA else job["policy"]


def policy_job(plan, reference_profile_sha256, adapter_id, policy, contract=None):
    """A versioned job. With a synthesis runtime contract (v3), adapter_sha256 holds the contract's identity;
    without one (v2, jobs made before contracts) it holds the whole-file adapter identity."""
    if contract is not None and narrator_contract.identity(contract) != adapter_id:
        raise JobIdentityError("Narration job identity does not match its synthesis contract")
    if not all(is_digest(v) for v in (plan.get("plan_sha256"), reference_profile_sha256, adapter_id)):
        raise JobIdentityError("Versioned narration job needs content identities")
    value = {"schema": JOB_SCHEMA_V2, "plan_sha256": plan["plan_sha256"],
             "reference_profile_sha256": reference_profile_sha256, "adapter_sha256": adapter_id,
             "policy_sha256": policy_identity(policy), "policy": policy_key(policy),
             "checkpoint_schema": CHECKPOINT_SCHEMA_V2, "segment_count": plan["segment_count"],
             "research_only": True, "synthesis_qualified": False}
    if contract is not None:
        value.update(schema=JOB_SCHEMA_V3, contract_schema=contract["schema"])
    return seal(value, "job_id")


def read_contract(directory, job):
    value = read_object(directory / "contract.json", MAX_RECORD_BYTES)
    try:
        if (narrator_contract.identity(value) != job["adapter_sha256"]
                or value["schema"] != job["contract_schema"]):
            raise JobIdentityError("Saved synthesis contract changed")
    except SynthesisError:
        raise JobIdentityError("Saved synthesis contract is invalid") from None
    return value


def contract_refusal(root, job, contract):
    """Explain why a job under another contract cannot be continued, by what changed."""
    if job["schema"] != JOB_SCHEMA_V3 or contract is None:
        return None
    saved = read_contract(store(root) / job["job_id"], job)
    parts = narrator_contract.changes(saved, contract)
    outcome = narrator_contract.consequence(parts)
    if outcome == "continue":
        return None
    return f"Synthesis contract changed ({', '.join(parts)}). " + narrator_contract.MESSAGES[outcome]


def store(root):
    directory = Path(root) / STORE
    if Path(root).is_symlink() or directory.is_symlink():
        raise JobIdentityError("Narration store must not be a symlink")
    return directory


def plan_jobs(root, plan_sha256, limit=512):
    directory = store(root)
    if not directory.exists():
        return []
    jobs = []
    with os.scandir(directory) as entries:
        for index, entry in enumerate(entries):
            if index >= limit:
                raise JobIdentityError("Narration store discovery limit reached")
            if not is_digest(entry.name) or not entry.is_dir(follow_symlinks=False):
                continue
            path = directory / entry.name / "job.json"
            if not path.exists() and not path.is_symlink():
                continue
            row = read_object(path, 16384)
            if isinstance(row, dict) and row.get("plan_sha256") == plan_sha256:
                jobs.append(sealed_job(row, entry.name))
    return sorted(jobs, key=lambda row: row["job_id"])


def read_policy(directory, job):
    policy = read_object(directory / "policy.json", 65536)
    try:
        checked_policy(policy)
    except SynthesisError:
        raise JobIdentityError("Saved narration policy is invalid") from None
    if policy_identity(policy) != job["policy_sha256"] or policy_key(policy) != job["policy"]:
        raise JobIdentityError("Saved narration policy changed")
    return policy


@contextmanager
def open_policy_job(root, plan, reference_profile_sha256, adapter_id, policy, expected_job=None, contract=None):
    job = policy_job(plan, reference_profile_sha256, adapter_id, policy, contract)
    others = [row for row in plan_jobs(root, plan["plan_sha256"]) if row["job_id"] != job["job_id"]]
    refusal = next((reason for reason in (contract_refusal(root, row, contract) for row in others) if reason), None)
    if refusal:
        raise JobIdentityError(refusal + " Existing audio is retained.")
    if expected_job is not None and expected_job != job["job_id"]:
        raise JobIdentityError("Saved narration job identity changed; resume refused. "
                               "Resume it with its original model, voice, runtime and policy.")
    if others:
        raise JobIdentityError("This selection already has saved narration under "
                               f"{job_route(others[0])} ({others[0]['job_id'][:12]}); "
                               "resume it with its original settings instead of starting another.")
    directory = store(root) / job["job_id"]
    with job_lock(directory):
        job_path, policy_path = directory / "job.json", directory / "policy.json"
        contract_path = directory / "contract.json"
        for path in (job_path, policy_path, contract_path):
            ensure_regular_destination(path)
        if job_path.exists():
            if canonical(sealed_job(read_object(job_path, 16384), job["job_id"])) != canonical(job):
                raise JobIdentityError("Job identity changed")
            read_policy(directory, job)
            if contract is not None:
                read_contract(directory, job)
        else:
            if any(path.name != "job.lock" for path in directory.iterdir()):
                raise JobIdentityError("Unexpected files in uninitialized job")
            atomic_bytes(policy_path, canonical(policy))
            if contract is not None:
                atomic_bytes(contract_path, canonical(contract))
            atomic_bytes(job_path, canonical(job))
        yield directory, job


def stem(segment_index, piece=None, attempt=None, level=0):
    value = f"{segment_index:06d}"
    if piece is not None:
        value += f".l{level}.p{piece:02d}.a{attempt:02d}"
    return value


def layout_identity(layout):
    return sha(canonical(layout))


def checked_layout(segment, layout):
    pieces = layout.get("pieces") if isinstance(layout, dict) else None
    if (set(layout or ()) != {"level", "pieces"} or type(layout["level"]) is not int
            or not 0 <= layout["level"] <= MAX_LAYOUT_LEVEL
            or not isinstance(pieces, list) or not 1 <= len(pieces) <= MAX_PIECES
            or any(not isinstance(row, dict) or set(row) != {"start", "end", "content_class", "spoken_sha256"}
                   for row in pieces)):
        raise SynthesisError("Invalid piece layout")
    position = 0
    for row in pieces:
        if (type(row["start"]) is not int or type(row["end"]) is not int or row["start"] != position
                or row["end"] <= row["start"] or not is_digest(row["spoken_sha256"])
                or row["content_class"] not in ("prose", "structured")):
            raise SynthesisError("Invalid piece layout")
        position = row["end"]
    if position != len(segment["text"]):
        raise SynthesisError("Piece layout does not cover the segment exactly")
    return layout


def attempt_record(job, segment, layout, piece, route, raw, render, verification, provenance=None):
    checked_layout(segment, layout)
    if not 0 <= piece < len(layout["pieces"]) or not isinstance(route, dict) or not isinstance(render, dict):
        raise SynthesisError("Invalid attempt description")
    if (not isinstance(verification, dict) or type(verification.get("passed")) is not bool
            or not isinstance(verification.get("reasons"), list)
            or (verification["passed"] and verification["reasons"])
            or (not verification["passed"] and not verification["reasons"])):
        raise SynthesisError("Attempt needs a completed verification verdict")
    info = audio_info(raw)
    record = {"schema": ATTEMPT_SCHEMA, "job_id": job["job_id"], "policy_sha256": job["policy_sha256"],
            "segment_index": segment["index"], "text_sha256": segment["text_sha256"],
            "layout_sha256": layout_identity(layout), "layout_level": layout["level"], "piece": piece,
            **layout["pieces"][piece],
            "attempt": route["attempt"], "route": route["route"], "precision": route["precision"]["name"],
            "seed": route["seed"], "audio_sha256": info["audio_sha256"], "frames": info["frames"],
            "render": render, "verification": verification,
            "outcome": "passed" if verification["passed"] else "rejected"}
    if spoken_presentation(job) is not None and provenance is None:
        raise SynthesisError("Spoken presentation requires attempt provenance")
    if provenance is not None:
        record.update(schema=ATTEMPT_SCHEMA_V2, provenance=provenance)
        checked_provenance(record, job, segment)
    return record


def spoken_presentation(job):
    """The spoken presentation of the job's registered policy, or None for a pause-only or unregistered one."""
    from . import narrator_presentation
    policy = narrator_policy.REGISTRY.get(job["policy"])
    name = policy["presentation"]["name"] if policy else None
    return name if name in narrator_presentation.SPOKEN_PRESENTATIONS else None


def checked_provenance(record, job, segment):
    value = narrator_provenance.checked(record["provenance"], record, job)
    span = segment["text"][record["start"]:record["end"]]
    if value["input"]["source_sha256"] != sha(span.encode("utf-8")):
        raise SynthesisError("Attempt provenance disagrees with its source text")
    from . import narrator_presentation
    presentation = value["policy"].get("presentation")
    expected = spoken_presentation(job)
    if expected is not None and presentation != expected:
        raise SynthesisError("Attempt spoken-text provenance disagrees with the policy")
    if presentation in narrator_presentation.SPOKEN_PRESENTATIONS:
        spoken, edits = narrator_presentation.present_piece(segment, record, presentation)
        evidence = narrator_presentation.presentation_evidence(span, spoken, edits, presentation)
        if (record["verification"].get("presentation") != evidence
                or record["spoken_sha256"] != evidence["spoken_sha256"]):
            raise SynthesisError("Attempt spoken-text evidence differs from its source or layout")
    return value


def write_attempt(directory, record, raw):
    name = stem(record["segment_index"], record["piece"], record["attempt"], record["layout_level"])
    audio, marker = directory / (name + ".wav"), directory / (name + ".json")
    for path in (audio, marker):
        ensure_regular_destination(path)
    if marker.exists():
        raise SynthesisError("Attempt already committed")
    if sha(raw) != record["audio_sha256"]:
        raise SynthesisError("Attempt audio does not match its record")
    atomic_bytes(audio, raw)
    atomic_bytes(marker, canonical(record))
    return record


def read_attempt(directory, job, segment, layout, piece, attempt):
    name = stem(segment["index"], piece, attempt, layout["level"])
    marker = directory / (name + ".json")
    if not marker.exists() and not marker.is_symlink():
        return None
    record = read_object(marker, MAX_RECORD_BYTES)
    raw = bounded_audio(directory / (name + ".wav"))
    # Historical v1 records carry no provenance and stay valid as written; v2 records must carry it.
    versioned = isinstance(record, dict) and record.get("schema") == ATTEMPT_SCHEMA_V2
    expected_keys = ATTEMPT_KEYS | {"provenance"} if versioned else ATTEMPT_KEYS
    if (not isinstance(record, dict) or set(record) != expected_keys
            or record["schema"] not in (ATTEMPT_SCHEMA, ATTEMPT_SCHEMA_V2) or record["job_id"] != job["job_id"]
            or record["policy_sha256"] != job["policy_sha256"]
            or record["segment_index"] != segment["index"] or record["text_sha256"] != segment["text_sha256"]
            or record["layout_sha256"] != layout_identity(layout) or record["layout_level"] != layout["level"]
            or record["piece"] != piece
            or record["attempt"] != attempt
            or any(record[key] != layout["pieces"][piece][key] for key in layout["pieces"][piece])
            or record["outcome"] not in OUTCOMES or not isinstance(record["verification"], dict)
            or record["outcome"] != ("passed" if record["verification"].get("passed") is True else "rejected")
            or sha(raw) != record["audio_sha256"] or audio_info(raw)["frames"] != record["frames"]):
        raise SynthesisError("Saved attempt record is corrupt or belongs to another identity")
    if spoken_presentation(job) is not None and not versioned:
        raise SynthesisError("Spoken presentation requires attempt provenance")
    if versioned:
        checked_provenance(record, job, segment)
    return record, raw


def piece_attempts(directory, job, segment, layout, piece, limit):
    rows = []
    for attempt in range(limit):
        found = read_attempt(directory, job, segment, layout, piece, attempt)
        if found is None:
            break
        rows.append(found)
    if (directory / (stem(segment["index"], piece, len(rows) + 1, layout["level"]) + ".json")).exists():
        raise SynthesisError("Saved attempts are not contiguous")
    return rows


def checked_review(review):
    if review is None:
        return None
    if (not isinstance(review, dict) or set(review) != {"note"} or not isinstance(review["note"], str)
            or not review["note"].strip() or len(review["note"]) > 1024 or "\x00" in review["note"]):
        raise SynthesisError("Human acceptance needs a short review note")
    return review


def chosen_row(record, history):
    return {"piece": record["piece"], "attempt": record["attempt"], "route": record["route"],
            "precision": record["precision"], "seed": record["seed"],
            "record_sha256": sha(canonical(record)),
            "history": [sha(canonical(saved)) for saved, _ in history]}


def commit_marker(job, segment, layout, chosen, raw, decision, review):
    if decision not in DECISIONS or (decision == "human-accepted") != (checked_review(review) is not None):
        raise SynthesisError("Invalid acceptance decision")
    value = {"schema": CHECKPOINT_SCHEMA_V2, "job_id": job["job_id"], "policy_sha256": job["policy_sha256"],
             "segment_index": segment["index"], "text_sha256": segment["text_sha256"],
             "layout_sha256": layout_identity(layout), "layout": layout, **audio_info(raw),
             "pieces": chosen, "decision": decision, "listening_qualified": False}
    if review is not None:
        value["review"] = review
    return value


def commit_segment(directory, job, segment, layout, records, decision="verified", review=None):
    checked_layout(segment, layout)
    if len(records) != len(layout["pieces"]):
        raise SynthesisError("Every piece needs one accepted attempt")
    parts, chosen = [], []
    for piece, (record, raw) in enumerate(records):
        if record["piece"] != piece or (decision == "verified" and record["outcome"] != "passed"):
            raise SynthesisError("Only verified attempts can be committed automatically")
        history = piece_attempts(directory, job, segment, layout, piece, MAX_ATTEMPT_FILES)
        if not any(saved == record and saved_raw == raw for saved, saved_raw in history):
            raise SynthesisError("Only persisted attempts can be committed")
        parts.append(raw)
        chosen.append(chosen_row(record, history))
    joined, _ = join_wavs(parts)
    if len(joined) > MAX_AUDIO_BYTES:
        raise SynthesisError("Segment audio exceeds the checkpoint size limit")
    marker = commit_marker(job, segment, layout, chosen, joined, decision, review)
    name = stem(segment["index"])
    for suffix in (".wav", ".json"):
        ensure_regular_destination(directory / (name + suffix))
    if (directory / (name + ".json")).exists():
        raise SynthesisError("Segment already committed")
    atomic_bytes(directory / (name + ".wav"), joined)
    atomic_bytes(directory / (name + ".json"), canonical(marker))
    return marker


def mark_review(directory, job, segment, layout, attempts, reasons):
    if not reasons or not all(isinstance(r, str) and r for r in reasons):
        raise SynthesisError("A review request needs its reasons")
    value = {"schema": REVIEW_SCHEMA, "job_id": job["job_id"], "policy_sha256": job["policy_sha256"],
             "segment_index": segment["index"], "text_sha256": segment["text_sha256"],
             "layout_sha256": layout_identity(layout), "state": "needs_review", "reasons": sorted(set(reasons)),
             "attempts": [{"piece": r["piece"], "attempt": r["attempt"], "outcome": r["outcome"],
                           "record_sha256": sha(canonical(r))} for r in attempts]}
    path = directory / (stem(segment["index"]) + ".review.json")
    ensure_regular_destination(path)
    if path.exists():
        if canonical(read_object(path, MAX_RECORD_BYTES)) != canonical(value):
            raise SynthesisError("Review request conflicts with saved attempts")
        return value
    atomic_bytes(path, canonical(value))
    return value


def verified_v2(directory, job, segment):
    name = stem(segment["index"])
    marker = read_object(directory / (name + ".json"), MAX_RECORD_BYTES)
    raw = bounded_audio(directory / (name + ".wav"))
    if not isinstance(marker, dict) or marker.get("schema") != CHECKPOINT_SCHEMA_V2:
        raise JobIdentityError("Checkpoint format does not match this versioned job")
    layout = checked_layout(segment, marker.get("layout"))
    rows = marker.get("pieces")
    if (not isinstance(rows, list) or len(rows) != len(layout["pieces"])
            or any(not isinstance(row, dict) or row.get("piece") != piece or type(row.get("attempt")) is not int
                   or not 0 <= row["attempt"] < MAX_ATTEMPT_FILES for piece, row in enumerate(rows))):
        raise SynthesisError("Completed audio checkpoint is corrupt")
    records, chosen = [], []
    for row in rows:
        history = piece_attempts(directory, job, segment, layout, row["piece"], MAX_ATTEMPT_FILES)
        if not row["attempt"] < len(history):
            raise SynthesisError("Accepted attempt provenance is missing")
        records.append(history[row["attempt"]])
        chosen.append(chosen_row(history[row["attempt"]][0], history))
    expected = commit_marker(job, segment, layout, chosen,
                             join_wavs([raw_part for _, raw_part in records])[0],
                             marker.get("decision"), marker.get("review"))
    if canonical(marker) != canonical(expected) or sha(raw) != marker["audio_sha256"]:
        raise SynthesisError("Completed audio checkpoint is corrupt")
    if marker["decision"] == "verified" and any(r["outcome"] != "passed" for r, _ in records):
        raise SynthesisError("Completed audio checkpoint lacks verification")
    return raw, marker


def verified_segment(directory, job, segment):
    name = stem(segment["index"])
    marker = directory / (name + ".json")
    if not marker.exists() and not marker.is_symlink():
        return None
    if job["schema"] == JOB_SCHEMA:
        raw = bounded_audio(directory / (name + ".wav"))
        retained = read_object(marker, 16384)
        if (not isinstance(retained, dict) or retained.get("schema") != CHECKPOINT_SCHEMA
                or canonical(retained) != canonical(checkpoint(job["job_id"], segment, raw))):
            raise SynthesisError("Completed audio checkpoint is corrupt")
        return raw, retained
    return verified_v2(directory, job, segment)


def layout_level(directory, segment_index):
    pattern = re.compile(rf"{segment_index:06d}\.l([0-9])\.p[0-9]{{2}}\.a[0-9]{{2}}\.json")
    levels = [int(match.group(1)) for entry in os.scandir(directory)
              if (match := pattern.fullmatch(entry.name))]
    return max(levels, default=0)


def archived_review(directory, segment_index, round_index):
    return directory / f"{stem(segment_index)}.review.r{round_index}.json"


def regeneration_rounds(directory, segment_index):
    count = 0
    while archived_review(directory, segment_index, count).exists():
        count += 1
        if count > MAX_REGENERATION_ROUNDS:
            raise SynthesisError("Too many regeneration rounds recorded")
    if archived_review(directory, segment_index, count + 1).exists():
        raise SynthesisError("Regeneration rounds are not contiguous")
    return count


def grant_regeneration(directory, job, segment):
    if review_request(directory, job, segment) is None:
        raise SynthesisError("Only a passage awaiting review can be regenerated")
    if verified_segment(directory, job, segment) is not None:
        raise SynthesisError("This passage is already accepted")
    rounds = regeneration_rounds(directory, segment["index"])
    if rounds >= MAX_REGENERATION_ROUNDS:
        raise SynthesisError("This passage has used every regeneration round")
    target = archived_review(directory, segment["index"], rounds)
    ensure_regular_destination(target)
    os.replace(directory / (stem(segment["index"]) + ".review.json"), target)
    return rounds + 1


def review_request(directory, job, segment):
    path = directory / (stem(segment["index"]) + ".review.json")
    if not path.exists() and not path.is_symlink():
        return None
    value = read_object(path, MAX_RECORD_BYTES)
    if (not isinstance(value, dict) or value.get("schema") != REVIEW_SCHEMA
            or value.get("job_id") != job["job_id"] or value.get("policy_sha256") != job["policy_sha256"]
            or value.get("segment_index") != segment["index"]
            or value.get("text_sha256") != segment["text_sha256"]):
        raise SynthesisError("Review request belongs to another identity")
    return value


def job_state(directory, job, plan):
    sealed_job(job)
    if job["plan_sha256"] != plan["plan_sha256"] or job["segment_count"] != plan["segment_count"]:
        raise JobIdentityError("Narration job does not belong to this plan")
    accepted, review, pending = [], [], []
    frames = size = 0
    for segment in plan["segments"]:
        found = verified_segment(directory, job, segment)
        if found is not None:
            accepted.append(segment["index"])
            frames += found[1]["frames"]
            size += found[1]["audio_bytes"]
        elif job["schema"] in VERSIONED_JOB_SCHEMAS and review_request(directory, job, segment) is not None:
            review.append(segment["index"])
        else:
            pending.append(segment["index"])
    if job["schema"] == JOB_SCHEMA and accepted != list(range(len(accepted))):
        raise SynthesisError("Saved narration checkpoints are not contiguous")
    unexpected = sorted(entry.name for entry in os.scandir(directory)
                        if job["schema"] == JOB_SCHEMA and (ATTEMPT_FILE.fullmatch(entry.name)
                                                            or entry.name.endswith(".review.json")
                                                            or entry.name in ("policy.json", "contract.json")))
    if unexpected:
        raise JobIdentityError("Legacy narration job contains versioned checkpoint files")
    return {"job_id": job["job_id"], "route": job_route(job), "accepted": accepted,
            "needs_review": review, "pending": pending, "audio_frames": frames, "audio_bytes": size,
            "complete": len(accepted) == plan["segment_count"]}
