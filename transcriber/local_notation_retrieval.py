import base64
import hashlib

from .audiobookshelf import SourceError
from .jobs import QueueError
from .notation_scheduler import Demand, authorized
from .notation_window import digest, validate_payload
from .stem.notation_render import renderer_identity
from .visual_delivery import DeliveryError, canonical, png_dimensions

SCHEMA = "fitbaus.job-notation-window/v1"
MAX_MANIFEST_BYTES = 1024 * 1024


class LocalNotationRetrieval:
    def __init__(self, identity=renderer_identity):
        self.identity = identity

    def resolve(self, runner, scheduler, job_id, token, window_sha256, guard):
        if not authorized(guard):
            raise SourceError("unauthorized")
        job = runner.load_job(job_id)
        manifest = runner._authorize(job, token)
        if job.state != "ready":
            raise QueueError("job_not_ready")
        if runner.prepared is not None:
            selected = runner.prepared.find_prepared(job.spec, runner.engine.config)
            if selected is not None and selected.spec.id != job.spec.id:
                raise QueueError("notation_candidate_changed")
        evidence = scheduler.evidence(Demand(job.spec, manifest.duration_ms, 0, None))
        if evidence.current.sha256 != window_sha256:
            raise QueueError("notation_candidate_changed")
        if not authorized(guard):
            raise SourceError("unauthorized")
        return job, evidence

    def retrieve(self, runner, scheduler, token, job_id, window_sha256, *,
                 candidate_id=None, image_id=None, guard=None, offer=None):
        job, evidence = self.resolve(runner, scheduler, job_id, token, window_sha256, guard)
        binding = evidence.binding(self.identity())
        key = digest(canonical(binding))
        value = scheduler.cache.get(key)
        if value is not None:
            raw = validate_payload(value, evidence, binding)
            actual_candidate = digest(raw)
        else:
            actual_candidate = None
        if candidate_id is not None and candidate_id != actual_candidate:
            raise QueueError("notation_candidate_changed")
        current, latest = self.resolve(runner, scheduler, job_id, token, window_sha256, guard)
        if latest.binding(self.identity()) != binding or current.spec != job.spec:
            raise QueueError("notation_candidate_changed")
        common = {"schema": SCHEMA, "job_id": job_id,
                  "source_id": job.spec.identity.source_id, "item_id": job.spec.identity.item_id,
                  "audio_revision": job.spec.identity.audio_revision, "profile": job.spec.profile,
                  "window_sha256": window_sha256, "duration_ms": evidence.duration_ms,
                  "window_start_ms": job.spec.start_ms, "window_end_ms": job.spec.end_ms,
                  "cue_count": len(evidence.current.window.cues), "playback_qualified": False}
        if value is None:
            if image_id is not None:
                raise QueueError("notation_not_found")
            if offer is not None:
                offer(job, evidence.duration_ms, guard)
            return {**common, "state": "pending", "available": False}
        if image_id is not None:
            image = next((row for row in value["pngs"] if row["png_sha256"] == image_id), None)
            if image is None:
                raise QueueError("notation_not_found")
            raw = base64.b64decode(image["payload_base64"], validate=True)
            if (len(raw) != image["size"] or hashlib.sha256(raw).hexdigest() != image_id
                    or png_dimensions(raw) != (image["width"], image["height"])):
                raise DeliveryError("Invalid local notation PNG")
            return raw
        result = {**common, "state": "local_preview", "available": bool(value["annotations"]),
                  "candidate_id": actual_candidate, "policy": binding["policy"],
                  "render_qualified": False, "edition_verified": False,
                  "annotations": [{k: row[k] for k in ("annotation_index", "start_ms", "end_ms",
                                                       "spans", "png_sha256", "rule")}
                                  for row in value["annotations"]],
                  "images": [{k: row[k] for k in ("png_sha256", "width", "height", "size")}
                             for row in value["pngs"]]}
        if len(canonical(result)) > MAX_MANIFEST_BYTES:
            raise DeliveryError("Local notation manifest exceeds size limit")
        return result
