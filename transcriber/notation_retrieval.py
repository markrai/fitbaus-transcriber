import base64
import hashlib
import time

from .audiobookshelf import SourceError
from .background import BookJob, HEAVY_MODEL, heavy_profile
from .contract import MAX_WINDOW_MS
from .jobs import QueueError
from .notation_delivery import validate_candidate, verify_transcript
from .visual_delivery import DeliveryError, MAX_CANDIDATE_BYTES, canonical, digest, png_dimensions

MANIFEST_SCHEMA = "fitbaus.notation-window/v1"
CACHE_SECONDS = 60
MAX_MANIFEST_BYTES = 1024 * 1024


class NotationRetrieval:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.snapshot = None

    @staticmethod
    def current_key(db, job):
        row = db.execute("""
            SELECT b.touched,n.candidate_id,n.payload_bytes,length(n.payload) AS actual_bytes
            FROM notation_candidates n JOIN books b ON b.id=n.parent_id
            WHERE b.id=? AND b.model=? AND b.profile=? AND b.source_id=? AND b.item_id=?
              AND b.revision=? AND b.duration_ms=? AND b.start_ms=0
              AND b.cursor_ms=b.duration_ms AND b.state='completed'
        """, (job.id, job.model, job.profile, job.identity.source_id, job.identity.item_id,
              job.identity.audio_revision, job.duration_ms)).fetchone()
        if row is None:
            return None
        if (type(row["payload_bytes"]) is not int
                or not 0 < row["payload_bytes"] <= MAX_CANDIDATE_BYTES
                or row["actual_bytes"] != row["payload_bytes"]):
            raise DeliveryError("Invalid staged notation size")
        return job.id, row["touched"], digest(row["candidate_id"]), row["payload_bytes"]

    def load(self, store, job, config, candidate_id):
        now = self.clock()
        with store.transaction() as db:
            key = self.current_key(db, job)
            if key is None:
                self.snapshot = None
                if candidate_id is not None:
                    raise QueueError("notation_not_found")
                return None
            if candidate_id is not None and key[2] != candidate_id:
                raise QueueError("notation_candidate_changed")
            if self.snapshot is not None and self.snapshot[0] == key and now < self.snapshot[1]:
                return self.snapshot
            self.snapshot = None
            raw = db.execute("SELECT payload FROM notation_candidates WHERE parent_id=?",
                             (job.id,)).fetchone()[0]
            value, stored_job = validate_candidate(raw, key[2], config)
            if stored_job != job:
                raise DeliveryError("Staged notation parent mismatch")
            verify_transcript(db, job, value)
        windows = {row["start_ms"]: row for row in value["source_windows"]}
        annotations = {}
        for row in value["annotations"]:
            annotations.setdefault(row["window_start_ms"], []).append(row)
        images = {row["png_sha256"]: row for row in value["pngs"]}
        self.snapshot = (key, now + CACHE_SECONDS, value, windows, annotations, images)
        return self.snapshot

    def retrieve(self, store, source, config, token, item_id, revision, *,
                 window_start, candidate_id=None, image_id=None, guard=None):
        manifest = source.manifest(item_id, token)
        identity = manifest.identity
        duration = manifest.duration_ms
        if identity.item_id != item_id or identity.audio_revision != revision:
            raise SourceError("stale_revision")
        if (type(window_start) is not int or not 0 <= window_start < duration
                or window_start % MAX_WINDOW_MS):
            raise QueueError("notation_not_found")
        job = BookJob(identity, HEAVY_MODEL, heavy_profile(config), duration,
                      0, duration, "completed", None)
        snapshot = self.load(store, job, config, candidate_id)
        current = source.manifest(item_id, token)
        if current.identity != identity or current.duration_ms != duration:
            raise SourceError("stale_revision")
        if guard is not None and not guard():
            raise SourceError("unauthorized")
        with store.transaction() as db:
            if self.current_key(db, job) != (snapshot[0] if snapshot is not None else None):
                self.snapshot = None
                raise QueueError("notation_candidate_changed")
        common = {"schema": MANIFEST_SCHEMA, "source_id": identity.source_id, "item_id": item_id,
                  "audio_revision": revision, "window_start_ms": window_start,
                  "window_end_ms": min(window_start + MAX_WINDOW_MS, duration),
                  "playback_qualified": False}
        if snapshot is None:
            return {**common, "state": "unavailable", "available": False}
        key, _, value, windows, annotations, images = snapshot
        rows = annotations.get(window_start, ())
        references = {row["png_sha256"] for row in rows}
        if image_id is not None:
            if image_id not in references:
                raise QueueError("notation_not_found")
            image = images[image_id]
            raw = base64.b64decode(image["payload_base64"], validate=True)
            if (len(raw) != image["size"] or hashlib.sha256(raw).hexdigest() != image_id
                    or png_dimensions(raw) != (image["width"], image["height"])):
                raise DeliveryError("Invalid staged notation PNG")
            return raw
        result = {
            **common, "state": "staged_preview", "available": bool(rows),
            "candidate_id": key[2], "duration_ms": duration, "profile": job.profile,
            "transcript_sha256": value["identity"]["transcript_sha256"],
            "window_sha256": windows[window_start]["sha256"],
            "cue_count": windows[window_start]["cue_count"],
            "policy": value["policy"], "render_qualified": False, "edition_verified": False,
            "annotations": [{k: row[k] for k in ("annotation_index", "start_ms", "end_ms", "spans",
                                                "png_sha256", "rule")} for row in rows],
            "images": [{k: images[image_id][k] for k in ("png_sha256", "width", "height", "size")}
                       for image_id in sorted(references)],
        }
        if len(canonical(result)) > MAX_MANIFEST_BYTES:
            raise DeliveryError("Notation window manifest exceeds size limit")
        return result
