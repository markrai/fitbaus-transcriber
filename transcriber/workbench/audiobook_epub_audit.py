import argparse
from contextlib import contextmanager
from getpass import GetPassWarning
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import sys
import time

from transcriber.audiobookshelf import SourceError, identifier
from transcriber.enrichment.companions import discover
from transcriber.narrator_synthesis import SynthesisError, canonical, is_digest, sha
from . import audiobook_api_delivery as api
from .audiobook_delivery import delivery_name, delivery_receipt, destination_identity
from .audiobook_index import file_matches, index_configuration
from .audiobook_library import retained_record
from .audiobook_projects import read_project

SCHEMA = "fitbaus.narrator-epub-audit/v1"
MAX_EPUBS = 8


class AuditBlocked(SynthesisError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@contextmanager
def audit_stage(code, message):
    try:
        yield
    except AuditBlocked:
        raise
    except SourceError as exc:
        reasons = {
            "unauthorized": "Authentication required.",
            "forbidden": "Access denied.",
            "not_found": "Requested resource not found.",
            "upstream_unavailable": "Server unavailable.",
            "login_unavailable": "Login endpoint unavailable.",
            "login_rejected": "Login rejected.",
            "invalid_login_response": "Invalid login response.",
            "invalid_response": "Invalid server response.",
            "transfer_timeout": "Transfer timed out.",
            "size_limit": "Transfer exceeded its size limit.",
            "upstream_error": "Server returned an error.",
        }
        reason = reasons.get(exc.code)
        suffix = exc.code if reason else "source_error"
        raise AuditBlocked(code + "_" + suffix,
                           message + " " + (reason or "Source request failed.")) from None
    except (OSError, ValueError, TypeError, KeyError, RecursionError, EOFError, GetPassWarning):
        raise AuditBlocked(code, message) from None


def remote_matches(library, item_id, file_id, size, digest):
    def verify(token):
        actual = hashlib.sha256()
        length = 0
        with library.source._get("/api/items/" + identifier(item_id) + "/file/" + identifier(file_id), token) as response:
            for chunk in library.source._chunks(response, size, time.monotonic() + api.TRANSFER_SECONDS):
                length += len(chunk)
                if length > size:
                    return False
                actual.update(chunk)
        return length == size and actual.hexdigest() == digest
    return library.authorized(verify)


def delivery_binding(config, library, record):
    job, book = record["job_id"], record["book_id"]
    api_receipt = api.api_receipt(config, job, book)
    fs_receipt = delivery_receipt(config, job, book)
    if api_receipt is not None and fs_receipt is not None:
        raise AuditBlocked("receipt_conflict", "Conflicting delivery receipts")
    if api_receipt is not None:
        target = api_receipt["target"]
        if resolve_api_target(library, target) != target:
            raise AuditBlocked("destination_changed", "Audiobookshelf delivery destination changed")
        if api_receipt["state"] == "pending":
            raise AuditBlocked("delivery_not_attempted", "Delivery has not been attempted")
        path = PurePosixPath(target["root"]) / api.directory_name(record)
        return target["library"], path, path / "book.m4b", api_receipt["project_id"], "api_" + api_receipt["state"]

    settings = index_configuration()
    if settings is None or destination_identity() is None:
        raise AuditBlocked("destination_configuration", "Configure the original filesystem delivery destination and index settings")
    library_id, root = settings
    details = library.get_json("/api/libraries/" + identifier(library_id))
    if (not isinstance(details, dict) or details.get("id") != library_id
            or details.get("mediaType") != "book" or not isinstance(details.get("folders"), list)
            or not any(isinstance(folder, dict) and folder.get("fullPath") == str(root)
                       for folder in details["folders"])):
        raise AuditBlocked("destination_mismatch", "Audiobookshelf library folder does not match configuration")
    if fs_receipt is not None:
        if (fs_receipt["state"] not in ("transferred", "audio_only")
                or fs_receipt["destination_id"] != destination_identity()):
            raise AuditBlocked("delivery_unconfirmed", "No matching completed filesystem delivery")
        project_id = fs_receipt["project_id"]
        grouped = fs_receipt["state"] == "transferred"
        route = "filesystem_" + fs_receipt["state"]
    else:
        project_id = api.matching_project(config, record)
        grouped = False
        route = "legacy_without_receipt"
    name = delivery_name(record)
    path = root / (Path(name).stem if grouped else name)
    return library_id, path, path / "book.m4b" if grouped else path, project_id, route


def resolve_api_target(library, target):
    return api.resolve_destination(library, sha(canonical(target)), require_upload=False)


def checked_item(library, item_id, library_id, item_path, audio_path, record):
    item = library.get_json("/api/items/" + item_id + "?expanded=1")
    if (not isinstance(item, dict) or item.get("id") != item_id
            or item.get("libraryId") != library_id or item.get("path") != str(item_path)
            or item.get("mediaType") != "book" or item.get("isMissing") is not False
            or item.get("isInvalid") is not False or not isinstance(item.get("media"), dict)):
        raise AuditBlocked("item_mismatch", "Audiobookshelf item does not match the exact delivery")
    audio = item["media"].get("audioFiles")
    if (not isinstance(audio, list) or len(audio) != 1
            or not file_matches(audio[0], audio_path, record["m4b_bytes"])
            or audio[0].get("exclude") or audio[0].get("error")):
        raise AuditBlocked("audio_metadata_mismatch", "Audiobookshelf audio metadata does not match the mastered audiobook")
    return item, identifier(audio[0]["ino"])


def snapshot(item):
    media = item["media"]
    return canonical({"audio": media["audioFiles"], "ebook": media.get("ebookFile"),
                      "files": item.get("libraryFiles")})


def audit(config, library, job, item_id):
    if not is_digest(job):
        raise AuditBlocked("invalid_job_id", "Invalid narration job ID")
    with audit_stage("invalid_item_id", "Invalid Audiobookshelf item ID."):
        item_id = identifier(item_id)
    with audit_stage("local_record", "Cannot read the retained mastered audiobook. Check the job ID and workspace."):
        record, _ = retained_record(config, job)
    with audit_stage("delivery_binding", "Cannot verify the original delivery receipt and destination."):
        library_id, item_path, audio_path, project_id, route = delivery_binding(config, library, record)
    with audit_stage("source_project", "Cannot verify the retained original EPUB project."):
        project, _ = read_project(config, project_id)
    if project["plan_sha256"] != record["plan_sha256"]:
        raise AuditBlocked("project_mismatch", "Saved EPUB does not match the mastered plan")
    with audit_stage("item_lookup", "Cannot retrieve or validate the exact Audiobookshelf item."):
        item, audio_id = checked_item(library, item_id, library_id, item_path, audio_path, record)
    with audit_stage("companion_metadata", "Cannot validate audiobook companion metadata."):
        before = snapshot(item)
        all_companions = discover(item, item_id)
        companions = [row for row in all_companions if row.format == "epub"]
    if len(companions) > MAX_EPUBS:
        raise AuditBlocked("candidate_limit", "Too many EPUB candidates for a bounded audit")
    with audit_stage("audio_readback", "Cannot verify remote audiobook bytes."):
        if not remote_matches(library, item_id, audio_id, record["m4b_bytes"], record["m4b_sha256"]):
            raise AuditBlocked("audio_mismatch", "Remote audiobook bytes differ from the mastered audiobook")
    results = []
    for row in companions:
        with audit_stage("epub_readback", "Cannot verify remote EPUB bytes."):
            exact = row.size == project["source_bytes"] and remote_matches(
                library, item_id, row.file_id, row.size, project["source_sha256"])
        results.append({"file_id": row.file_id, "filename": row.filename,
                        "role": row.role, "exact_source": exact})
    exact = [row for row in results if row["exact_source"]]
    if len(exact) > 1:
        state = "multiple_exact_epubs"
    elif exact and exact[0]["role"] == "primary":
        state = "exact_primary"
    elif exact:
        state = "exact_attached_not_primary"
    elif results:
        state = "different_ebook"
    elif all_companions or item["media"].get("ebookFile") is not None:
        state = "non_epub_only"
    else:
        state = "epub_not_reported"
    with audit_stage("identity_recheck", "Cannot revalidate audiobook, source and delivery identity."):
        again, _ = checked_item(library, item_id, library_id, item_path, audio_path, record)
        if snapshot(again) != before:
            raise AuditBlocked("metadata_changed", "Audiobookshelf metadata changed during audit")
        if retained_record(config, job)[0] != record or read_project(config, project_id)[0] != project:
            raise AuditBlocked("local_identity_changed", "Local narration identity changed during audit")
        if delivery_binding(config, library, record) != (library_id, item_path, audio_path, project_id, route):
            raise AuditBlocked("delivery_identity_changed", "Delivery identity changed during audit")
    return {"schema": SCHEMA, "state": state, "route": route, "job_id": job,
            "book_id": record["book_id"], "project_id": project_id, "item_id": item_id,
            "source_sha256": project["source_sha256"], "source_bytes": project["source_bytes"],
            "audio_verified": True, "epubs": results, "mutated": False}


def main(argv=None):
    from .abs_auth import authenticate
    from .narrator import read_config

    parser = argparse.ArgumentParser(description="Read-only audit of one delivered narration and its exact EPUB")
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--item-id", required=True)
    parser.add_argument("--abs-url", default=os.environ.get("FITBAUS_ABS_URL"))
    args = parser.parse_args(argv)
    if not args.abs_url:
        parser.error("Provide --abs-url or FITBAUS_ABS_URL")
    try:
        if not is_digest(args.job_id):
            raise AuditBlocked("invalid_job_id", "Invalid narration job ID")
        with audit_stage("invalid_item_id", "Invalid Audiobookshelf item ID."):
            identifier(args.item_id)
        with audit_stage("configuration", "Cannot read the private Narrator configuration."):
            config = read_config()
        with audit_stage("authentication", "Cannot establish an Audiobookshelf session. Check server address and credentials."):
            library = authenticate(args.abs_url, "local")
        with audit_stage("audit_failed", "Cannot complete EPUB association audit."):
            report = audit(config, library, args.job_id, args.item_id)
    except AuditBlocked as exc:
        print(f"EPUB audit blocked [{exc.code}]: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0 if report["state"] == "exact_primary" else 1


if __name__ == "__main__":
    raise SystemExit(main())
