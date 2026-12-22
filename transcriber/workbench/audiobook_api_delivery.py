import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request
from http.client import HTTPException
from uuid import uuid4

from transcriber.audiobookshelf import SourceError, identifier, valid_bearer
from transcriber.narrator_synthesis import SynthesisError, atomic_bytes, canonical, is_digest, read_object, seal, sha
from .audiobook_delivery import READER, delivery_receipt
from .audiobook_index import verify_grouped_item
from .audiobook_library import library_root, open_verified, record_for, retained_record
from .audiobook_projects import list_projects, read_project
from . import audiobook_upload_recovery as recovery

SCHEMA = "fitbaus.narrator-api-delivery/v1"
STATES = {"pending", "uncertain", "transferred", "indexed"}
CHUNK = 65536
TRANSFER_SECONDS = 3600
DERIVED_TAG = "FitBaus · Derived edition"


def post_json(library, path, value):
    def action(token):
        request = Request(library.source.config.base_url + path,
                          data=json.dumps(value).encode("utf-8"),
                          headers={"Authorization": "Bearer " + token,
                                   "Content-Type": "application/json", "Accept-Encoding": "identity"},
                          method="POST")
        try:
            with library.source.opener.open(request, timeout=library.source.timeout) as response:
                if response.status != 200 or response.headers.get_content_type() != "application/json":
                    raise SourceError("invalid_response")
                return json.loads(b"".join(library.source._chunks(response, 4 * 1024 * 1024, time.monotonic() + 30)))
        except HTTPError as error:
            status = error.code
            error.close()
            raise SourceError({401: "unauthorized", 403: "forbidden", 404: "not_found"}.get(status, "upstream_error")) from None
        except (OSError, URLError, HTTPException):
            raise SourceError("upstream_unavailable") from None
    return library.authorized(action)


def library_access(library):
    user = post_json(library, "/api/authorize", {})["user"]
    if not isinstance(user, dict) or user.get("isActive") is False:
        return [], False
    upload = (user.get("permissions") or {}).get("upload") is True
    account = identifier(user["id"])
    rows = library.get_json("/api/libraries")["libraries"]
    if not isinstance(rows, list) or len(rows) > 256:
        raise SynthesisError("Invalid Audiobookshelf library list")
    result = []
    for row in rows:
        if row.get("mediaType") != "book":
            continue
        ident = identifier(row["id"])
        folders = row.get("folders")
        if not isinstance(folders, list) or len(folders) > 128:
            raise SynthesisError("Invalid Audiobookshelf folder list")
        for folder in folders:
            folder_id = identifier(folder["id"])
            root = folder["fullPath"]
            if not isinstance(root, str) or not root or len(root) > 4096 or any(ord(c) < 32 for c in root):
                raise SynthesisError("Invalid Audiobookshelf folder path")
            path = PurePosixPath(root)
            if not path.is_absolute() or str(path) != root or root == "/" or ".." in path.parts or root.startswith("//"):
                continue
            target = {"server": library.source.config.base_url, "account": account,
                      "library": ident, "folder": folder_id, "root": root}
            result.append({"key": sha(canonical(target)), "target": target,
                           "label": str(row.get("name") or ident)[:200] + (" · " + path.name if len(folders) > 1 else "")})
    if len({row["key"] for row in result}) != len(result):
        raise SynthesisError("Duplicate Audiobookshelf destination")
    return result, upload


def destinations(library, *, require_upload=True):
    rows, upload = library_access(library)
    return rows if upload or not require_upload else []


def resolve_destination(library, key, *, require_upload=True):
    if not is_digest(key):
        raise SynthesisError("Select an Audiobookshelf destination")
    matches = [row["target"] for row in destinations(library, require_upload=require_upload) if row["key"] == key]
    if len(matches) != 1:
        raise SynthesisError("Audiobookshelf destination or upload permission is unavailable")
    return matches[0]


def receipt_path(config, job):
    if not is_digest(job):
        raise SynthesisError("Invalid audiobook identity")
    directory = library_root(config) / job
    if directory.is_symlink() or getattr(directory, "is_junction", lambda: False)():
        raise SynthesisError("Invalid API delivery directory")
    return directory / "api-delivery.json"


