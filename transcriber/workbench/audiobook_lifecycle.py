import os
from pathlib import Path
import re
import stat

from transcriber.narrator_synthesis import (
    JOB_SCHEMA, SynthesisError, atomic_bytes, canonical, is_digest, read_object, seal, sha,
)
from .audiobook_projects import project_dir


SCHEMA = "fitbaus.narrator-production/v1"
KEYS = {"schema", "project_id", "plan_sha256", "mode", "destination_key", "recovery_job", "intent_id"}
MAX_JOBS = 512
MAX_FILES = 400000


def intent_path(config, project):
    directory = project_dir(config, project["project_id"])
    if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
           for p in (directory, directory.parent, directory.parent.parent)):
        raise SynthesisError("Invalid production workspace")
    path = directory / "production.json"
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise SynthesisError("Invalid production record")
    return path


def valid_intent(row, project):
    return (isinstance(row, dict) and set(row) == KEYS and row["schema"] == SCHEMA
            and row["project_id"] == project["project_id"]
            and row["plan_sha256"] == project["plan_sha256"]
            and row["mode"] in ("local", "api", "filesystem")
            and (row["destination_key"] is None if row["mode"] == "local" else is_digest(row["destination_key"]))
            and (row["recovery_job"] is None or is_digest(row["recovery_job"]))
            and seal({k: v for k, v in row.items() if k != "intent_id"}, "intent_id") == row)


def read_intent(config, project):
    path = intent_path(config, project)
    if not path.exists():
        return None
    row = read_object(path, 16384)
    if not valid_intent(row, project):
        raise SynthesisError("Saved production intent is invalid or changed")
    return row


def save_intent(config, project, destination, api_target, recovery_job):
    previous = read_intent(config, project)
    if previous and previous["recovery_job"]:
        if recovery_job is not None and recovery_job != previous["recovery_job"]:
            raise SynthesisError("Saved completed-chapter recovery belongs to a different job")
        recovery_job = previous["recovery_job"]
    mode = "api" if api_target is not None else "filesystem" if destination is not None else "local"
    key = sha(canonical(api_target)) if api_target is not None else destination
    row = seal({"schema": SCHEMA, "project_id": project["project_id"],
                "plan_sha256": project["plan_sha256"], "mode": mode,
                "destination_key": key, "recovery_job": recovery_job}, "intent_id")
    if not valid_intent(row, project):
        raise SynthesisError("Invalid production intent")
    if row != previous:
        atomic_bytes(intent_path(config, project), canonical(row))
    return row


def public_intent(row):
    if row is None:
        return None
    return {key: row[key] for key in ("mode", "destination_key", "recovery_job")}


def require_destination(config, project, mode, key):
    row = read_intent(config, project)
    if row is not None and row["mode"] != "local":
        if (row["mode"], row["destination_key"]) != (mode, key):
            raise SynthesisError("Delivery must continue to the approved destination; select the original library")


