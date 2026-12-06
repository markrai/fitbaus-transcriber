import base64
import hashlib
import json
import re

from .audiobookshelf import SourceError, identifier
from .background import BookJob, HEAVY_MODEL, MAX_BOOK_MS, heavy_profile
from .contract import AudioIdentity, Cue, MAX_WINDOW_MS, TranscriptWindow
from .jobs import QueueError
from .visual_delivery import (
    DeliveryError, MAX_CANDIDATE_BYTES, MAX_CANDIDATES, MAX_STORE_BYTES,
    MAX_PNG, MAX_PNGS, MAX_TOTAL_PNG, MAX_WIDTH, MAX_HEIGHT, MAX_OCCURRENCES,
    canonical, digest, integer, png_dimensions, require_keys,
)

SCHEMA = "fitbaus.notation-annotation-candidate/v1"
RENDER_POLICY = "explicit-notation-transparent-f5f5f5/v1"
RULES = frozenset(("literal_expression", "mass_energy_recitation"))
POLICY_V1 = ("explicit-notation-v1", "explicit-ast-latex-v1", "explicit-narration-v1")
POLICY_V2 = ("explicit-notation-v2", "explicit-ast-latex-v1", "explicit-narration-v2")
POLICY_V3 = ("explicit-notation-v3", "explicit-ast-latex-v2", "explicit-narration-v3")
POLICY_V4 = ("explicit-notation-v4", "explicit-ast-latex-v3", "explicit-narration-v4")
POLICY_V5 = ("explicit-notation-v5", "explicit-ast-latex-v4", "explicit-narration-v5")
POLICY_V6 = ("explicit-notation-v6", "explicit-ast-latex-v5", "explicit-narration-v6")
POLICY_V7 = ("explicit-notation-v7", "explicit-ast-latex-v6", "explicit-narration-v7")
POLICY_V8 = ("explicit-notation-v8", "explicit-ast-latex-v7", "explicit-narration-v8")
POLICY_V9 = ("explicit-notation-v8", "explicit-ast-latex-v7", "explicit-narration-v9")
POLICY_V10 = ("explicit-notation-v9", "explicit-ast-latex-v8", "explicit-narration-v10")
POLICY_V11 = ("explicit-notation-v10", "explicit-ast-latex-v8", "explicit-narration-v11")
POLICY_V12 = ("explicit-notation-v11", "explicit-ast-latex-v9", "explicit-narration-v12")
POLICY_V13 = ("explicit-notation-v12", "explicit-ast-latex-v10", "explicit-narration-v13")
POLICY_V14 = ("explicit-notation-v12", "explicit-ast-latex-v10", "explicit-narration-v14")
POLICY_V15 = ("explicit-notation-v13", "explicit-ast-latex-v11", "explicit-narration-v15")
POLICY_V16 = ("explicit-notation-v14", "explicit-ast-latex-v11", "explicit-narration-v16")
POLICY_V17 = ("explicit-notation-v15", "explicit-ast-latex-v12", "explicit-narration-v17")
POLICY_V18 = ("explicit-notation-v16", "explicit-ast-latex-v12", "explicit-narration-v18")
POLICY_V19 = ("explicit-notation-v16", "explicit-ast-latex-v12", "explicit-narration-v19")
POLICY_V20 = ("explicit-notation-v17", "explicit-ast-latex-v12", "explicit-narration-v20")
POLICY_V21 = ("explicit-notation-v18", "explicit-ast-latex-v12", "explicit-narration-v21")
POLICY_V22 = ("explicit-notation-v19", "explicit-ast-latex-v12", "explicit-narration-v22")
POLICY_V23 = ("explicit-notation-v20", "explicit-ast-latex-v12", "explicit-narration-v23")
POLICY_V24 = ("explicit-notation-v21", "explicit-ast-latex-v12", "explicit-narration-v24")
POLICY_V25 = ("explicit-notation-v22", "explicit-ast-latex-v12", "explicit-narration-v25")
POLICY_V26 = ("explicit-notation-v23", "explicit-ast-latex-v12", "explicit-narration-v26")
POLICY_V27 = ("explicit-notation-v24", "explicit-ast-latex-v13", "explicit-narration-v27")
POLICY_V28 = ("explicit-notation-v24", "explicit-ast-latex-v13", "explicit-narration-v28")
MAX_CUES = 100000
MAX_TRANSCRIPT_BYTES = 32 * 1024 * 1024
MAX_JOIN_CUES = 3
MAX_GAP_MS = 1000
MAX_JOIN_DURATION_MS = 30000


def valid_text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit
            and not any(ord(c) < 32 and c != "\t" or 0xD800 <= ord(c) <= 0xDFFF
                        or ord(c) == 127 for c in value))


