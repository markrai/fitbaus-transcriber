import argparse
import json
import os
from contextlib import ExitStack
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time
from uuid import uuid4

from transcriber.narrator_synthesis import (
    MAX_JSON_BYTES, SynthesisError, atomic_bytes, canonical, is_digest,
    job_lock, read_object, seal, sha,
)
from transcriber import narrator_jobs
from .audiobook_projects import list_projects, read_record
from .audiobook_library import record_for, list_books, metadata_for, retained_record, release_proof
from . import audiobook_api_delivery as api_delivery
from .audiobook_lifecycle import read_intent

CUDA_KINDS = ("cuda-narrator-execution", "cuda-narrator-completion", "cuda-narrator-mastered")
KINDS = ("projects", "inputs", "narrator-research", "audiobooks", "local-audio") + CUDA_KINDS
MAX_DIRECTORIES = 512
MAX_FILES = 400000
TRASH = "cleanup-trash"
LOCKED_CUDA_JOURNAL = "fitbaus.narrator-cleanup/v4"


def safe_info(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
        raise SynthesisError("Linked or redirected paths cannot be deleted.")
    return info


def safe_directory(path):
    if not stat.S_ISDIR(safe_info(path).st_mode):
        raise SynthesisError("Unexpected storage directory.")
    return path


def workspace(config):
    root = Path(config["work_dir"])
    if not root.is_absolute():
        raise SynthesisError("Invalid private workspace.")
    for path in (root, *root.parents):
        safe_directory(path)
    return root


def exists(path):
    return path.exists() or path.is_symlink()


def inventory(root, kind):
    parent = root / kind
    if not exists(parent):
        return []
    safe_directory(parent)
    entries = []
    with os.scandir(parent) as scan:
        for index, entry in enumerate(scan):
            if index >= MAX_DIRECTORIES:
                raise SynthesisError("Storage inventory limit reached; deletion refused.")
            if not is_digest(entry.name):
                continue
            entries.append(safe_directory(parent / entry.name))
    return entries


def sealed_job(path):
    safe_info(path / "job.json")
    try:
        return narrator_jobs.sealed_job(read_object(path / "job.json", 16384), path.name)
    except narrator_jobs.JobIdentityError:
        raise SynthesisError("Narration job ownership cannot be verified.") from None


def cuda_root(root):
    return root.parent / "fitbaus-cuda-workbench" if root.name == "fitbaus-narrator-preview" else None


def cuda_parent(root, kind):
    directory = cuda_root(root)
    if directory is None:
        raise SynthesisError("CUDA cleanup requires the managed Workbench workspace.")
    return safe_directory(safe_directory(directory) / kind)


def sealed_metadata(path, key, schema):
    info = safe_info(path)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise SynthesisError("Invalid CUDA ownership metadata.")
    row = read_object(path, MAX_JSON_BYTES)
    if (not isinstance(row, dict) or row.get("schema") != schema or not is_digest(row.get(key))
            or seal({k: v for k, v in row.items() if k != key}, key) != row):
        raise SynthesisError("CUDA storage ownership cannot be verified.")
    return row


def checked_execution_lock(directory):
    lock = safe_info(safe_directory(directory) / "job.lock")
    if not stat.S_ISREG(lock.st_mode) or lock.st_nlink != 1 or lock.st_size != 1:
        raise SynthesisError("CUDA execution lock is invalid.")


def lock_only_execution(directory):
    checked_execution_lock(directory)
    return all(entry.name == "job.lock" for entry in directory.iterdir())


def cuda_targets(root, project, *, book=None):
    directory = cuda_root(root)
    if directory is None or not exists(directory):
        return []
    safe_directory(directory)
    plan = project["plan_sha256"]
    paths = {}
    for kind in CUDA_KINDS:
        parent = directory / kind
        if exists(parent):
            safe_directory(parent)
            path = parent / plan
            if exists(path):
                paths[kind] = safe_directory(path)
    execution = paths.get(CUDA_KINDS[0])
    if execution is not None and not exists(execution / "job.json") and lock_only_execution(execution):
        with job_lock(execution):
            if lock_only_execution(execution):
                del paths[CUDA_KINDS[0]]
    if not paths:
        return []
    project = read_record({"work_dir": str(root)}, project["project_id"])
    execution = paths.get(CUDA_KINDS[0])
    if execution is None:
        raise SynthesisError("CUDA recovery or mastering has no owning execution job.")
    job = sealed_metadata(execution / "job.json", "job_id", "fitbaus.narrator-cuda-execution-job/v1")
    checked_execution_lock(execution)
    retained_plan = sealed_metadata(execution / "plan.json", "plan_sha256", "fitbaus.narrator-plan/v2")
    source = sealed_metadata(execution / "source.json", "manifest_sha256", "fitbaus.narrator-source/v1")
    if (job.get("plan_sha256") != plan or retained_plan["plan_sha256"] != plan
            or job.get("backend") != "cuda"
            or job.get("source_manifest_sha256") != source["manifest_sha256"]
            or retained_plan.get("source_manifest_sha256") != source["manifest_sha256"]
            or retained_plan.get("source_sha256") != source.get("source_sha256")
            or source["manifest_sha256"] != project["manifest_sha256"]
            or source.get("source_sha256") != project["source_sha256"]
            or job.get("segment_count") != project["segment_count"]
            or retained_plan.get("segment_count") != project["segment_count"]):
        raise SynthesisError("CUDA execution belongs to another project.")
    overlay = paths.get(CUDA_KINDS[1])
    completion = None
    if overlay is not None:
        operations = 0
        for segment in overlay.iterdir():
            if segment.name == "completion.json":
                completion = sealed_metadata(segment, "completion_sha256", "fitbaus.cuda-completion/v1")
                if completion.get("job_id") != job["job_id"] or completion.get("plan_sha256") != plan:
                    raise SynthesisError("CUDA completion belongs to another job.")
                continue
            if (len(segment.name) != 6 or not segment.name.isascii() or not segment.name.isdecimal()
                    or int(segment.name) >= project["segment_count"]):
                raise SynthesisError("Unexpected CUDA recovery directory.")
            safe_directory(segment)
            for operation in segment.iterdir():
                operations += 1
                if operations > MAX_FILES:
                    raise SynthesisError("CUDA recovery inventory limit reached.")
                if len(operation.name) != 6 or not operation.name.isascii() or not operation.name.isdecimal():
                    raise SynthesisError("Unexpected CUDA recovery operation.")
                safe_directory(operation)
                request = sealed_metadata(operation / "request.json", "request_sha256",
                                          "fitbaus.cuda-recovery-request/v1")
                if (request.get("job_id") != job["job_id"] or request.get("segment_index") != int(segment.name)
                        or request.get("operation") != int(operation.name)):
                    raise SynthesisError("CUDA recovery belongs to another job.")
    master = paths.get(CUDA_KINDS[2])
    handoff = None
    if master is not None:
        handoff = sealed_metadata(master / "handoff.json", "handoff_sha256", "fitbaus.cuda-mastering-handoff/v1")
        if (completion is None or handoff.get("completion_sha256") != completion["completion_sha256"]
                or handoff.get("job_id") != job["job_id"] or handoff.get("plan_sha256") != plan
                or handoff.get("project_id") != project["project_id"]
                or handoff.get("source_sha256") != project["source_sha256"]):
            raise SynthesisError("CUDA master belongs to another job.")
    if book is not None:
        if handoff is None or book["job_id"] != job["job_id"] or book["book_id"] != handoff.get("book_id"):
            raise SynthesisError("CUDA published audiobook ownership conflicts.")
        receipt = sealed_metadata(root / "audiobooks" / job["job_id"] / "cuda-admission.json",
                                  "admission_sha256", "fitbaus.cuda-library-admission/v1")
        if (receipt.get("job_id") != job["job_id"] or receipt.get("book_id") != book["book_id"]
                or receipt.get("project_id") != project["project_id"] or receipt.get("plan_sha256") != plan
                or receipt.get("handoff_sha256") != handoff["handoff_sha256"]):
            raise SynthesisError("CUDA native admission ownership conflicts.")
    return [(kind, plan) for kind in CUDA_KINDS if kind in paths]


def nested_rows(directory, *, limit=MAX_FILES):
    rows = []
    stack = [safe_directory(directory)]
    while stack:
        parent = stack.pop()
        with os.scandir(parent) as entries:
            for entry in entries:
                if len(rows) >= limit:
                    raise SynthesisError("CUDA storage inventory limit reached; deletion refused.")
                path = Path(entry.path)
                info = safe_info(path)
                name = path.relative_to(directory).as_posix()
                if stat.S_ISDIR(info.st_mode):
                    rows.append([name, "directory", 0, 0])
                    stack.append(path)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    if path.name in ("delivery.json", "api-delivery.json"):
                        raise SynthesisError("Protected delivery record in private CUDA storage.")
                    rows.append([name, "file", info.st_size, info.st_mtime_ns])
                else:
                    raise SynthesisError("Shared, linked or special CUDA storage; deletion refused.")
    return sorted(rows)


def target_path(root, kind, ident):
    if kind in CUDA_KINDS:
        return cuda_parent(root, kind) / ident
    if kind == "local-audio":
        return safe_directory(safe_directory(root / "audiobooks") / ident) / "book.m4b"
    return safe_directory(root / kind) / ident


def snapshot(root, targets):
    rows = []
    total = 0
    for kind, ident in targets:
        path = target_path(root, kind, ident)
        if kind == "local-audio":
            info = safe_info(path)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise SynthesisError("Shared or linked audiobook; release refused.")
            rows.append([kind, ident, path.name, info.st_size, info.st_mtime_ns])
            total += info.st_size
            continue
        directory = safe_directory(path)
        if kind in CUDA_KINDS:
            nested = nested_rows(directory, limit=MAX_FILES - len(rows))
            rows.extend([kind, ident, *entry] for entry in nested)
            total += sum(entry[2] for entry in nested
                         if kind != CUDA_KINDS[0] or entry[0] != "job.lock")
            continue
        with os.scandir(directory) as entries:
            for entry in entries:
                if len(rows) >= MAX_FILES:
                    raise SynthesisError("Storage inventory limit reached; deletion refused.")
                info = safe_info(Path(entry.path))
                if not stat.S_ISREG(info.st_mode):
                    raise SynthesisError("Unexpected nested storage; deletion refused.")
                if info.st_nlink != 1:
                    raise SynthesisError("Shared or linked storage; deletion refused.")
                rows.append([kind, ident, entry.name, info.st_size, info.st_mtime_ns])
                total += info.st_size
    rows.sort()
    return total, sha(canonical([targets, rows]))


def pending_cleanup(config):
    root = Path(config["work_dir"])
    parent = root / TRASH
    if not exists(parent):
        return False
    safe_directory(parent)
    with os.scandir(parent) as entries:
        return next(entries, None) is not None


def deletion_plan(config, kind, ident):
    if kind not in ("version", "source", "output") or not is_digest(ident):
        raise SynthesisError("Invalid deletion scope.")
    root = workspace(config)
    if pending_cleanup(config):
        raise SynthesisError("Recover the interrupted storage cleanup first.")
    inventory(root, "projects")
    projects = list_projects(config)
    if projects["skipped"] or projects["truncated"]:
        raise SynthesisError("Project inventory incomplete; deletion refused.")
    rows = projects["projects"]
    selected = [row for row in rows if
                (kind == "version" and row["project_id"] == ident)
                or (kind == "source" and row["source_sha256"] == ident)]
    if kind != "output" and not selected:
        raise SynthesisError("Project changed or no longer exists.")
    plans = {row["plan_sha256"] for row in selected}
    from . import audiobook_derived_delivery
    if plans and audiobook_derived_delivery.protects(config, plans):
        raise SynthesisError("A derived edition has an authorized delivery; its source and checkpoints are protected.")
    chosen = {row["project_id"] for row in selected}
    if any(row["plan_sha256"] in plans and row["project_id"] not in chosen for row in rows):
        raise SynthesisError("Another saved project shares this plan; deletion refused.")
    targets = [("projects", key) for key in sorted(chosen)]
    jobs = {}
    if kind != "output":
        for path in inventory(root, "narrator-research"):
            job = sealed_job(path)
            if job["plan_sha256"] in plans:
                jobs[path.name] = job
                targets.append(("narrator-research", path.name))
        for plan in sorted(plans):
            path = root / "inputs" / plan
            if exists(path):
                safe_directory(root / "inputs")
                safe_directory(path)
                safe_info(path / "plan.json")
                row = read_object(path / "plan.json", MAX_JSON_BYTES)
                if (not isinstance(row, dict) or row.get("plan_sha256") != plan
                        or seal({k: v for k, v in row.items() if k != "plan_sha256"}, "plan_sha256") != row):
                    raise SynthesisError("Narration input ownership cannot be verified.")
                targets.append(("inputs", plan))
    cuda_jobs = {}
    if kind != "output":
        for project in selected:
            owned = cuda_targets(root, project)
            if owned:
                job = sealed_metadata(target_path(root, CUDA_KINDS[0], project["plan_sha256"]) / "job.json",
                                      "job_id", "fitbaus.narrator-cuda-execution-job/v1")
                if any(row["plan_sha256"] == project["plan_sha256"] for row in jobs.values()):
                    raise SynthesisError("CUDA and legacy checkpoint ownership conflict.")
                cuda_jobs[job["job_id"]] = project
                targets.extend(owned)
    if jobs or cuda_jobs:
        mastered = {book["plan_sha256"] for book in list_books(config)["books"]}
        for project in rows:
            if project["project_id"] not in chosen:
                intent = read_intent(config, project)
                if intent and intent["recovery_job"] in (jobs.keys() | cuda_jobs.keys()) and project["plan_sha256"] not in mastered:
                    raise SynthesisError("Another unfinished version needs these recovery checkpoints.")
    output_count = 0
    for path in inventory(root, "audiobooks"):
        if kind == "output" and path.name != ident:
            continue
        marker = path / "book.json"
        if exists(marker):
            safe_info(marker)
            book, _ = retained_record(config, path.name)
            if kind == "output":
                if any(row["plan_sha256"] == book["plan_sha256"] for row in rows):
                    raise SynthesisError("Delete the owning narration version instead.")
            elif book["plan_sha256"] not in plans:
                if path.name in jobs or path.name in cuda_jobs:
                    raise SynthesisError("Mastered output ownership conflicts.")
                continue
            if kind != "output" and any(p["plan_sha256"] == book["plan_sha256"] for p in cuda_jobs.values()):
                if path.name not in cuda_jobs:
                    raise SynthesisError("Native output and CUDA checkpoint ownership conflict.")
                cuda_targets(root, cuda_jobs[path.name], book=book)
            output_count += 1
        elif kind == "output" or path.name not in jobs:
            if kind == "output":
                raise SynthesisError("Mastered output is unavailable.")
            continue
        if any(exists(path / name) for name in ("delivery.json", "api-delivery.json")):
            raise SynthesisError("A delivery record exists. Published or pending deliveries are protected.")
        targets.append(("audiobooks", path.name))
    if kind == "output" and not targets:
        raise SynthesisError("Audiobook changed or no longer exists.")
    targets.sort()
    total, fingerprint = snapshot(root, targets)
    return {"kind": kind, "identity": ident, "targets": targets, "bytes": total,
            "project_count": len(selected), "job_count": len(jobs) + len(cuda_jobs),
            "output_count": output_count, "token": fingerprint}


def release_plan(config, ident):
    if not is_digest(ident):
        raise SynthesisError("Invalid audiobook identity.")
    root = workspace(config)
    if pending_cleanup(config):
        raise SynthesisError("Recover the interrupted storage cleanup first.")
    record, _ = record_for(config, ident)
    receipt = api_delivery.api_receipt(config, ident, record["book_id"])
    if receipt is None or receipt["state"] not in ("transferred", "indexed"):
        raise SynthesisError("Only confirmed API transfers can be reviewed for local storage release.")
    from . import narrator_auto_source
    source_receipt = narrator_auto_source.require_release(config, receipt)
    projects = list_projects(config)
    outputs = list_books(config)
    if projects["skipped"] or projects["truncated"] or outputs["skipped"] or outputs["truncated"]:
        raise SynthesisError("Storage inventory incomplete; release refused.")
    matching = [p for p in projects["projects"] if p["plan_sha256"] == record["plan_sha256"]]
    if len(matching) != 1 or matching[0]["project_id"] != receipt["project_id"]:
        raise SynthesisError("Published project ownership is ambiguous.")
    targets = [("local-audio", ident)]
    job = root / "narrator-research" / ident
    if exists(job):
        safe_directory(root / "narrator-research")
        if sealed_job(safe_directory(job))["plan_sha256"] != record["plan_sha256"]:
            raise SynthesisError("Checkpoint ownership conflicts with published audiobook.")
        mastered = {book["plan_sha256"] for book in outputs["books"]}
        for project in projects["projects"]:
            intent = read_intent(config, project)
            if (intent and intent["recovery_job"] == ident
                    and project["plan_sha256"] not in mastered):
                raise SynthesisError("An unfinished version needs these checkpoints; release refused.")
        targets.append(("narrator-research", ident))
    cuda = cuda_targets(root, matching[0], book=record)
    if cuda:
        mastered = {book["plan_sha256"] for book in outputs["books"]}
        for project in projects["projects"]:
            intent = read_intent(config, project)
            if intent and intent["recovery_job"] == ident and project["plan_sha256"] not in mastered:
                raise SynthesisError("An unfinished version needs these checkpoints; release refused.")
    targets.extend(cuda)
    total, fingerprint = snapshot(root, targets)
    token = sha(canonical([fingerprint, record["book_id"], receipt["project_id"], receipt["target"], source_receipt]))
    return {"kind": "release", "identity": ident, "targets": targets, "bytes": total,
            "project_count": 0, "job_count": int(exists(job)) + int(bool(cuda)), "output_count": 1, "token": token}


def release_local(config, library, ident, token):
    plan = release_plan(config, ident)
    if token != plan["token"]:
        raise SynthesisError("Storage changed since review; review release again.")
    record, _ = record_for(config, ident)
    result = api_delivery.check_api_index(config, library, ident, record["book_id"])
    if result["state"] != "indexed":
        raise SynthesisError("Remote audio and EPUB could not be verified; local files retained.")
    checked = release_plan(config, ident)
    if checked["token"] != token:
        raise SynthesisError("Storage changed during verification; local files retained.")
    receipt = api_delivery.api_receipt(config, ident, record["book_id"])
    if receipt is None or receipt["state"] != "indexed":
        raise SynthesisError("Missing verified publication receipt.")
    marker = target_path(workspace(config), "local-audio", ident).with_name("local-release.json")
    if exists(marker):
        release_proof(config, record)
    proof = seal({"schema": "fitbaus.narrator-local-release/v1", "job_id": ident,
                  "book_id": record["book_id"], "receipt_id": receipt["receipt_id"],
                  "item_id": result["item_id"], "verified_at": int(time.time())}, "release_id")
    atomic_bytes(marker, canonical(proof))
    release_proof(config, record)
    return execute_plan(config, checked)


def transaction_record(folder, targets, state, *, execution_inventory=None):
    atomic_bytes(folder / "transaction.json", canonical(seal({
        "schema": (LOCKED_CUDA_JOURNAL if execution_inventory is not None
                   else "fitbaus.narrator-cleanup/v3" if any(t[0] in CUDA_KINDS for t in targets)
                   else "fitbaus.narrator-cleanup/v2" if any(t[0] == "local-audio" for t in targets)
                   else "fitbaus.narrator-cleanup/v1"), "targets": [list(t) for t in targets],
        "state": state,
        **({"execution_inventory": execution_inventory} if execution_inventory is not None else {}),
    }, "transaction_id")))


def read_transaction(folder):
    safe_directory(folder)
    marker = folder / "transaction.json"
    safe_info(marker)
    row = read_object(marker, 1024 * 1024)
    cuda_schemas = ("fitbaus.narrator-cleanup/v3", LOCKED_CUDA_JOURNAL)
    if (not isinstance(row, dict) or set(row) != ({"schema", "targets", "state", "transaction_id"}
                | ({"execution_inventory"} if row.get("schema") == LOCKED_CUDA_JOURNAL else set()))
            or row["schema"] not in ("fitbaus.narrator-cleanup/v1", "fitbaus.narrator-cleanup/v2", *cuda_schemas)
            or row["state"] not in ("staging", "committed")
            or not isinstance(row["targets"], list) or not row["targets"]
            or len(row["targets"]) > 8 * MAX_DIRECTORIES
            or any(not isinstance(t, list) or len(t) != 2 or t[0] not in KINDS or not is_digest(t[1])
                   for t in row["targets"])
            or (row["schema"] == "fitbaus.narrator-cleanup/v1" and any(t[0] == "local-audio" for t in row["targets"]))
            or (row["schema"] == "fitbaus.narrator-cleanup/v2" and (
                len([t for t in row["targets"] if t[0] == "local-audio"]) != 1
                or any(t[0] not in ("local-audio", "narrator-research") or t[1] != row["targets"][0][1]
                       for t in row["targets"])))
            or (row["schema"] not in cuda_schemas and any(t[0] in CUDA_KINDS for t in row["targets"]))
            or (row["schema"] in cuda_schemas and (
                not any(t[0] in CUDA_KINDS for t in row["targets"])
                or any(t[0] in CUDA_KINDS[1:] and [CUDA_KINDS[0], t[1]] not in row["targets"]
                       for t in row["targets"])
                or (any(t[0] == "local-audio" for t in row["targets"]) and (
                    len([t for t in row["targets"] if t[0] == "local-audio"]) != 1
                    or any(t[0] not in ("local-audio", "narrator-research", *CUDA_KINDS)
                           for t in row["targets"])
                    or len({t[1] for t in row["targets"] if t[0] in CUDA_KINDS}) != 1))))
            or (row["schema"] == LOCKED_CUDA_JOURNAL and (
                not isinstance(row["execution_inventory"], dict)
                or set(row["execution_inventory"]) != {t[1] for t in row["targets"] if t[0] == CUDA_KINDS[0]}
                or not row["execution_inventory"]
                or any(not is_digest(v) for v in row["execution_inventory"].values())))
            or len({tuple(t) for t in row["targets"]}) != len(row["targets"])
            or seal({k: v for k, v in row.items() if k != "transaction_id"}, "transaction_id") != row):
        raise SynthesisError("Cleanup journal could not be verified.")
    return row


def staged_name(kind, ident):
    return kind + "-" + ident


def execution_contents(directory):
    checked_execution_lock(directory)
    return [row for row in nested_rows(directory) if row[0] != "job.lock"]


def execution_fingerprint(rows):
    return sha(canonical(sorted(rows)))


def staged_execution_contents(staged):
    if not exists(staged):
        return []
    rows = nested_rows(staged)
    if any(row[0] == "job.lock" for row in rows):
        raise SynthesisError("CUDA cleanup must retain the execution lock.")
    return rows


def check_execution_transaction(original, staged, fingerprint, state):
    remaining = execution_contents(original)
    moved = staged_execution_contents(staged)
    if state == "committed":
        if remaining:
            raise SynthesisError("Committed CUDA cleanup conflicts with new execution storage.")
    elif (len(remaining) + len(moved) > MAX_FILES
          or {row[0] for row in remaining} & {row[0] for row in moved}
          or execution_fingerprint(remaining + moved) != fingerprint):
        raise SynthesisError("CUDA cleanup rollback inventory changed; original and staged storage preserved.")


def stage_execution(original, staged, fingerprint):
    if execution_fingerprint(execution_contents(original)) != fingerprint:
        raise SynthesisError("CUDA execution changed during cleanup.")
    staged.mkdir()
    for entry in sorted(original.iterdir()):
        if entry.name != "job.lock":
            os.rename(entry, staged / entry.name)
    check_execution_transaction(original, staged, fingerprint, "staging")
    if not lock_only_execution(original):
        raise SynthesisError("CUDA execution changed during cleanup.")


def finish_execution(original, staged, state):
    if not exists(staged):
        return
    if state == "staging":
        for entry in sorted(staged.iterdir()):
            destination = original / entry.name
            if exists(destination):
                raise SynthesisError("CUDA cleanup rollback conflicts with existing storage.")
            os.rename(entry, destination)
        staged.rmdir()
    else:
        shutil.rmtree(staged)


def finish_transaction(root, folder):
    row = read_transaction(folder)
    allowed = {"transaction.json"} | {staged_name(*t) for t in row["targets"]}
    if any(entry.name not in allowed for entry in folder.iterdir()):
        raise SynthesisError("Unexpected cleanup files; manual recovery required.")
    locked_execution = row["schema"] == LOCKED_CUDA_JOURNAL
    if row["schema"] in ("fitbaus.narrator-cleanup/v3", LOCKED_CUDA_JOURNAL):
        releases = [ident for kind, ident in row["targets"] if kind == "local-audio"]
        if releases:
            config = {"work_dir": str(root)}
            record, _ = metadata_for(config, releases[0])
            if (release_proof(config, record) is None
                    or any(ident != record["plan_sha256"] for kind, ident in row["targets"] if kind in CUDA_KINDS)
                    or any(ident != releases[0] for kind, ident in row["targets"] if kind == "narrator-research")):
                raise SynthesisError("CUDA release journal ownership conflicts.")
        for kind, ident in row["targets"]:
            if locked_execution and kind == CUDA_KINDS[0]:
                check_execution_transaction(target_path(root, kind, ident), folder / staged_name(kind, ident),
                                            row["execution_inventory"][ident], row["state"])
            elif kind in CUDA_KINDS and row["state"] == "committed" and exists(target_path(root, kind, ident)):
                raise SynthesisError("Committed CUDA cleanup conflicts with new execution storage.")
    for kind, ident in row["targets"]:
        staged = folder / staged_name(kind, ident)
        if locked_execution and kind == CUDA_KINDS[0]:
            finish_execution(target_path(root, kind, ident), staged, row["state"])
            continue
        if kind == "local-audio":
            original = target_path(root, kind, ident)
            config = {"work_dir": str(root)}
            record, _ = metadata_for(config, ident)
            if release_proof(config, record) is None:
                raise SynthesisError("Local release proof unavailable; cleanup refused.")
            if exists(staged):
                info = safe_info(staged)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or exists(original):
                    raise SynthesisError("Local release storage conflicts.")
                if row["state"] == "staging":
                    os.rename(staged, original)
                else:
                    staged.unlink()
            elif row["state"] == "staging":
                safe_info(original)
            elif exists(original):
                raise SynthesisError("Committed local release conflicts with existing audio.")
            continue
        if not exists(staged):
            if row["state"] == "staging":
                original = target_path(root, kind, ident)
                if not exists(original):
                    raise SynthesisError("Interrupted cleanup target is missing.")
                safe_directory(original)
            continue
        safe_directory(staged)
        if kind in CUDA_KINDS:
            nested_rows(staged)
        else:
            for entry in staged.iterdir():
                if not stat.S_ISREG(safe_info(entry).st_mode):
                    raise SynthesisError("Unexpected cleanup storage.")
        if row["state"] == "staging":
            original = target_path(root, kind, ident)
            if exists(original):
                raise SynthesisError("Cleanup rollback conflicts with existing storage.")
            os.rename(staged, original)
        else:
            if any(exists(staged / name) for name in ("delivery.json", "api-delivery.json")):
                raise SynthesisError("Protected delivery record in cleanup storage; manual recovery required.")
            shutil.rmtree(staged)
    (folder / "transaction.json").unlink()
    folder.rmdir()


def recover_cleanup(config):
    root = workspace(config)
    parent = root / TRASH
    if not exists(parent):
        return
    safe_directory(parent)
    folders = list(parent.iterdir())
    if len(folders) > MAX_DIRECTORIES:
        raise SynthesisError("Cleanup recovery limit reached.")
    for folder in folders:
        if len(folder.name) != 32 or any(c not in "0123456789abcdef" for c in folder.name):
            raise SynthesisError("Unexpected cleanup directory.")
        safe_directory(folder)
        if not any(folder.iterdir()):
            folder.rmdir()
        else:
            row = read_transaction(folder)
            if row["schema"] in ("fitbaus.narrator-cleanup/v3", LOCKED_CUDA_JOURNAL):
                if os.name == "nt":
                    run_wsl_cleanup(config, "recover")
                    return
                with ExitStack() as locks:
                    for kind, ident in row["targets"]:
                        if kind != CUDA_KINDS[0]:
                            continue
                        original = target_path(root, kind, ident)
                        staged = folder / staged_name(kind, ident)
                        if row["schema"] == LOCKED_CUDA_JOURNAL:
                            checked_execution_lock(original)
                            locks.enter_context(job_lock(original))
                            continue
                        if exists(original) and exists(staged):
                            raise SynthesisError("CUDA cleanup recovery conflicts with existing storage.")
                        location = staged if exists(staged) else original
                        if exists(location):
                            lock = location / "job.lock"
                            if exists(lock):
                                safe_info(lock)
                                locks.enter_context(job_lock(safe_directory(location)))
                            elif row["state"] == "staging":
                                raise SynthesisError("CUDA cleanup rollback lock is missing.")
                    finish_transaction(root, folder)
            else:
                finish_transaction(root, folder)


def execute_deletion(config, kind, ident, token):
    plan = deletion_plan(config, kind, ident)
    if token != plan["token"]:
        raise SynthesisError("Storage changed since review; review deletion again.")
    return execute_plan(config, plan)


def run_wsl_cleanup(config, action, plan=None):
    from . import narrator
    command = ["wsl.exe", "--distribution", config["distribution"], "--cd",
               narrator.wsl_path(config, narrator.ROOT), "--exec", config["python"], "-B", "-m",
               "transcriber.workbench.audiobook_cleanup", action, "--work-dir",
               narrator.wsl_path(config, workspace(config))]
    if plan is not None:
        command.extend(("--kind", plan["kind"], "--identity", plan["identity"], "--token", plan["token"]))
    result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, check=False)
    if result.returncode or len(result.stdout) > 4096:
        raise SynthesisError("WSL cleanup could not verify or remove the reviewed storage; check Recover cleanup.")
    value = json.loads(result.stdout)
    if (not isinstance(value, dict) or set(value) != {"cleanup_pending"}
            or type(value["cleanup_pending"]) is not bool):
        raise SynthesisError("Invalid WSL cleanup result.")
    return value