def checkpoint_inventory(config, projects):
    root = Path(config["work_dir"]) / "narrator-research"
    result = {}
    plans = {project["plan_sha256"]: project["segment_count"] for project in projects}
    if not root.exists() and not root.is_symlink():
        return result
    if root.is_symlink() or getattr(root, "is_junction", lambda: False)() or not root.is_dir():
        raise SynthesisError("Invalid saved checkpoint workspace")
    files_seen = 0
    with os.scandir(root) as entries:
        for index, entry in enumerate(entries):
            if index >= MAX_JOBS:
                raise SynthesisError("Saved checkpoint inventory limit reached")
            if not is_digest(entry.name):
                continue
            folder = root / entry.name
            if not entry.is_dir(follow_symlinks=False) or getattr(folder, "is_junction", lambda: False)():
                raise SynthesisError("Invalid saved checkpoint directory")
            job = read_object(folder / "job.json", 16384)
            if (not isinstance(job, dict) or job.get("schema") != JOB_SCHEMA
                    or job.get("job_id") != entry.name
                    or not is_digest(job.get("plan_sha256"))
                    or seal({k: v for k, v in job.items() if k != "job_id"}, "job_id") != job):
                raise SynthesisError("Invalid saved checkpoint identity")
            plan = job["plan_sha256"]
            if plan not in plans:
                continue
            if type(job.get("segment_count")) is not int or job["segment_count"] != plans[plan]:
                raise SynthesisError("Saved checkpoint count changed")
            markers, audio = set(), set()
            with os.scandir(folder) as children:
                for child in children:
                    files_seen += 1
                    if files_seen > MAX_FILES:
                        raise SynthesisError("Saved checkpoint inventory limit reached")
                    match = re.fullmatch(r"([0-9]{6})\.(json|wav)", child.name)
                    if not match:
                        continue
                    number = int(match.group(1))
                    info = child.stat(follow_symlinks=False)
                    if (number >= plans[plan] or not stat.S_ISREG(info.st_mode)
                            or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
                        raise SynthesisError("Invalid checkpoint storage")
                    (markers if match.group(2) == "json" else audio).add(number)
            if not markers <= audio or markers != set(range(len(markers))):
                raise SynthesisError("Saved checkpoint prefix is incomplete or discontinuous")
            if markers:
                result.setdefault(plan, []).append(len(markers))
    return result


def output_stage(book):
    if book.get("delivery") in ("invalid", "destination_changed"):
        return "needs_attention"
    api = book.get("api_delivery") or {}
    observed = (api.get("observation") or {}).get("state")
    if observed in ("not_indexed", "incomplete", "conflict", "inconclusive") and api.get("state") == "indexed":
        return "needs_attention"
    if api.get("state") == "indexed":
        return "remote_only" if book.get("local_audio") is False else "indexed"
    delivery = book.get("delivery")
    if delivery in ("transferred", "audio_only"):
        return "index_pending"
    if delivery == "uncertain":
        return "reconcile"
    if delivery in ("pending", "failed"):
        return "delivery_pending"
    return "mastered"


def annotate_collection(config, groups, projects, active=None):
    try:
        inventory = checkpoint_inventory(config, projects)
        inventory_error = False
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        inventory, inventory_error = {}, True
    for group in groups:
        for version in group["versions"]:
            project = version["project"]
            books = version["books"]
            intent, invalid = None, False
            if project:
                try:
                    intent = read_intent(config, project)
                except (OSError, ValueError, TypeError, KeyError, RecursionError):
                    invalid = True
            summary = public_intent(intent)
            for book in books:
                book["production_intent"] = summary
                if invalid:
                    book["delivery"] = "invalid"
                elif intent and intent["mode"] != "local" and book["delivery"] == "local":
                    book["delivery"] = "pending"
                book["lifecycle_stage"] = output_stage(book)
            stages = [book["lifecycle_stage"] for book in books]
            count = None
            if invalid:
                stage = "needs_attention"
            elif active and project and active["plan_sha256"] == project["plan_sha256"]:
                stage = active["stage"]
            elif stages:
                stage = next(name for name in ("needs_attention", "reconcile", "delivery_pending",
                                               "index_pending", "remote_only", "indexed", "mastered") if name in stages)
            elif inventory_error:
                stage = "needs_attention"
            elif project:
                counts = inventory.get(project["plan_sha256"], [])
                if len(counts) > 1:
                    stage = "needs_attention"
                elif counts and counts[0] == project["segment_count"]:
                    stage, count = "mastering_ready", counts[0]
                elif intent and intent["recovery_job"]:
                    stage = "recovery_ready"
                elif counts:
                    stage, count = "narration_saved", counts[0]
                else:
                    stage = "prepared"
            else:
                stage = "needs_attention"
            version["lifecycle"] = {"stage": stage, "saved_segments": count,
                                    "intent": summary}