def validate_policy(policy):
    require_keys(policy, "recognition latex narration renderer")
    version = (policy["recognition"], policy["latex"], policy["narration"])
    if version not in (POLICY_V1, POLICY_V2, POLICY_V3, POLICY_V4, POLICY_V5, POLICY_V6, POLICY_V7, POLICY_V8, POLICY_V9, POLICY_V10, POLICY_V11, POLICY_V12, POLICY_V13, POLICY_V14, POLICY_V15, POLICY_V16, POLICY_V17, POLICY_V18, POLICY_V19, POLICY_V20, POLICY_V21, POLICY_V22, POLICY_V23, POLICY_V24, POLICY_V25, POLICY_V26, POLICY_V27, POLICY_V28):
        raise DeliveryError("Unsupported notation recognition policy")
    renderer = policy["renderer"]
    require_keys(renderer, "policy lock_sha256 worker_sha256")
    if renderer["policy"] != RENDER_POLICY:
        raise DeliveryError("Unsupported notation renderer policy")
    digest(renderer["lock_sha256"])
    digest(renderer["worker_sha256"])
    return RULES | {"named_math_symbol"} if version in (POLICY_V2, POLICY_V3, POLICY_V4, POLICY_V5, POLICY_V6, POLICY_V7, POLICY_V8, POLICY_V9, POLICY_V10, POLICY_V11, POLICY_V12, POLICY_V13, POLICY_V14, POLICY_V15, POLICY_V16, POLICY_V17, POLICY_V18, POLICY_V19, POLICY_V20, POLICY_V21, POLICY_V22, POLICY_V23, POLICY_V24, POLICY_V25, POLICY_V26, POLICY_V27, POLICY_V28) else RULES


