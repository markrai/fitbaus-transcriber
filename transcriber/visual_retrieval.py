import base64
import hashlib
import hmac
import secrets
import time

from .audiobookshelf import SourceError
from .background import BookJob, HEAVY_MODEL, heavy_profile
from .jobs import QueueError
from .visual_delivery import (DeliveryError, MAX_CANDIDATE_BYTES, digest, validate_candidate,
                              verify_transcript, png_dimensions)


MANIFEST_SCHEMA = "fitbaus.visual-manifest/v1"
CACHE_SECONDS = 60


class VisualRetrieval:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.secret = secrets.token_bytes(32)
        self.snapshot = None
        self.proof = None

    @staticmethod
    def parent(manifest, config):
        return BookJob(manifest.identity, HEAVY_MODEL, heavy_profile(config), manifest.duration_ms,
                       0, manifest.duration_ms, "completed", None)

    @staticmethod
    def current_key(db, job):
        row = db.execute("""
            SELECT b.touched,v.candidate_id,v.payload_bytes,length(v.payload) AS actual_bytes
            FROM visual_candidates v JOIN books b ON b.id=v.parent_id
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
            raise DeliveryError("Invalid staged visual size")
        return job.id, row["touched"], digest(row["candidate_id"]), row["payload_bytes"]

    def load(self, store, job, config, candidate_id):
        now = self.clock()
        with store.transaction() as db:
            key = self.current_key(db, job)
            if key is None:
                self.snapshot = self.proof = None
                if candidate_id is not None:
                    raise QueueError("visual_not_found")
                return None
            if candidate_id is not None and key[2] != candidate_id:
                raise QueueError("visual_candidate_changed")
            if self.snapshot is not None and self.snapshot[0] == key and now < self.snapshot[1]:
                return self.snapshot
            self.snapshot = self.proof = None
            raw = db.execute("SELECT payload FROM visual_candidates WHERE parent_id=?", (job.id,)).fetchone()[0]
            value, stored_job = validate_candidate(raw, key[2], config)
            if stored_job != job:
                raise DeliveryError("Staged visual parent mismatch")
            verify_transcript(db, job, value)
        self.snapshot = (key, now + CACHE_SECONDS, value,
                         {image["png_sha256"]: image for image in value["pngs"]})
        return self.snapshot

    def authorize(self, source, token, manifest, item_id, revision):
        current = source.manifest(item_id, token)
        if (current.identity.source_id != manifest.identity.source_id
                or current.identity.item_id != item_id
                or current.identity.audio_revision != revision
                or current.duration_ms != manifest.duration_ms):
            raise SourceError("stale_revision")

    def retrieve(self, store, source, config, token, item_id, revision, *,
                 candidate_id=None, image_id=None, guard=None):
        manifest = source.manifest(item_id, token)
        if manifest.identity.item_id != item_id or manifest.identity.audio_revision != revision:
            raise SourceError("stale_revision")
        job = self.parent(manifest, config)
        snapshot = self.load(store, job, config, candidate_id)
        if snapshot is None:
            if guard is not None and not guard():
                raise SourceError("unauthorized")
            return {"schema": MANIFEST_SCHEMA, "state": "unavailable", "available": False,
                    "source_id": manifest.identity.source_id, "item_id": item_id,
                    "audio_revision": revision, "playback_qualified": False}
        key, _, value, images = snapshot
        identity = value["identity"]
        file_id = identity["file_id"]
        metadata = source.epub_metadata(item_id, file_id, token)
        token_key = hmac.digest(self.secret, token.encode("ascii"), "sha256")
        now = self.clock()
        proof_key = (key, token_key, metadata)
        if (self.proof is None or self.proof[0] != proof_key or now >= self.proof[1]):
            self.proof = None
            verified = source.verify_epub(item_id, file_id, identity["epub_sha256"], token)
            if verified != metadata:
                raise SourceError("stale_revision")
            self.proof = (proof_key, self.clock() + CACHE_SECONDS)
        self.authorize(source, token, manifest, item_id, revision)
        if guard is not None and not guard():
            raise SourceError("unauthorized")
        with store.transaction() as db:
            if self.current_key(db, job) != key:
                self.snapshot = self.proof = None
                raise QueueError("visual_candidate_changed")
        if image_id is not None:
            image = images.get(image_id)
            if image is None:
                raise QueueError("visual_not_found")
            raw = base64.b64decode(image["payload_base64"], validate=True)
            if (len(raw) != image["size"] or hashlib.sha256(raw).hexdigest() != image_id
                    or png_dimensions(raw) != (image["width"], image["height"])):
                raise DeliveryError("Invalid staged PNG")
            return raw
        return {"schema": MANIFEST_SCHEMA, "state": "staged_preview", "available": True,
                "candidate_id": key[2], "source_id": identity["source_id"], "item_id": item_id,
                "audio_revision": revision, "file_id": file_id,
                "duration_ms": identity["duration_ms"], "profile": identity["profile"],
                "epub_sha256": identity["epub_sha256"], "transcript_sha256": identity["transcript_sha256"],
                "timing_policy": value["timing_policy"], "render_policy": value["render_policy"],
                "edition_verified": False, "render_qualified": False, "playback_qualified": False,
                "summary": value["summary"],
                "occurrences": [{k: row[k] for k in ("occurrence_index", "png_sha256", "earliest_ms",
                                                     "latest_ms", "method")} for row in value["occurrences"]],
                "images": [{k: image[k] for k in ("png_sha256", "width", "height", "size")}
                           for image in value["pngs"]]}
