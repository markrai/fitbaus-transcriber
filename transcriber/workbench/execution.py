from transcriber.audiobookshelf import SourceError
from transcriber.background import profile
from transcriber.contract import MAX_WINDOW_MS
from transcriber.jobs import QueueError
from transcriber.model import MODELS
import re


DIGEST = re.compile(r"[0-9a-f]{64}")


def manifest_for(background, source_id, item, token):
    manifest = background.runner.source.manifest(item, token)
    if (manifest.identity.source_id, manifest.identity.item_id) != (source_id, item):
        raise SourceError("not_found")
    return manifest


def describe_book(background, source_id, item, token):
    manifest = manifest_for(background, source_id, item, token)
    superior = background.store.superior_for_item(manifest, background.config)
    jobs = [background.status(job) for job in background.store.for_item(source_id, item)
            if job.identity == manifest.identity and job.duration_ms == manifest.duration_ms
            and job.model in MODELS and job.profile == profile(job.model, background.config)]
    models = []
    for name in MODELS:
        reason = "superior_transcript_available" if superior else None
        if reason is None:
            try:
                background.check_model(name, require_memory=False)
            except QueueError as error:
                reason = str(error)
        models.append({"id": name, "available": reason is None, "reason": reason})
    return {"item_id": item, "audio_revision": manifest.identity.audio_revision,
            "duration_ms": manifest.duration_ms, "window_ms": MAX_WINDOW_MS, "models": models, "jobs": jobs,
            "superior_transcript": superior}


def change_book(background, source_id, item, token, body, guard):
    if not isinstance(body, dict):
        raise ValueError("Invalid job request")
    action = body.get("action")
    field = "model" if action == "start" else "job_id"
    if (action not in ("start", "resume", "pause", "cancel")
            or set(body) != {"action", "audio_revision", field}
            or not isinstance(body["audio_revision"], str)
            or not DIGEST.fullmatch(body["audio_revision"])
            or not isinstance(body[field], str)):
        raise ValueError("Invalid job request")
    if action == "start" and body[field] not in MODELS:
        raise ValueError("Unsupported local model")
    if action != "start" and not DIGEST.fullmatch(body[field]):
        raise ValueError("Invalid job identity")
    manifest = manifest_for(background, source_id, item, token)
    if manifest.identity.audio_revision != body["audio_revision"]:
        raise SourceError("stale_revision")
    if not guard():
        raise SourceError("unauthorized")
    if action == "start":
        return background.submit(manifest.identity, body[field], token, guard=guard,
                                 preserve_active=True)
    job = background.store.get(body[field])
    if (job.identity != manifest.identity or job.duration_ms != manifest.duration_ms):
        raise SourceError("not_found")
    if job.model not in MODELS:
        raise QueueError("external_transcript_read_only")
    if job.profile != profile(job.model, background.config):
        raise QueueError("profile_changed")
    return background.action(job.id, token, action, guard=guard, preserve_active=True)
