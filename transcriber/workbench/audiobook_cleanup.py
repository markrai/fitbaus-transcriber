import os
from pathlib import Path
import shutil
import stat
import time
from uuid import uuid4

from transcriber.narrator_synthesis import (
    MAX_JSON_BYTES, SynthesisError, atomic_bytes, canonical, is_digest,
    job_lock, read_object, seal, sha,
)
from transcriber import narrator_jobs
from .audiobook_projects import list_projects
from .audiobook_library import record_for, list_books, metadata_for, retained_record, release_proof
from . import audiobook_api_delivery as api_delivery
from .audiobook_lifecycle import read_intent

KINDS = ("projects", "inputs", "narrator-research", "audiobooks", "local-audio")
MAX_DIRECTORIES = 512
MAX_FILES = 400000
TRASH = "cleanup-trash"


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


def target_path(root, kind, ident):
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
    if jobs:
        mastered = {book["plan_sha256"] for book in list_books(config)["books"]}
        for project in rows:
            if project["project_id"] not in chosen:
                intent = read_intent(config, project)
                if intent and intent["recovery_job"] in jobs and project["plan_sha256"] not in mastered:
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
                if path.name in jobs:
                    raise SynthesisError("Mastered output ownership conflicts.")
                continue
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
            "project_count": len(selected), "job_count": len(jobs),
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
    total, fingerprint = snapshot(root, targets)
    token = sha(canonical([fingerprint, record["book_id"], receipt["project_id"], receipt["target"]]))
    return {"kind": "release", "identity": ident, "targets": targets, "bytes": total,
            "project_count": 0, "job_count": len(targets) - 1, "output_count": 1, "token": token}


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


def transaction_record(folder, targets, state):
    atomic_bytes(folder / "transaction.json", canonical(seal({
        "schema": ("fitbaus.narrator-cleanup/v2" if any(t[0] == "local-audio" for t in targets)
                   else "fitbaus.narrator-cleanup/v1"), "targets": [list(t) for t in targets],
        "state": state,
    }, "transaction_id")))


def read_transaction(folder):
    safe_directory(folder)
    marker = folder / "transaction.json"
    safe_info(marker)
    row = read_object(marker, 1024 * 1024)
    if (not isinstance(row, dict) or set(row) != {"schema", "targets", "state", "transaction_id"}
            or row["schema"] not in ("fitbaus.narrator-cleanup/v1", "fitbaus.narrator-cleanup/v2")
            or row["state"] not in ("staging", "committed")
            or not isinstance(row["targets"], list) or not row["targets"]
            or len(row["targets"]) > 5 * MAX_DIRECTORIES
            or any(not isinstance(t, list) or len(t) != 2 or t[0] not in KINDS or not is_digest(t[1])
                   for t in row["targets"])
            or (row["schema"] == "fitbaus.narrator-cleanup/v1" and any(t[0] == "local-audio" for t in row["targets"]))
            or (row["schema"] == "fitbaus.narrator-cleanup/v2" and (
                len([t for t in row["targets"] if t[0] == "local-audio"]) != 1
                or any(t[0] not in ("local-audio", "narrator-research") or t[1] != row["targets"][0][1]
                       for t in row["targets"])))
            or len({tuple(t) for t in row["targets"]}) != len(row["targets"])
            or seal({k: v for k, v in row.items() if k != "transaction_id"}, "transaction_id") != row):
        raise SynthesisError("Cleanup journal could not be verified.")
    return row


def staged_name(kind, ident):
    return kind + "-" + ident


def finish_transaction(root, folder):
    row = read_transaction(folder)
    allowed = {"transaction.json"} | {staged_name(*t) for t in row["targets"]}
    if any(entry.name not in allowed for entry in folder.iterdir()):
        raise SynthesisError("Unexpected cleanup files; manual recovery required.")
    for kind, ident in row["targets"]:
        staged = folder / staged_name(kind, ident)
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
                original = safe_directory(root / kind) / ident
                if not exists(original):
                    raise SynthesisError("Interrupted cleanup target is missing.")
                safe_directory(original)
            continue
        safe_directory(staged)
        for entry in staged.iterdir():
            if not stat.S_ISREG(safe_info(entry).st_mode):
                raise SynthesisError("Unexpected cleanup storage.")
        if row["state"] == "staging":
            original = safe_directory(root / kind) / ident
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
            finish_transaction(root, folder)


def execute_deletion(config, kind, ident, token):
    plan = deletion_plan(config, kind, ident)
    if token != plan["token"]:
        raise SynthesisError("Storage changed since review; review deletion again.")
    return execute_plan(config, plan)


def execute_plan(config, plan):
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
    transaction_record(folder, plan["targets"], "staging")
    try:
        for namespace, key in plan["targets"]:
            os.rename(target_path(root, namespace, key), folder / staged_name(namespace, key))
        transaction_record(folder, plan["targets"], "committed")
    except OSError:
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