def validate_pngs(images):
    if not isinstance(images, list) or len(images) > MAX_PNGS:
        raise DeliveryError("Invalid notation PNG count")
    hashes, total = set(), 0
    for image in images:
        require_keys(image, "png_sha256 width height size payload_base64")
        key = digest(image["png_sha256"])
        size = integer(image["size"], 1, MAX_PNG)
        encoded = image["payload_base64"]
        if not isinstance(encoded, str) or len(encoded) != 4 * ((size + 2) // 3):
            raise DeliveryError("Invalid notation PNG encoding")
        raw = base64.b64decode(encoded, validate=True)
        if (base64.b64encode(raw).decode("ascii") != encoded or len(raw) != size
                or hashlib.sha256(raw).hexdigest() != key or key in hashes):
            raise DeliveryError("Invalid or duplicate notation PNG")
        if png_dimensions(raw) != (integer(image["width"], 1, MAX_WIDTH),
                                   integer(image["height"], 1, MAX_HEIGHT)):
            raise DeliveryError("Notation PNG dimensions disagree")
        hashes.add(key)
        total += size
        if total > MAX_TOTAL_PNG:
            raise DeliveryError("Notation PNG quota exceeded")
    if [image["png_sha256"] for image in images] != sorted(hashes):
        raise DeliveryError("Invalid notation PNG ordering")
    return hashes


def validate_windows(rows, duration):
    if not isinstance(rows, list) or len(rows) != (duration + MAX_WINDOW_MS - 1) // MAX_WINDOW_MS:
        raise DeliveryError("Incomplete notation source windows")
    windows, count = {}, 0
    for start, row in zip(range(0, duration, MAX_WINDOW_MS), rows):
        require_keys(row, "start_ms end_ms sha256 cue_count")
        end = min(start + MAX_WINDOW_MS, duration)
        if (integer(row["start_ms"], 0, duration) != start
                or integer(row["end_ms"], 1, duration) != end):
            raise DeliveryError("Invalid notation source window coverage")
        digest(row["sha256"])
        count += integer(row["cue_count"], 0, 5000)
        if count > MAX_CUES:
            raise DeliveryError("Notation cue quota exceeded")
        windows[start] = row
    return windows, count


def validate_annotations(rows, windows, hashes, rules=RULES):
    if not isinstance(rows, list) or len(rows) > MAX_OCCURRENCES:
        raise DeliveryError("Invalid notation annotation count")
    previous = None
    references, formulas = set(), {}
    for index, row in enumerate(rows):
        require_keys(row, "annotation_index window_start_ms window_sha256 start_ms end_ms latex rule spans png_sha256")
        if integer(row["annotation_index"], 0, MAX_OCCURRENCES - 1) != index:
            raise DeliveryError("Invalid notation annotation ordering")
        start = integer(row["window_start_ms"], 0, MAX_BOOK_MS)
        window = windows.get(start)
        if window is None or digest(row["window_sha256"]) != window["sha256"]:
            raise DeliveryError("Invalid notation window identity")
        latex = row["latex"]
        if not valid_text(latex, 512) or not latex.isascii() or row["rule"] not in rules:
            raise DeliveryError("Invalid notation expression metadata")
        key = digest(row["png_sha256"])
        if key not in hashes or formulas.setdefault(latex, key) != key:
            raise DeliveryError("Invalid notation image reference")
        references.add(key)
        spans = row["spans"]
        if not isinstance(spans, list) or not 1 <= len(spans) <= MAX_JOIN_CUES:
            raise DeliveryError("Invalid notation span count")
        last = None
        for span in spans:
            require_keys(span, "cue_index start end start_ms end_ms source_text")
            cue_index = integer(span["cue_index"], 0, window["cue_count"] - 1)
            begin = integer(span["start"], 0, 1199)
            finish = integer(span["end"], begin + 1, 1200)
            cue_start = integer(span["start_ms"], start, window["end_ms"] - 1)
            cue_end = integer(span["end_ms"], cue_start + 1, window["end_ms"])
            text = span["source_text"]
            if not valid_text(text, 1200) or len(text) != finish - begin or text.strip(" \t") != text:
                raise DeliveryError("Invalid notation source span")
            if last is not None and (cue_index != last["cue_index"] + 1
                                    or not 0 <= cue_start - last["end_ms"] <= MAX_GAP_MS):
                raise DeliveryError("Invalid notation cue continuation")
            if previous is not None and (start, cue_index, begin) < previous:
                raise DeliveryError("Overlapping or unordered notation spans")
            previous = (start, cue_index, finish)
            last = span
        if (integer(row["start_ms"], start, window["end_ms"] - 1) != spans[0]["start_ms"]
                or integer(row["end_ms"], start + 1, window["end_ms"]) != spans[-1]["end_ms"]
                or len(spans) > 1 and row["end_ms"] - row["start_ms"] > MAX_JOIN_DURATION_MS):
            raise DeliveryError("Invalid notation timing bounds")
    if references != hashes:
        raise DeliveryError("Unreferenced notation PNG")


def validate_candidate(raw, candidate_id, config):
    digest(candidate_id)
    if (not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_CANDIDATE_BYTES
            or hashlib.sha256(raw).hexdigest() != candidate_id):
        raise DeliveryError("Notation candidate digest or size mismatch")
    try:
        value = json.loads(raw)
        require_keys(value, "schema identity policy edition_verified render_qualified playback_qualified "
                     "source_windows annotations pngs summary")
        if (canonical(value) != raw or value["schema"] != SCHEMA
                or any(value[k] is not False for k in
                       ("edition_verified", "render_qualified", "playback_qualified"))):
            raise DeliveryError("Unsupported notation candidate contract")
        provenance = value["identity"]
        require_keys(provenance, "source_id item_id audio_revision profile duration_ms transcript_sha256")
        identity = AudioIdentity(identifier(provenance["source_id"]), identifier(provenance["item_id"]),
                                 digest(provenance["audio_revision"]))
        digest(provenance["transcript_sha256"])
        duration = integer(provenance["duration_ms"], 1, MAX_BOOK_MS)
        if provenance["profile"] != heavy_profile(config):
            raise DeliveryError("Invalid notation profile")
        rules = validate_policy(value["policy"])
        windows, cues = validate_windows(value["source_windows"], duration)
        hashes = validate_pngs(value["pngs"])
        rows = value["annotations"]
        validate_annotations(rows, windows, hashes, rules)
        summary = value["summary"]
        require_keys(summary, "window_count cue_count recognized_count candidate_count unique_png_count "
                     "withheld_count withheld_reasons")
        withheld = integer(summary["withheld_count"], 0, MAX_OCCURRENCES - len(rows))
        reasons = summary["withheld_reasons"]
        if (not isinstance(reasons, dict) or len(reasons) > MAX_OCCURRENCES
                or any(not re.fullmatch(r"[a-z_]{1,64}", reason) for reason in reasons)
                or sum(integer(n, 1, MAX_OCCURRENCES) for n in reasons.values()) != withheld
                or integer(summary["window_count"], 1, MAX_BOOK_MS // MAX_WINDOW_MS + 1) != len(windows)
                or integer(summary["cue_count"], 0, MAX_CUES) != cues
                or integer(summary["recognized_count"], 0, MAX_OCCURRENCES) != len(rows) + withheld
                or integer(summary["candidate_count"], 0, MAX_OCCURRENCES) != len(rows)
                or integer(summary["unique_png_count"], 0, MAX_PNGS) != len(hashes)):
            raise DeliveryError("Invalid notation candidate summary")
        return value, BookJob(identity, HEAVY_MODEL, provenance["profile"], duration, 0,
                              duration, "completed", None)
    except (TypeError, KeyError, AttributeError, OverflowError, RecursionError, UnicodeError) as error:
        raise DeliveryError("Invalid notation candidate contract") from None
    except ValueError as error:
        if isinstance(error, DeliveryError):
            raise
        raise DeliveryError("Invalid notation candidate contract") from None


def verify_transcript(db, job, value):
    current = db.execute("SELECT * FROM books WHERE id=?", (job.id,)).fetchone()
    if (current is None or current["model"] != HEAVY_MODEL or current["state"] != "completed"
            or current["cursor_ms"] != job.duration_ms or current["start_ms"] != 0
            or current["duration_ms"] != job.duration_ms or current["profile"] != job.profile
            or current["source_id"] != job.identity.source_id or current["item_id"] != job.identity.item_id
            or current["revision"] != job.identity.audio_revision):
        raise DeliveryError("Complete matching Large-v3 transcript required")
    sources = {row["start_ms"]: row for row in value["source_windows"]}
    annotations = {}
    for annotation in value["annotations"]:
        annotations.setdefault(annotation["window_start_ms"], []).append(annotation)
    full = hashlib.sha256()
    expected_start = total = 0
    for row in db.execute("SELECT start_ms,end_ms,result FROM windows WHERE parent_id=? ORDER BY start_ms",
                          (job.id,)):
        end = min(expected_start + MAX_WINDOW_MS, job.duration_ms)
        if expected_start >= job.duration_ms or (row["start_ms"], row["end_ms"]) != (expected_start, end):
            raise DeliveryError("Incomplete imported notation transcript")
        try:
            stored = json.loads(row["result"])
            window = TranscriptWindow(job.identity, expected_start, end, tuple(
                Cue(c["start_ms"], c["end_ms"], c["text"]) for c in stored["cues"]))
            raw = canonical(window.to_json())
            if canonical(stored) != raw:
                raise ValueError()
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise DeliveryError("Invalid imported notation transcript window") from None
        total += len(raw) + 1
        full.update(raw + b"\n")
        source = sources.get(expected_start)
        if (total > MAX_TRANSCRIPT_BYTES or source is None
                or source["sha256"] != hashlib.sha256(raw).hexdigest()
                or source["cue_count"] != len(window.cues)):
            raise DeliveryError("Notation source window does not match imported transcript")
        for annotation in annotations.get(expected_start, ()):
            spans = annotation["spans"]
            for index, span in enumerate(spans):
                cue = window.cues[span["cue_index"]]
                start, finish = span["start"], span["end"]
                if (finish > len(cue.text) or cue.text[start:finish] != span["source_text"]
                        or (cue.start_ms, cue.end_ms) != (span["start_ms"], span["end_ms"])
                        or index > 0 and cue.text[:start].strip(" \t")
                        or index + 1 < len(spans) and cue.text[finish:].strip(" \t")
                        or index + 1 < len(spans) and cue.text.rstrip().endswith((".", "!", "?", ";", "…"))):
                    raise DeliveryError("Notation source span does not match imported transcript")
        expected_start = end
    if expected_start != job.duration_ms or full.hexdigest() != value["identity"]["transcript_sha256"]:
        raise DeliveryError("Notation transcript digest mismatch")


def import_notation(store, source, config, token, raw, candidate_id, *, preserve_existing=False):
    value, job = validate_candidate(raw, candidate_id, config)
    manifest = source.manifest(job.identity.item_id, token)
    if manifest.identity != job.identity or manifest.duration_ms != job.duration_ms:
        raise SourceError("stale_revision")
    with store.transaction() as db:
        verify_transcript(db, job, value)
        existing = db.execute("SELECT candidate_id,payload FROM notation_candidates WHERE parent_id=?",
                              (job.id,)).fetchone()
        reused = existing is not None and existing["candidate_id"] == candidate_id
        if reused:
            if existing["payload"] != raw:
                raise DeliveryError("Stored notation candidate is corrupt")
        else:
            if preserve_existing and existing is not None:
                raise QueueError("publication_conflict")
            count, total = db.execute(
                "SELECT count(*),coalesce(sum(payload_bytes),0) FROM notation_candidates WHERE parent_id<>?",
                (job.id,)).fetchone()
            if count >= MAX_CANDIDATES or total + len(raw) > MAX_STORE_BYTES:
                raise QueueError("notation_storage_full")
            db.execute("INSERT OR REPLACE INTO notation_candidates(parent_id,candidate_id,payload,payload_bytes) "
                       "VALUES(?,?,?,?)", (job.id, candidate_id, raw, len(raw)))
    return {"state": "staged", "candidate_id": candidate_id, "job_id": job.id,
            "audio_revision": job.identity.audio_revision, "reused": reused,
            "candidate_count": value["summary"]["candidate_count"], "playback_qualified": False}
