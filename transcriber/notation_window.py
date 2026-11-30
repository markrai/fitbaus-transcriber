from collections import Counter
from dataclasses import asdict, dataclass
import hashlib
import json
import re

from .contract import AudioIdentity, Cue, MAX_TIME_MS, TranscriptWindow
from .jobs import JobSpec, MAX_RESULT_BYTES
from .notation_delivery import validate_annotations, validate_pngs, validate_policy
from .stem.explicit_notation import NOTATION_VERSION
from .stem.notation_latex import LATEX_VERSION
from .stem.notation_narration import MAX_GAP_MS, NARRATION_NOTATION_VERSION, recognize_window
from .stem.notation_render import BATCH, render_batch, renderer_identity
from .visual_delivery import canonical

SCHEMA = "fitbaus.local-notation-window/v1"
BOUNDARY_POLICY = "known-neighbors-or-withhold-edge/v1"
MAX_ANNOTATIONS = 128
MAX_WINDOW_BYTES = 4 * 1024 * 1024
MAX_BOOK_MS = 100 * 60 * 60 * 1000


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class SourceWindow:
    spec: JobSpec
    window: TranscriptWindow

    def __post_init__(self):
        w = self.window
        if type(w) is not TranscriptWindow or any(type(c) is not Cue for c in w.cues):
            raise ValueError("Expected a validated transcript window")
        if (self.spec.identity, self.spec.start_ms, self.spec.end_ms) != (w.identity, w.start_ms, w.end_ms):
            raise ValueError("Notation source identity mismatch")
        if len(canonical(w.to_json())) > MAX_RESULT_BYTES:
            raise ValueError("Notation source exceeds window budget")

    @classmethod
    def from_job(cls, job):
        if job.state != "ready" or not isinstance(job.result, str) or len(job.result) > MAX_RESULT_BYTES:
            raise ValueError("Expected a ready transcript job")
        value = json.loads(job.result)
        w = TranscriptWindow(job.spec.identity, job.spec.start_ms, job.spec.end_ms,
                             tuple(Cue(c["start_ms"], c["end_ms"], c["text"]) for c in value["cues"]))
        if canonical(value) != canonical(w.to_json()):
            raise ValueError("Transcript job does not match its contract")
        return cls(job.spec, w)

    @property
    def sha256(self):
        return digest(canonical(self.window.to_json()))


@dataclass(frozen=True)
class WindowEvidence:
    current: SourceWindow
    duration_ms: int
    preceding: SourceWindow | None = None
    following: SourceWindow | None = None

    def __post_init__(self):
        w = self.current.window
        if type(self.duration_ms) is not int or not w.end_ms <= self.duration_ms <= MAX_BOOK_MS:
            raise ValueError("Invalid notation book duration")
        for neighbor, previous in ((self.preceding, True), (self.following, False)):
            if neighbor is None:
                continue
            n = neighbor.window
            if (n.identity != w.identity or neighbor.spec.profile != self.current.spec.profile
                    or (n.end_ms != w.start_ms if previous else n.start_ms != w.end_ms)
                    or n.end_ms > self.duration_ms):
                raise ValueError("Invalid neighboring transcript evidence")

    def binding(self, renderer):
        w = self.current.window
        policy = {"recognition": NOTATION_VERSION, "latex": LATEX_VERSION,
                  "narration": NARRATION_NOTATION_VERSION, "renderer": renderer}
        validate_policy(policy)
        return {"schema": SCHEMA, "boundary_policy": BOUNDARY_POLICY,
                "identity": asdict(w.identity), "profile": self.current.spec.profile,
                "duration_ms": self.duration_ms, "window_start_ms": w.start_ms,
                "window_end_ms": w.end_ms, "window_sha256": self.current.sha256,
                "preceding": self.neighbor_binding(self.preceding, w.start_ms == 0),
                "following": self.neighbor_binding(self.following, w.end_ms == self.duration_ms),
                "policy": policy}

    @staticmethod
    def neighbor_binding(neighbor, boundary):
        if neighbor is None:
            return {"state": "boundary" if boundary else "missing"}
        return {"state": "ready", "start_ms": neighbor.window.start_ms,
                "end_ms": neighbor.window.end_ms, "sha256": neighbor.sha256}

    def uncertain_edge(self, match):
        w = self.current.window
        first, last = match.spans[0], match.spans[-1]
        return ((self.preceding is None and w.start_ms > 0 and first.cue_index == 0
                 and first.start_ms - w.start_ms <= MAX_GAP_MS)
                or (self.following is None and w.end_ms < self.duration_ms
                    and last.cue_index == len(w.cues) - 1
                    and w.end_ms - last.end_ms <= MAX_GAP_MS))