def execute_cuda_plan(config, plan):
    if os.name == "nt":
        return {**plan, **run_wsl_cleanup(config, "execute", plan)}
    root = workspace(config)
    with ExitStack() as locks:
        for kind, ident in plan["targets"]:
            if kind == CUDA_KINDS[0]:
                path = safe_directory(target_path(root, kind, ident))
                checked_execution_lock(path)
                locks.enter_context(job_lock(path))
        current = (release_plan(config, plan["identity"]) if plan["kind"] == "release"
                   else deletion_plan(config, plan["kind"], plan["identity"]))
        if current != plan:
            raise SynthesisError("Storage changed since review; review cleanup again.")
        if plan["kind"] == "release":
            record, _ = metadata_for(config, plan["identity"])
            if release_proof(config, record) is None:
                raise SynthesisError("Verified remote release proof is required.")
        execution_inventory = {ident: execution_fingerprint(execution_contents(target_path(root, kind, ident)))
                               for kind, ident in current["targets"] if kind == CUDA_KINDS[0]}
        return stage_plan(config, current, execution_inventory=execution_inventory)


def execute_plan(config, plan):
    if any(kind in CUDA_KINDS for kind, _ in plan["targets"]):
        return execute_cuda_plan(config, plan)
    return stage_plan(config, plan)