def api_receipt(config, job, book_id):
    path = receipt_path(config, job)
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink():
        raise SynthesisError("Invalid API delivery receipt")
    row = read_object(path, 32768)
    if (not isinstance(row, dict) or set(row) != {"schema", "job_id", "book_id", "project_id", "target", "state", "receipt_id"}
            or row["schema"] != SCHEMA or row["job_id"] != job or row["book_id"] != book_id
            or not is_digest(row["project_id"]) or row["state"] not in STATES
            or not isinstance(row["target"], dict)
            or set(row["target"]) != {"server", "account", "library", "folder", "root"}
            or seal({k: v for k, v in row.items() if k != "receipt_id"}, "receipt_id") != row):
        raise SynthesisError("Invalid or changed API delivery receipt")
    return row


def write_receipt(config, job, book_id, project_id, target, state):
    row = seal({"schema": SCHEMA, "job_id": job, "book_id": book_id, "project_id": project_id,
                "target": target, "state": state}, "receipt_id")
    atomic_bytes(receipt_path(config, job), canonical(row))
    return row


def prepare_delivery(config, job, book_id, project_id, target):
    from . import audiobook_derived_delivery
    record, _ = retained_record(config, job)
    if record["book_id"] != book_id or audiobook_derived_delivery.protects(config, {record["plan_sha256"]}):
        raise SynthesisError("A derived edition already has delivery authorization for this plan")
    if delivery_receipt(config, job, book_id) is not None:
        raise SynthesisError("This audiobook already has a filesystem delivery receipt; use that destination")
    existing = api_receipt(config, job, book_id)
    if existing is not None:
        if existing["project_id"] != project_id or existing["target"] != target:
            raise SynthesisError("The existing delivery is bound to another account or destination")
        return existing
    from . import narrator_auto_source
    if narrator_auto_source.enabled():
        narrator_auto_source.reserve(config, {"job_id": job, "book_id": book_id,
                                             "project_id": project_id, "target": target})
    return write_receipt(config, job, book_id, project_id, target, "pending")


def matching_project(config, record):
    projects = list_projects(config)
    matches = [p for p in projects["projects"] if p["plan_sha256"] == record["plan_sha256"]]
    if projects["truncated"] or projects["skipped"] or len(matches) != 1:
        raise SynthesisError("Cannot identify exactly one saved EPUB project for this audiobook")
    return matches[0]["project_id"]


def directory_name(record):
    title = re.sub(r"[^A-Za-z0-9 _-]", "_", record["title"]).strip(" _-")[:64].rstrip(" _-")
    return (title or "Audiobook") + " - FitBaus " + record["job_id"]


class Multipart:
    def __init__(self, fields, files, progress=None):
        self.boundary = uuid4().hex
        self.parts = []
        self.progress = progress
        self.deadline = time.monotonic() + TRANSFER_SECONDS
        for name, value in fields.items():
            self.parts.append((self.header(name) + value.encode("utf-8") + b"\r\n", None, 0, None))
        for index, (name, media, stream, size, digest) in enumerate(files):
            self.parts.append((self.header(str(index), name, media), stream, size, digest))
        self.end = ("--" + self.boundary + "--\r\n").encode("ascii")
        self.length = sum(len(header) + size + (2 if stream is not None else 0)
                          for header, stream, size, digest in self.parts) + len(self.end)

    def header(self, name, filename=None, media=None):
        text = "--" + self.boundary + "\r\nContent-Disposition: form-data; name=\"" + name + "\""
        if filename:
            text += "; filename=\"" + filename + "\"\r\nContent-Type: " + media
        return (text + "\r\n\r\n").encode("ascii")

    def __iter__(self):
        sent = 0
        for header, stream, size, digest in self.parts:
            yield header
            sent += len(header)
            if stream is None:
                continue
            remaining = size
            check = hashlib.sha256()
            while remaining:
                if time.monotonic() >= self.deadline:
                    raise SynthesisError("Audiobookshelf upload timed out")
                chunk = stream.read(min(CHUNK, remaining))
                if not chunk:
                    raise SynthesisError("Local audiobook changed during upload")
                check.update(chunk)
                remaining -= len(chunk)
                yield chunk
                sent += len(chunk)
                if self.progress:
                    self.progress(sent, self.length)
            if stream.read(1) or check.hexdigest() != digest:
                raise SynthesisError("Local audiobook changed during upload")
            yield b"\r\n"
            sent += 2
        yield self.end
        if self.progress:
            self.progress(self.length, self.length)