def validate_payload(value, evidence, binding):
    if set(value) != {"binding", "annotations", "pngs", "summary"} or value["binding"] != binding:
        raise ValueError("Notation cache binding mismatch")
    w = evidence.current.window
    annotations = value["annotations"]
    if not isinstance(annotations, list) or len(annotations) > MAX_ANNOTATIONS:
        raise ValueError("Notation annotation budget exceeded")
    hashes = validate_pngs(value["pngs"])
    validate_annotations(annotations, {w.start_ms: {"sha256": binding["window_sha256"],
                                                   "end_ms": w.end_ms, "cue_count": len(w.cues)}},
                         hashes, validate_policy(binding["policy"]))
    image_formulas = {}
    for row in annotations:
        if image_formulas.setdefault(row["png_sha256"], row["latex"]) != row["latex"]:
            raise ValueError("Ambiguous notation PNG identity")
        for span in row["spans"]:
            cue = w.cues[span["cue_index"]]
            if (cue.text[span["start"]:span["end"]] != span["source_text"]
                    or (cue.start_ms, cue.end_ms) != (span["start_ms"], span["end_ms"])):
                raise ValueError("Notation source span mismatch")
    summary = value["summary"]
    if set(summary) != {"recognized_count", "candidate_count", "withheld_reasons"}:
        raise ValueError("Invalid notation summary")
    reasons = summary["withheld_reasons"]
    if (not isinstance(reasons, dict)
            or any(not re.fullmatch(r"[a-z_]{1,64}", k) or type(n) is not int or n <= 0
                   for k, n in reasons.items())
            or type(summary["recognized_count"]) is not int
            or type(summary["candidate_count"]) is not int
            or summary["candidate_count"] != len(annotations)
            or summary["recognized_count"] != len(annotations) + sum(reasons.values())
            or summary["recognized_count"] > MAX_ANNOTATIONS):
        raise ValueError("Invalid notation counts")
    raw = canonical(value)
    if len(raw) > MAX_WINDOW_BYTES:
        raise ValueError("Notation window payload budget exceeded")
    return raw


def build_window(evidence, binding, render=render_batch, cancelled=lambda: False, on_recognized=None):
    w = evidence.current.window
    if cancelled():
        raise InterruptedError("Notation preparation cancelled")
    matches = recognize_window(w, evidence.following.window if evidence.following else None,
                              evidence.preceding.window if evidence.preceding else None).matches
    if on_recognized is not None:
        on_recognized(matches)
    if len(matches) > MAX_ANNOTATIONS:
        raise ValueError("Notation window recognition budget exceeded")
    reasons = Counter()
    eligible = []
    for match in matches:
        if evidence.uncertain_edge(match):
            reasons["missing_neighbor"] += 1
        else:
            eligible.append(match)
    formulas = sorted({m.latex for m in eligible})
    images, outcomes, image_formulas, ambiguous = {}, {}, {}, set()
    for start in range(0, len(formulas), BATCH):
        if cancelled():
            raise InterruptedError("Notation preparation cancelled")
        batch = formulas[start:start + BATCH]
        results = render(batch)
        if set(results) != set(batch):
            raise ValueError("Notation renderer result mismatch")
        for tex in batch:
            image, reason = results[tex]
            if image is None:
                outcomes[tex] = (None, reason or "render_rejected")
                continue
            key = image["png_sha256"]
            if image_formulas.setdefault(key, tex) != tex:
                ambiguous.add(key)
            if key in images and images[key] != image:
                raise ValueError("Conflicting notation PNG payload")
            images[key] = image
            outcomes[tex] = (key, None)
        if sum(len(image["payload_base64"]) for image in images.values()) > MAX_WINDOW_BYTES:
            raise ValueError("Notation image payload budget exceeded")
    rows = []
    for match in eligible:
        key, reason = outcomes[match.latex]
        if key in ambiguous:
            reason, key = "ambiguous_png_identity", None
        if key is None:
            reasons[reason] += 1
            continue
        rows.append({"annotation_index": len(rows), "window_start_ms": w.start_ms,
                     "window_sha256": binding["window_sha256"], "start_ms": match.start_ms,
                     "end_ms": match.end_ms, "latex": match.latex, "rule": match.rule,
                     "spans": [asdict(s) for s in match.spans], "png_sha256": key})
    value = {"binding": binding, "annotations": rows,
             "pngs": [images[key] for key in sorted({r["png_sha256"] for r in rows})],
             "summary": {"recognized_count": len(matches), "candidate_count": len(rows),
                         "withheld_reasons": dict(sorted(reasons.items()))}}
    validate_payload(value, evidence, binding)
    return value


def prepare_window(evidence, cache, *, render=render_batch, identity=renderer_identity,
                   cancelled=lambda: False):
    if cancelled():
        raise InterruptedError("Notation preparation cancelled")
    binding = evidence.binding(identity())
    key = digest(canonical(binding))
    cached = cache.get(key)
    if cached is not None:
        validate_payload(cached, evidence, binding)
        if cancelled():
            raise InterruptedError("Notation preparation cancelled")
        return cached, True
    value = build_window(evidence, binding, render, cancelled)
    if cancelled():
        raise InterruptedError("Notation preparation cancelled")
    if evidence.binding(identity()) != binding:
        raise RuntimeError("Notation renderer changed during preparation")
    if not set(value["summary"]["withheld_reasons"]) - {"missing_neighbor"}:
        cache.put(key, value)
    return value, False
