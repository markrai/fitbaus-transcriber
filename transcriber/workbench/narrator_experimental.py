import os
from pathlib import Path
import shutil
import stat

from transcriber import narrator_policy, narrator_preview
from transcriber.narrator_synthesis import MAX_AUDIO_BYTES, MAX_JSON_BYTES, SynthesisError, is_digest, read_object, seal
from .audiobook import MAX_FFMPEG_BYTES, file_digest
from .audiobook_delivery import delivery_root, destination_identity


FOLDER = "fitbaus-narrator-experimental-previews"
AUDIO = "EXPERIMENTAL-PREVIEW.m4b"
NOTES = "LISTENING-NOTES.md"
MIN_FREE = 256 * 1024 * 1024


def supports(policy):
    value = narrator_policy.REGISTRY.get(policy)
    return value is not None and value["verification"]["name"] == "risk-v3"


def destination(config, job_id, *, create=False):
    if not is_digest(job_id):
        raise SynthesisError("Invalid experimental preview job identity")
    work = Path(config["work_dir"])
    root = work.parent / FOLDER
    if not work.is_absolute() or work.is_symlink() or getattr(work, "is_junction", lambda: False)():
        raise SynthesisError("Invalid experimental preview workspace")
    for path in (root, *root.parents):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise SynthesisError("Experimental preview storage cannot use linked folders")
    if root.resolve().is_relative_to(narrator_preview.ROOT) or root.resolve().is_relative_to(work.resolve()):
        raise SynthesisError("Experimental preview storage must be separate from the workspace and repository")
    if destination_identity() is not None:
        library = delivery_root(config)
        if root.resolve().is_relative_to(library) or library.is_relative_to(root.resolve()):
            raise SynthesisError("Experimental previews must not be stored in the Audiobookshelf destination")
    if create:
        root.mkdir(mode=0o700, parents=False, exist_ok=True)
    target = root / job_id
    if target.is_symlink() or getattr(target, "is_junction", lambda: False)():
        raise SynthesisError("Invalid experimental preview directory")
    return target


def manifest(config, job_id, plan_sha256, preview_id=None):
    directory = destination(config, job_id)
    record = read_object(directory / "preview.json", MAX_JSON_BYTES)
    if (not isinstance(record, dict) or record.get("schema") != narrator_preview.SCHEMA
            or record.get("experimental") is not True or record.get("accepted") is not False
            or record.get("synthesis_qualified") is not False or record.get("verifier_qualified") is not False
            or record["job"]["job_id"] != job_id or record["plan_sha256"] != plan_sha256
            or not is_digest(record.get("preview_id"))
            or (preview_id is not None and record["preview_id"] != preview_id)
            or record["audio"]["file"] != AUDIO or not is_digest(record["audio"]["sha256"])
            or type(record["audio"]["bytes"]) is not int or not 0 < record["audio"]["bytes"] <= MAX_FFMPEG_BYTES
            or seal({key: value for key, value in record.items() if key != "preview_id"}, "preview_id") != record):
        raise SynthesisError("Experimental preview manifest failed verification")
    return directory, record


def open_audio(config, job_id, plan_sha256, preview_id):
    directory, record = manifest(config, job_id, plan_sha256, preview_id)
    path = directory / AUDIO
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != record["audio"]["bytes"]:
        raise SynthesisError("Experimental preview audio failed verification")
    stream = path.open("rb")
    try:
        digest, size = file_digest(stream)
        if (digest, size) != (record["audio"]["sha256"], record["audio"]["bytes"]):
            raise SynthesisError("Experimental preview audio changed")
        stream.seek(0)
        return stream, size
    except BaseException:
        stream.close()
        raise


def listening_notes(config, job_id, plan_sha256, preview_id):
    directory, record = manifest(config, job_id, plan_sha256, preview_id)
    expected = narrator_preview.notes(record).encode("utf-8")
    path = directory / NOTES
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != len(expected):
        raise SynthesisError("Experimental preview notes failed verification")
    with path.open("rb") as stream:
        if stream.read(len(expected) + 1) != expected:
            raise SynthesisError("Experimental preview notes changed")
    return expected


def prepare(book, ffmpeg):
    config, plan, job_id = book["config"], book["plan"], book["job_id"]
    out = destination(config, job_id, create=True)
    if not out.exists():
        upper = min(MAX_FFMPEG_BYTES, plan["segment_count"] * (MAX_AUDIO_BYTES + 48000))
        if shutil.disk_usage(out.parent).free < 3 * upper + MIN_FREE:
            raise SynthesisError("Not enough free disk space for experimental preview assembly")
        narrator_preview.build(Path(config["work_dir"]), book["source"], plan, out, ffmpeg=ffmpeg,
                               epub=book["epub_raw"])
    _, record = manifest(config, job_id, plan["plan_sha256"])
    stream, _ = open_audio(config, job_id, plan["plan_sha256"], record["preview_id"])
    stream.close()
    listening_notes(config, job_id, plan["plan_sha256"], record["preview_id"])
    return {"state": "ready", "preview_id": record["preview_id"], "seconds": record["seconds"],
            "counts": record["counts"], "needs_review": record["job"]["needs_review"]}
