import base64
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import os

from .coordinator import checkpoint_directory, read_window, MAX_BOOK_MS
from transcriber.contract import AudioIdentity, MAX_WINDOW_MS
from transcriber.enrichment.epub_alignment import MAX_CUES, MAX_TRANSCRIPT_BYTES
from transcriber.enrichment.epub_delivery import SCHEMA, POLICY, MAX_ASSETS, MAX_PNG, MAX_TOTAL_PNG, read_source, png_dimensions
from transcriber.enrichment.epub_enrichment import DIGEST, MAX_ARTIFACT_BYTES, MAX_STORE_FILES, canonical


class ReviewError(ValueError):
    pass


STATES = ("correct", "incorrect", "unreviewed")
MAX_REVIEW_BYTES = 128 * 1024


def require_digest(value):
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ReviewError("Invalid artifact or image ID")
    return value


def read_bounded(path, limit):
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        raise ReviewError("Local review input unavailable")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ReviewError("Local review input exceeds size limit")
    return raw


def load_cues(root, provenance):
    identity = AudioIdentity(provenance["source_id"], provenance["item_id"], provenance["audio_revision"])
    duration = provenance["duration_ms"]
    if not 0 < duration <= MAX_BOOK_MS:
        raise ReviewError("Invalid narration duration")
    directory = checkpoint_directory(root, identity, provenance["profile"])
    digest = hashlib.sha256()
    total = 0
    cues = []
    for start in range(0, duration, MAX_WINDOW_MS):
        path = directory / f"{start}.json"
        if directory.is_symlink() or directory.parent.is_symlink() or path.is_symlink():
            raise ReviewError("Invalid narration checkpoint path")
        try:
            window = read_window(path, identity, start, min(start + MAX_WINDOW_MS, duration))
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            raise ReviewError("Complete matching local narration checkpoints required") from None
        raw = canonical(window) + b"\n"
        total += len(raw)
        if total > MAX_TRANSCRIPT_BYTES or len(cues) + len(window["cues"]) > MAX_CUES:
            raise ReviewError("Narration exceeds review limits")
        digest.update(raw)
        cues.extend(window["cues"])
    if digest.hexdigest() != provenance["transcript_sha256"]:
        raise ReviewError("Narration digest does not match delivery")
    return cues


def read_delivery_bytes(root, artifact_id):
    require_digest(artifact_id)
    return read_bounded(root / "delivery" / (artifact_id + ".json"), MAX_ARTIFACT_BYTES)


