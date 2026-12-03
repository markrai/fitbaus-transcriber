import argparse
import hashlib
import json
import re
from pathlib import Path
import sys

from transcriber.workbench.coordinator import ROOT
from transcriber.contract import AudioIdentity
from transcriber.enrichment.epub_enrichment import canonical, store_artifact

from .notation_artifact import SCHEMA as ARTIFACT_SCHEMA, build_artifact, collect_recognition, retained_windows
from .notation_publish import read_candidate, verify_retained
from .notation_render import renderer_identity

MEASUREMENT_BASELINE = "637e8907feabd0eb1d509d692821a18b7492f90e06416f39ca07faf0397f4a17"
SCHEMA = "fitbaus.notation-comparison/v1"
SAFE_FAILURES = frozenset({
    "Invalid notation candidate ID", "Notation candidate unavailable",
    "Recognition-only comparison requires a baseline with no withheld annotations",
    "Recognition-only comparison cannot save a rendered candidate",
    "Notation candidate digest or size mismatch", "Unsupported notation candidate",
    "Invalid retained notation identity", "Retained notation transcript exceeds limit",
    "Notation candidate no longer matches retained checkpoints",
    "Checkpoint exceeds result limit", "Checkpoint identity or coverage mismatch",
    "Notation checkpoint must not traverse a link",
    "Install the delivery renderer dependencies using Node.js 24 first",
    "Renderer identity changed; comparison blocked",
    "Expected complete ordered transcript coverage for this revision",
    "Notation transcript exceeds size or cue limit",
    "Notation annotation count exceeds candidate limit",
    "Notation candidate exceeds PNG budget", "Notation candidate exceeds artifact size limit",
    "Notation renderer changed during preparation", "Notation renderer busy",
    "Invalid baseline cue index", "Baseline source span or timing mismatch",
    "Unmatched baseline annotation window", "Invalid annotation summary",
    "Duplicate annotation provenance", "Transcript identity or coverage changed",
    "Stored candidate identity mismatch", "Enrichment store must not be a symlink",
    "Enrichment artifact must not be a symlink", "Invalid enrichment store entry",
    "Invalid enrichment artifact destination", "Existing enrichment artifact is corrupt",
    "Enrichment store is full; remove obsolete local artifacts", "Enrichment store is full",
    "Review export requires recognition-only mode", "Invalid review report name",
    "Review directory must not traverse a link", "Review report already exists",
    "Review report exceeds size budget",
})


def failure_detail(error):
    if isinstance(error, FileNotFoundError):
        return "Required local file is missing"
    if isinstance(error, PermissionError):
        return "Required local file cannot be accessed"
    if isinstance(error, json.JSONDecodeError):
        return "Invalid local JSON"
    if str(error) in SAFE_FAILURES:
        return str(error)
    return "Unexpected failure (" + type(error).__name__ + ")"


def index_rows(annotations):
    rows = {}
    for row in annotations:
        key = canonical([row["window_start_ms"], row["window_sha256"], row["start_ms"],
                         row["end_ms"], row["spans"]])
        if key in rows:
            raise ValueError("Duplicate annotation provenance")
        rows[key] = row
    return rows


def indexed(candidate):
    rows = index_rows(candidate["annotations"])
    summary = candidate["summary"]
    if (len(rows) != summary["candidate_count"]
            or len(candidate["pngs"]) != summary["unique_png_count"]
            or summary["recognized_count"] != len(rows) + summary["withheld_count"]):
        raise ValueError("Invalid annotation summary")
    return rows