def upload(library, target, record, raw, stream, size, progress=None):
    def action(token):
        if not valid_bearer(token):
            raise SynthesisError("Invalid Audiobookshelf authentication")
        files = [("book.m4b", "audio/mp4", stream, size, record["m4b_sha256"]),
                 ("source.epub", "application/epub+zip", io.BytesIO(raw), len(raw), sha(raw)),
                 ("reader.txt", "text/plain", io.BytesIO(READER), len(READER), sha(READER))]
        if record.get("production_acceptance") is False:
            metadata = canonical({"tags": [DERIVED_TAG]})
            files.append(("metadata.json", "application/json", io.BytesIO(metadata), len(metadata), sha(metadata)))
        body = Multipart({"title": directory_name(record), "library": target["library"],
                          "folder": target["folder"], "overwrite": "false"}, files, progress)
        request = Request(library.source.config.base_url + "/api/upload", data=body,
                          headers={"Authorization": "Bearer " + token,
                                   "Content-Type": "multipart/form-data; boundary=" + body.boundary,
                                   "Content-Length": str(body.length), "Accept-Encoding": "identity"}, method="POST")
        try:
            with library.source.opener.open(request, timeout=60) as response:
                if response.status != 200:
                    raise SynthesisError("Audiobookshelf upload result is uncertain")
        except HTTPError as error:
            status = error.code
            error.close()
            raise SynthesisError("Audiobookshelf upload returned HTTP " + str(status) + "; verify before retrying") from None
        except (OSError, URLError, HTTPException):
            raise SynthesisError("Audiobookshelf upload interrupted; verify before retrying") from None
    library.authorized(action)


def find_index(library, target, record, project):
    root = PurePosixPath(target["root"]) / directory_name(record)
    endpoint = "/api/libraries/" + identifier(target["library"])
    matches = []
    deadline = time.monotonic() + 60
    for page in range(100):
        if time.monotonic() >= deadline:
            return {"state": "inconclusive"}
        data = library.get_json(endpoint + f"/items?limit=100&page={page}&minified=1&collapseseries=0")
        if not isinstance(data, dict):
            return {"state": "inconclusive"}
        rows, total = data.get("results"), data.get("total")
        if (not isinstance(rows, list) or len(rows) > 100 or type(total) is not int or total < 0
                or not all(isinstance(row, dict) for row in rows)):
            return {"state": "inconclusive"}
        matches.extend(row for row in rows if row.get("path") == str(root))
        if len(matches) > 1:
            return {"state": "conflict"}
        if (page + 1) * 100 >= total:
            break
        if len(rows) != 100:
            return {"state": "inconclusive"}
    else:
        return {"state": "inconclusive"}
    if not matches:
        return {"state": "not_indexed"}
    item_id = identifier(matches[0]["id"])
    item = library.get_json("/api/items/" + item_id + "?expanded=1")
    if (not isinstance(item, dict) or item.get("id") != item_id or item.get("libraryId") != target["library"]
            or item.get("path") != str(root) or item.get("isMissing") is not False or item.get("isInvalid") is not False):
        return {"state": "conflict"}
    state = verify_grouped_item(library, item_id, item, root, record, project)
    if state != "indexed":
        return {"state": state}
    result = {"state": "indexed", "item_id": item_id, "url": target["server"] + "/item/" + item_id}
    if record.get("production_acceptance") is False:
        tags = item.get("media", {}).get("tags")
        result["derived_tag"] = ("confirmed" if DERIVED_TAG in tags else "missing") if (
            isinstance(tags, list) and all(isinstance(tag, str) for tag in tags)) else "unknown"
    return result


OBSERVATIONS = {"indexed", "not_indexed", "incomplete", "conflict", "inconclusive"}


def observation_path(config, job):
    return receipt_path(config, job).with_name("index-observation.json")


def read_observation(config, receipt):
    path = observation_path(config, receipt["job_id"])
    if not path.exists() and not path.is_symlink():
        return None
    row = read_object(path, 16384)
    if (not isinstance(row, dict) or set(row) != {"schema", "job_id", "book_id", "target_key",
                                                  "state", "item_id", "checked_at", "observation_id"}
            or row["schema"] != "fitbaus.narrator-index-observation/v1"
            or row["job_id"] != receipt["job_id"] or row["book_id"] != receipt["book_id"]
            or row["target_key"] != sha(canonical(receipt["target"]))
            or row["state"] not in OBSERVATIONS
            or type(row["checked_at"]) is not int or row["checked_at"] <= 0
            or (identifier(row["item_id"]) != row["item_id"] if row["state"] == "indexed" else row["item_id"] is not None)
            or seal({k: v for k, v in row.items() if k != "observation_id"}, "observation_id") != row):
        raise SynthesisError("Invalid Audiobookshelf index observation")
    return row