def load_delivery(root, artifact_id, *, raw=None):
    require_digest(artifact_id)
    if raw is None:
        raw = read_delivery_bytes(root, artifact_id)
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_ARTIFACT_BYTES:
        raise ReviewError("Invalid delivery size")
    if hashlib.sha256(raw).hexdigest() != artifact_id:
        raise ReviewError("Delivery artifact digest mismatch")
    try:
        delivery = json.loads(raw)
        if (canonical(delivery) != raw or delivery["schema"] != SCHEMA or delivery["render_policy"] != POLICY
                or any(delivery[key] is not False for key in
                       ("edition_verified", "render_qualified", "playback_qualified"))):
            raise ReviewError("Unsupported review artifact")
        source, _ = read_source(root, delivery["source_artifact_id"])
        if delivery["identity"] != source["identity"] or delivery["timing_policy"] != source["timing_policy"]:
            raise ReviewError("Delivery provenance mismatch")
        images = {}
        total = 0
        if len(delivery["pngs"]) > MAX_ASSETS:
            raise ReviewError("Too many delivery images")
        for row in delivery["pngs"]:
            key = require_digest(row["png_sha256"])
            size = row["size"]
            if type(size) is not int or not 0 < size <= MAX_PNG:
                raise ReviewError("Invalid delivery image size")
            payload = base64.b64decode(row["payload_base64"], validate=True)
            total += len(payload)
            if (len(payload) != size or total > MAX_TOTAL_PNG or key in images
                    or hashlib.sha256(payload).hexdigest() != key
                    or png_dimensions(payload) != (row["width"], row["height"])):
                raise ReviewError("Invalid delivery image")
            images[key] = payload
        cues = load_cues(root, source["identity"])
        if len(cues) != source["summary"]["cue_count"]:
            raise ReviewError("Narration cue count mismatch")
        rows = {}
        used = set()
        source_images = {}
        previous = -1
        for row in delivery["occurrences"]:
            index = row["occurrence_index"]
            if type(index) is not int or not previous < index < len(source["occurrences"]):
                raise ReviewError("Invalid review occurrence index")
            previous = index
            origin = source["occurrences"][index]
            evidence = origin["evidence"]
            key = require_digest(row["png_sha256"])
            asset = row["source_asset_id"]
            if (key not in images or evidence is None or asset != origin["asset_id"]
                    or source_images.get(asset, key) != key
                    or any(row[field] != evidence[field] for field in ("earliest_ms", "latest_ms", "method"))):
                raise ReviewError("Delivery occurrence does not match enrichment")
            indices = evidence["cue_indices"]
            if (any(type(i) is not int or not 0 <= i < len(cues) for i in indices)
                    or cues[indices[0]]["start_ms"] != row["earliest_ms"]
                    or cues[indices[-1]]["end_ms"] != row["latest_ms"]
                    or any(cues[i]["end_ms"] > cues[i + 1]["start_ms"]
                           for i in range(indices[0], indices[-1]))):
                raise ReviewError("Supporting narration bounds disagree")
            source_images[asset] = key
            used.add(key)
            rows[index] = {**row, "cue_indices": indices, "spine_index": origin["spine_index"],
                           "ebook_word_position": origin["ebook_word_position"]}
        summary = delivery["summary"]
        withheld = len(source["occurrences"]) - len(rows)
        reasons = summary["withheld_reasons"]
        if (used != set(images) or summary["candidate_count"] != len(rows)
                or summary["unique_png_count"] != len(images) or summary["withheld_count"] != withheld
                or not isinstance(reasons, dict) or any(type(n) is not int or n <= 0 for n in reasons.values())
                or sum(reasons.values()) != withheld):
            raise ReviewError("Delivery summary disagrees")
        return delivery["identity"], summary, images, rows, cues
    except ReviewError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError, RecursionError):
        raise ReviewError("Invalid local delivery or enrichment contract") from None


def stage_retained_delivery(root, library, server, profile, artifact_id, *, expected_item=None):
    raw = read_delivery_bytes(root, artifact_id)
    identity, summary, _, _, _ = load_delivery(root, artifact_id, raw=raw)
    if (identity["source_id"] != library.source.config.source_id or identity["profile"] != profile
            or (expected_item is not None and identity["item_id"] != expected_item)):
        raise ReviewError("Delivery does not match the configured source, profile or selected book")
    count = summary["candidate_count"]
    if not count:
        raise ReviewError("No synchronized visuals to stage")

    def transfer(token):
        current = library.source.manifest(identity["item_id"], token)
        expected = AudioIdentity(identity["source_id"], identity["item_id"], identity["audio_revision"])
        if current.identity != expected or current.duration_ms != identity["duration_ms"]:
            raise ReviewError("Audio revision changed; prepare a new delivery artifact")
        return server.stage_visuals(token, artifact_id, raw, identity, count)

    return library.authorized(transfer)