def compare(baseline, current):
    if (baseline["identity"] != current["identity"]
            or baseline["source_windows"] != current["source_windows"]):
        raise ValueError("Transcript identity or coverage changed")
    if baseline["policy"]["renderer"] != current["policy"]["renderer"]:
        raise ValueError("Renderer identity changed; comparison blocked")
    old, new = indexed(baseline), indexed(current)
    added, removed, shared = new.keys() - old.keys(), old.keys() - new.keys(), old.keys() & new.keys()
    changed = {key for key in shared if any(
        old[key][field] != new[key][field] for field in ("latex", "rule", "png_sha256"))}
    summary_changed = baseline["summary"] != current["summary"]

    def describe(key):
        row = new[key] if key in new else old[key]
        return {"window_start_ms": row["window_start_ms"], "start_ms": row["start_ms"],
                "end_ms": row["end_ms"], "span_sha256": hashlib.sha256(key).hexdigest()}
    return {"schema": SCHEMA, "verdict": "REVIEW_REQUIRED" if added or removed or changed or summary_changed else "EXACT_ANNOTATION_PARITY",
            "baseline_id": hashlib.sha256(canonical(baseline)).hexdigest(),
            "current_id": hashlib.sha256(canonical(current)).hexdigest(),
            "baseline_policy": baseline["policy"], "current_policy": current["policy"],
            "transcript_sha256": baseline["identity"]["transcript_sha256"],
            "baseline_summary": baseline["summary"], "current_summary": current["summary"],
            "unchanged": len(shared - changed),
            "added": [describe(key) for key in sorted(added)],
            "removed": [describe(key) for key in sorted(removed)],
            "changed": [describe(key) for key in sorted(changed)],
            "semantic_accuracy_qualified": False, "playback_qualified": False,
            "published": False}


def compare_recognition(baseline, evidence, *, review=None):
    if (baseline["identity"] != evidence["identity"]
            or baseline["source_windows"] != evidence["source_windows"]):
        raise ValueError("Transcript identity or coverage changed")
    old = indexed(baseline)
    summary = baseline["summary"]
    if (summary["withheld_count"] != 0 or summary["withheld_reasons"]
            or summary["recognized_count"] != len(old)):
        raise ValueError("Recognition-only comparison requires a baseline with no withheld annotations")
    new = index_rows(evidence["recognized"])
    added, removed, shared = new.keys() - old.keys(), old.keys() - new.keys(), old.keys() & new.keys()
    changed = {key for key in shared if any(
        old[key][field] != new[key][field] for field in ("latex", "rule"))}

    def describe(key):
        row = new[key] if key in new else old[key]
        return {"window_start_ms": row["window_start_ms"], "start_ms": row["start_ms"],
                "end_ms": row["end_ms"], "span_sha256": hashlib.sha256(key).hexdigest()}

    report = {
        "schema": "fitbaus.notation-recognition-comparison/v1",
        "verdict": "REVIEW_REQUIRED" if added or removed or changed else "EXACT_RECOGNITION_PARITY",
        "baseline_id": hashlib.sha256(canonical(baseline)).hexdigest(),
        "current_recognition_sha256": hashlib.sha256(canonical(evidence)).hexdigest(),
        "baseline_policy": {key: baseline["policy"][key] for key in ("recognition", "latex", "narration")},
        "current_policy": evidence["policy"],
        "transcript_sha256": evidence["identity"]["transcript_sha256"],
        "window_count": len(evidence["source_windows"]), "cue_count": evidence["cue_count"],
        "baseline_recognized_count": len(old), "current_recognized_count": len(new),
        "unchanged": len(shared - changed),
        "added": [describe(key) for key in sorted(added)],
        "removed": [describe(key) for key in sorted(removed)],
        "changed": [describe(key) for key in sorted(changed)],
        "renderer_exercised": False, "render_qualified": False,
        "semantic_accuracy_qualified": False, "playback_qualified": False,
        "published": False, "current_saved": False,
    }


    if review is not None:
        def expression(row):
            return {field: row[field] for field in ("latex", "rule", "spans")}

        review.update({"schema": "fitbaus.notation-recognition-review/v1",
                       "comparison": report,
                       "added": [{**describe(key), "current": expression(new[key])} for key in sorted(added)],
                       "removed": [{**describe(key), "baseline": expression(old[key])} for key in sorted(removed)],
                       "changed": [{**describe(key), "baseline": expression(old[key]),
                                    "current": expression(new[key])} for key in sorted(changed)]})
    return report


def save_review(root, name, review):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", name):
        raise ValueError("Invalid review report name")
    directory = Path(root) / "stem-qualification"
    if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
           for p in (directory, *directory.parents)):
        raise ValueError("Review directory must not traverse a link")
    raw = canonical(review)
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("Review report exceeds size budget")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name + ".json")
    try:
        stream = path.open("xb")
    except FileExistsError as error:
        raise ValueError("Review report already exists") from error
    try:
        with stream:
            stream.write(raw)
    except BaseException:
        path.unlink()
        raise