def stage_plan(config, plan, *, execution_inventory=None):
    root = workspace(config)
    for namespace, key in plan["targets"]:
        if namespace == "narrator-research":
            path = root / namespace / key
            if exists(path / "job.lock"):
                with job_lock(path):
                    pass
    parent = root / TRASH
    parent.mkdir(exist_ok=True)
    safe_directory(parent)
    folder = parent / uuid4().hex
    folder.mkdir()
    transaction_record(folder, plan["targets"], "staging", execution_inventory=execution_inventory)
    try:
        for namespace, key in plan["targets"]:
            original = target_path(root, namespace, key)
            staged = folder / staged_name(namespace, key)
            if execution_inventory is not None and namespace == CUDA_KINDS[0]:
                stage_execution(original, staged, execution_inventory[key])
            else:
                os.rename(original, staged)
        transaction_record(folder, plan["targets"], "committed", execution_inventory=execution_inventory)
    except (OSError, ValueError):
        try:
            committed = read_transaction(folder)["state"] == "committed"
            finish_transaction(root, folder)
        except (OSError, ValueError):
            raise SynthesisError("Storage cleanup interrupted; use Recover cleanup.") from None
        if committed:
            return {**plan, "cleanup_pending": False}
        raise SynthesisError("Deletion could not move all files; original storage restored.") from None
    try:
        finish_transaction(root, folder)
    except (OSError, ValueError):
        return {**plan, "cleanup_pending": True}
    return {**plan, "cleanup_pending": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Execute reviewed native CUDA storage cleanup in WSL")
    parser.add_argument("action", choices=("execute", "recover"))
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--kind", choices=("version", "source", "release"))
    parser.add_argument("--identity")
    parser.add_argument("--token")
    args = parser.parse_args(argv)
    try:
        if sys.platform != "linux":
            raise SynthesisError("CUDA cleanup worker requires WSL.")
        config = {"work_dir": args.work_dir}
        if cuda_root(workspace(config)) is None:
            raise SynthesisError("Not a managed CUDA Workbench workspace.")
        if args.action == "recover":
            recover_cleanup(config)
            value = {"cleanup_pending": pending_cleanup(config)}
        else:
            if args.kind is None or not is_digest(args.identity) or not is_digest(args.token):
                raise SynthesisError("Exact reviewed cleanup identity required.")
            plan = (release_plan(config, args.identity) if args.kind == "release"
                    else deletion_plan(config, args.kind, args.identity))
            if plan["token"] != args.token or not any(kind in CUDA_KINDS for kind, _ in plan["targets"]):
                raise SynthesisError("Reviewed CUDA storage changed; review again.")
            value = {"cleanup_pending": execute_cuda_plan(config, plan)["cleanup_pending"]}
        print(canonical(value).decode("ascii"), flush=True)
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