class VisualReview:
    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.Lock()
        self.active = None

    def list(self):
        directory = self.root / "delivery"
        if not directory.exists():
            return {"artifacts": []}
        if directory.is_symlink() or not directory.is_dir():
            raise ReviewError("Invalid delivery directory")
        paths = []
        for path in directory.glob("*.json"):
            if path.is_symlink() or not path.is_file() or not DIGEST.fullmatch(path.stem):
                raise ReviewError("Invalid delivery directory entry")
            paths.append(path)
            if len(paths) > MAX_STORE_FILES:
                raise ReviewError("Delivery store exceeds review limit")
        return {"artifacts": [path.stem for path in sorted(paths, key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)]}

    def review_path(self, artifact_id):
        return self.root / "review" / (require_digest(artifact_id) + ".json")

    def read_ratings(self, artifact_id, rows):
        path = self.review_path(artifact_id)
        if path.parent.is_symlink() or path.is_symlink():
            raise ReviewError("Invalid review storage path")
        if not path.exists():
            return {}
        try:
            value = json.loads(read_bounded(path, MAX_REVIEW_BYTES))
            if (set(value) != {"schema", "artifact_id", "ratings"}
                    or value["schema"] != "fitbaus.visual-review/v1" or value["artifact_id"] != artifact_id
                    or not isinstance(value["ratings"], dict)):
                raise ValueError()
            ratings = value["ratings"]
            indices = {str(index) for index in rows}
            if any(key not in indices or state not in STATES[:2]
                   for key, state in ratings.items()):
                raise ValueError()
            return ratings
        except (ValueError, TypeError, KeyError, RecursionError):
            raise ReviewError("Invalid saved visual review") from None

    def open(self, artifact_id):
        with self.lock:
            identity, summary, images, rows, cues = load_delivery(self.root, artifact_id)
            ratings = self.read_ratings(artifact_id, rows)
            self.active = (artifact_id, images, rows, cues, ratings)
            return {"artifact_id": artifact_id, "item_id": identity["item_id"],
                    "source_id": identity["source_id"], "file_id": identity["file_id"],
                    "summary": summary, "occurrences": [
                        {**{key: row[key] for key in ("occurrence_index", "png_sha256", "earliest_ms", "latest_ms", "method")},
                         "rating": ratings.get(str(index), "unreviewed")}
                        for index, row in rows.items()]}

    def session(self, artifact_id):
        require_digest(artifact_id)
        if self.active is None or self.active[0] != artifact_id:
            raise ReviewError("Open this delivery artifact first")
        return self.active[1:]

    def image(self, artifact_id, digest):
        with self.lock:
            images, _, _, _ = self.session(artifact_id)
            key = require_digest(digest)
            if key not in images:
                raise ReviewError("Unknown review image")
            return images[key]

    def detail(self, artifact_id, index):
        with self.lock:
            _, rows, cues, ratings = self.session(artifact_id)
            if type(index) is not int or index not in rows:
                raise ReviewError("Unknown review occurrence")
            indices = rows[index]["cue_indices"]
            return {"occurrence_index": index, "rating": ratings.get(str(index), "unreviewed"),
                    "spine_index": rows[index]["spine_index"],
                    "ebook_word_position": rows[index]["ebook_word_position"],
                    "cues": [{**cues[i], "supporting": i in indices}
                             for i in range(max(0, indices[0] - 2), min(len(cues), indices[-1] + 3))]}

    def rate(self, artifact_id, index, state):
        with self.lock:
            images, rows, cues, ratings = self.session(artifact_id)
            if type(index) is not int or index not in rows or state not in STATES:
                raise ReviewError("Invalid review classification")
            updated = dict(ratings)
            if state == "unreviewed":
                updated.pop(str(index), None)
            else:
                updated[str(index)] = state
            path = self.review_path(artifact_id)
            if path.parent.is_symlink() or path.is_symlink():
                raise ReviewError("Invalid review storage path")
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists() and sum(1 for _ in path.parent.glob("*.json")) >= MAX_STORE_FILES:
                raise ReviewError("Visual review store is full")
            raw = canonical({"schema": "fitbaus.visual-review/v1", "artifact_id": artifact_id, "ratings": updated})
            if len(raw) > MAX_REVIEW_BYTES:
                raise ReviewError("Visual review exceeds storage limit")
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                    temporary = Path(stream.name)
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            self.active = (artifact_id, images, rows, cues, updated)
            return {"occurrence_index": index, "rating": state}