def write_observation(config, receipt, result):
    state = result["state"]
    if state not in OBSERVATIONS:
        raise SynthesisError("Invalid index result")
    row = seal({"schema": "fitbaus.narrator-index-observation/v1",
                "job_id": receipt["job_id"], "book_id": receipt["book_id"],
                "target_key": sha(canonical(receipt["target"])), "state": state,
                "item_id": identifier(result["item_id"]) if state == "indexed" else None,
                "checked_at": int(time.time())}, "observation_id")
    path = observation_path(config, receipt["job_id"])
    if path.is_symlink():
        raise SynthesisError("Invalid index observation destination")
    atomic_bytes(path, canonical(row))


def check_api_index(config, library, job, book_id):
    receipt = api_receipt(config, job, book_id)
    if receipt is None:
        raise SynthesisError("No API delivery receipt")
    target = receipt["target"]
    if resolve_destination(library, sha(canonical(target)), require_upload=False) != target:
        raise SynthesisError("Audiobookshelf destination changed")
    record, _ = retained_record(config, job)
    if record["book_id"] != book_id:
        raise SynthesisError("Audiobook changed")
    project, _ = read_project(config, receipt["project_id"])
    if project["plan_sha256"] != record["plan_sha256"]:
        raise SynthesisError("Saved EPUB does not match narrated plan")
    result = find_index(library, target, record, project)
    if result["state"] == "indexed":
        receipt = write_receipt(config, job, book_id, receipt["project_id"], target, "indexed")
    write_observation(config, receipt, result)
    return result


def deliver_api(config, library, job, book_id, project_id, target, progress=None):
    receipt = prepare_delivery(config, job, book_id, project_id, target)
    if resolve_destination(library, sha(canonical(target))) != target:
        raise SynthesisError("Audiobookshelf destination changed")
    record, _ = record_for(config, job)
    if record["book_id"] != book_id:
        raise SynthesisError("Audiobook changed")
    project, raw = read_project(config, project_id)
    if project["plan_sha256"] != record["plan_sha256"]:
        raise SynthesisError("Saved EPUB does not match narrated plan")
    if receipt["state"] != "pending":
        result = check_api_index(config, library, job, book_id)
        return {"state": result["state"], "bundle": True}
    existing = post_json(library, "/api/filesystem/pathexists",
                         {"directory": directory_name(record), "folderPath": target["root"]})
    if existing.get("exists") is not False:
        write_receipt(config, job, book_id, project_id, target, "uncertain")
        result = check_api_index(config, library, job, book_id)
        return {"state": result["state"], "bundle": True}
    with open_verified(config, job, record)[0] as stream:
        write_receipt(config, job, book_id, project_id, target, "uncertain")
        recovery.reserve(receipt_path(config, job).parent, book_id, target, int(time.time()))
        upload(library, target, record, raw, stream, record["m4b_bytes"], progress)
    write_receipt(config, job, book_id, project_id, target, "transferred")
    return {"state": "transferred", "bundle": True}


def recover_uncertain(config, library, job, book_id, *, can_upload, now, index_state):
    receipt = api_receipt(config, job, book_id)
    if receipt is None or receipt["state"] != "uncertain":
        return index_state
    folder = receipt_path(config, job).parent
    target = receipt["target"]
    record, _ = record_for(config, job)
    if record["book_id"] != book_id:
        raise SynthesisError("Audiobook changed")
    state = recovery.classify(folder, book_id, target, record, library, index_state, now,
                              can_upload=can_upload)
    if state != "retry":
        return state
    if resolve_destination(library, sha(canonical(target))) != target:
        raise SynthesisError("Audiobookshelf destination changed")
    project, raw = read_project(config, receipt["project_id"])
    if project["plan_sha256"] != record["plan_sha256"]:
        raise SynthesisError("Saved EPUB does not match narrated plan")
    with open_verified(config, job, record)[0] as stream:
        if post_json(library, "/api/filesystem/pathexists",
                     {"directory": directory_name(record), "folderPath": target["root"]}).get("exists") is not False:
            return "occupied"
        if not recovery.supported(library):
            return "upgrade_required"
        recovery.mark_retry(folder, book_id, target, now)
        upload(library, target, record, raw, stream, record["m4b_bytes"])
    write_receipt(config, job, book_id, receipt["project_id"], target, "transferred")
    return "transferred"


def api_summary(config, job, book_id):
    try:
        receipt = api_receipt(config, job, book_id)
        if receipt is None:
            return None
        observation = read_observation(config, receipt)
        return {"state": receipt["state"], "key": sha(canonical(receipt["target"])),
                "observation": None if observation is None else
                {key: observation[key] for key in ("state", "item_id", "checked_at")}}
    except (OSError, ValueError, TypeError, RecursionError):
        return {"state": "invalid", "key": None}
