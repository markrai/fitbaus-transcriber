import hashlib
import os
from pathlib import Path, PurePosixPath
import time

from transcriber.audiobookshelf import identifier, SourceError
from transcriber.narrator_synthesis import SynthesisError
from .audiobook_delivery import delivery_name, delivery_receipt, destination_identity
from .audiobook_library import record_for
from .audiobook_projects import read_project

LIBRARY_ENV = "FITBAUS_NARRATOR_ABS_LIBRARY_ID"
PATH_ENV = "FITBAUS_NARRATOR_ABS_CONTAINER_PATH"
PAGE_SIZE = 20
MAX_PAGES = 100
READBACK_SECONDS = 3600


def index_configuration():
    library_id = os.environ.get(LIBRARY_ENV)
    root = os.environ.get(PATH_ENV)
    if not library_id or not root:
        return None
    identifier(library_id)
    path = PurePosixPath(root)
    if (not path.is_absolute() or str(path) != root or root == "/"
            or ".." in path.parts or root.startswith("//") or "\\" in root
            or any(ord(c) < 32 for c in root)):
        raise SynthesisError("Invalid Audiobookshelf container path.")
    return library_id, path


def expected_item(config, job, book_id):
    receipt = delivery_receipt(config, job, book_id)
    if (receipt is None or receipt["state"] not in ("transferred", "audio_only")
            or receipt["destination_id"] != destination_identity()):
        raise SynthesisError("No matching completed delivery to the configured destination.")
    record, _ = record_for(config, job)
    if record["book_id"] != book_id:
        raise SynthesisError("Audiobook changed; refresh the library.")
    project, _ = read_project(config, receipt["project_id"])
    if project["plan_sha256"] != record["plan_sha256"]:
        raise SynthesisError("Saved EPUB does not match the narrated plan.")
    return receipt, record, project


def file_matches(row, path, size):
    if not isinstance(row, dict):
        return False
    metadata = row.get("metadata")
    return (isinstance(metadata, dict) and metadata.get("path") == str(path)
            and type(metadata.get("size")) is int and metadata["size"] == size)


def verify_grouped_item(library, item_id, item, item_path, record, project):
    media = item.get("media")
    if not isinstance(media, dict):
        return "incomplete"
    audio = media.get("audioFiles")
    ebook = media.get("ebookFile")
    if not isinstance(audio, list) or len(audio) != 1:
        return "incomplete"
    files = [(audio[0], item_path / "book.m4b", record["m4b_bytes"], record["m4b_sha256"]),
             (ebook, item_path / "source.epub", project["source_bytes"], project["source_sha256"])]
    checked = []
    for row, path, size, digest in files:
        if not file_matches(row, path, size) or row.get("exclude") or row.get("error"):
            return "incomplete"
        checked.append((identifier(row.get("ino")), size, digest))
    if checked[0][0] == checked[1][0]:
        return "conflict"
    for file_id, size, digest in checked:
        def verify(token):
            actual = hashlib.sha256()
            length = 0
            deadline = time.monotonic() + READBACK_SECONDS
            with library.source._get("/api/items/" + item_id + "/file/" + file_id, token) as response:
                for chunk in library.source._chunks(response, size, deadline):
                    length += len(chunk)
                    if length > size:
                        return False
                    actual.update(chunk)
            return length == size and actual.hexdigest() == digest

        if not library.authorized(verify):
            return "conflict"
    current = library.get_json("/api/items/" + item_id + "?expanded=1")
    if not isinstance(current, dict):
        return "inconclusive"
    if any(current.get(key) != item.get(key) for key in
           ("id", "libraryId", "path", "isMissing", "isInvalid", "mediaType")):
        return "conflict"
    current_media = current.get("media")
    if not isinstance(current_media, dict) or any(current_media.get(key) != media.get(key)
                                                  for key in ("audioFiles", "ebookFile")):
        return "inconclusive"
    return "indexed"


def confirm_index(library, library_id, root, receipt, record, project):
    legacy = receipt["state"] == "audio_only"
    name = delivery_name(record)
    item_path = root / (name if legacy else Path(name).stem)
    audio_path = item_path if legacy else item_path / "book.m4b"
    endpoint = "/api/libraries/" + identifier(library_id)
    details = library.get_json(endpoint)
    if (not isinstance(details, dict) or details.get("id") != library_id
            or details.get("mediaType") != "book" or not isinstance(details.get("folders"), list)
            or not any(isinstance(folder, dict) and folder.get("fullPath") == str(root)
                       for folder in details["folders"])):
        return {"state": "configuration_mismatch"}
    matches = []
    deadline = time.monotonic() + 30
    for page in range(MAX_PAGES):
        if time.monotonic() >= deadline:
            return {"state": "inconclusive"}
        data = library.get_json(endpoint + f"/items?limit={PAGE_SIZE}&page={page}&minified=1&collapseseries=0")
        if not isinstance(data, dict):
            return {"state": "inconclusive"}
        rows, total = data.get("results"), data.get("total")
        if (not isinstance(rows, list) or len(rows) > PAGE_SIZE or type(total) is not int
                or total < 0 or not all(isinstance(row, dict) for row in rows)):
            return {"state": "inconclusive"}
        matches.extend(row for row in rows if row.get("path") == str(item_path))
        if len(matches) > 1:
            return {"state": "conflict"}
        if (page + 1) * PAGE_SIZE >= total:
            break
        if len(rows) != PAGE_SIZE:
            return {"state": "inconclusive"}
    else:
        return {"state": "inconclusive"}
    if not matches:
        return {"state": "not_indexed"}
    item_id = identifier(matches[0].get("id"))
    item = library.get_json("/api/items/" + item_id + "?expanded=1")
    if (not isinstance(item, dict) or item.get("id") != item_id
            or item.get("libraryId") != library_id or item.get("path") != str(item_path)
            or item.get("isMissing") is not False or item.get("isInvalid") is not False):
        return {"state": "conflict"}
    media = item.get("media")
    if not isinstance(media, dict):
        return {"state": "incomplete"}
    audio = media.get("audioFiles")
    if (not isinstance(audio, list) or len(audio) != 1
            or not file_matches(audio[0], audio_path, record["m4b_bytes"])
            or audio[0].get("exclude") is True or audio[0].get("error")):
        return {"state": "incomplete"}
    if not legacy:
        state = verify_grouped_item(library, item_id, item, item_path, record, project)
        if state != "indexed":
            return {"state": state}
    return {"state": "indexed_audio_only" if legacy else "indexed",
            "item_id": item_id, "url": library.source.config.base_url + "/item/" + item_id}


def check_delivery_index(config, library, job, book_id):
    settings = index_configuration()
    if settings is None:
        return {"state": "not_configured"}
    receipt, record, project = expected_item(config, job, book_id)
    try:
        result = confirm_index(library, *settings, receipt, record, project)
    except SourceError as error:
        if error.code in ("unauthorized", "login_rejected"):
            return {"state": "sign_in"}
        return {"state": "unavailable"}
    except (ValueError, TypeError, KeyError, OSError):
        return {"state": "inconclusive"}
    if expected_item(config, job, book_id) != (receipt, record, project):
        return {"state": "inconclusive"}
    return result