def checked_windows(windows, baseline):
    annotations = {}
    for row in baseline["annotations"]:
        annotations.setdefault(row["window_start_ms"], []).append(row)
    for window in windows:
        for row in annotations.pop(window.start_ms, ()):
            for span in row["spans"]:
                index = span["cue_index"]
                if type(index) is not int or not 0 <= index < len(window.cues):
                    raise ValueError("Invalid baseline cue index")
                cue = window.cues[index]
                start, end = span["start"], span["end"]
                if (type(start) is not int or type(end) is not int
                        or not 0 <= start < end <= len(cue.text)
                        or cue.text[start:end] != span["source_text"]
                        or (cue.start_ms, cue.end_ms) != (span["start_ms"], span["end_ms"])):
                    raise ValueError("Baseline source span or timing mismatch")
        yield window
    if annotations:
        raise ValueError("Unmatched baseline annotation window")


def qualify(root, candidate_id, *, save_current=False, recognition_only=False, review_name=None, progress=lambda message: None):
    if review_name is not None and not recognition_only:
        raise ValueError("Review export requires recognition-only mode")
    if review_name is not None and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", review_name):
        raise ValueError("Invalid review report name")
    if recognition_only and save_current:
        raise ValueError("Recognition-only comparison cannot save a rendered candidate")
    progress("Read baseline candidate")
    _, baseline = read_candidate(root, candidate_id)
    progress("Verify retained checkpoints")
    verify_retained(root, baseline)
    if recognition_only:
        identity = baseline["identity"]
        source = AudioIdentity(identity["source_id"], identity["item_id"], identity["audio_revision"])
        profile, duration = identity["profile"], identity["duration_ms"]
        progress("Collect recognition without rendering")
        evidence = collect_recognition(source, profile, duration,
                                       checked_windows(retained_windows(root, source, profile, duration), baseline))
        progress("Compare recognition evidence")
        review = {} if review_name is not None else None
        report = compare_recognition(baseline, evidence, review=review)
        if review is not None:
            progress("Save private change review")
            save_review(root, review_name, review)
        return report
    progress("Check renderer identity")
    expected = baseline["policy"]["renderer"]
    actual = renderer_identity()
    if expected != actual:
        fields = [key for key in ("policy", "lock_sha256", "worker_sha256")
                  if expected.get(key) != actual.get(key)]
        if fields:
            progress("Renderer mismatch: " + ", ".join(fields))
        raise ValueError("Renderer identity changed; comparison blocked")
    identity = baseline["identity"]
    source = AudioIdentity(identity["source_id"], identity["item_id"], identity["audio_revision"])
    profile, duration = identity["profile"], identity["duration_ms"]
    windows = checked_windows(retained_windows(root, source, profile, duration), baseline)
    progress("Regenerate candidate and verify source spans")
    current = build_artifact(source, profile, duration, windows)
    progress("Compare candidates")
    report = compare(baseline, current)
    report["current_saved"] = False
    if save_current:
        progress("Save current candidate locally")
        stored = store_artifact(root, current, store_name="notation", schema=ARTIFACT_SCHEMA)
        if stored["artifact_id"] != report["current_id"]:
            raise ValueError("Stored candidate identity mismatch")
        report["current_saved"] = True
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compare retained notation candidate against current recognizer without publishing")
    parser.add_argument("--baseline-id", default=MEASUREMENT_BASELINE)
    parser.add_argument("--work-dir", type=Path, default=ROOT / "work")
    parser.add_argument("--save-current", action="store_true", help="Save the new candidate locally for private review; never publish")
    parser.add_argument("--recognition-only", action="store_true", help="Compare pre-render expressions and spans without invoking the renderer")
    parser.add_argument("--review-name", help="Write a private change-only JSON report under work/stem-qualification; contains narration excerpts")
    args = parser.parse_args(argv)
    stage = "Initialize comparison"

    def progress(message):
        nonlocal stage
        stage = message
        print("[Notation comparison] " + message, file=sys.stderr, flush=True)

    try:
        report = qualify(args.work_dir, args.baseline_id, save_current=args.save_current,
                         recognition_only=args.recognition_only, review_name=args.review_name, progress=progress)
        print(json.dumps(report, sort_keys=True, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, RecursionError) as error:
        print("Notation comparison blocked at " + stage + ": " + failure_detail(error),
              file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
