import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from transcriber.stem.explicit_notation import NOTATION_VERSION
from transcriber.stem.notation_latex import LATEX_VERSION
from transcriber.stem.notation_narration import NARRATION_NOTATION_VERSION, recognize_window
from transcriber.stem.latex_validation import validate_latex

from .failure_inventory import checkpoint_scope, export_scope, validate_source, contiguous, canonical, digest
from .implementation_binding import source_hashes
from .notation_compare import MEASUREMENT_BASELINE, save_review
from .notation_publish import read_candidate
from .sample_checkpoints import OUTPUT_ROOT, link_like
from .corpus_model import strict_object

SCHEMA = "fitbaus.stem.independent-window-review/v1"
SCORE_SCHEMA = "fitbaus.stem.independent-window-score/v1"
MAX_PACK_BYTES = 8 * 1024 * 1024
MAX_SAMPLE = 12
MAX_LABELS = 256


def fields(value, keys):
    if type(value) is not dict or set(value) != set(keys):
        raise ValueError("Unexpected review fields")


def sample(scope, windows, *, genre, count, seed, development_item):
    identity, records = validate_source(scope, windows)
    if identity.item_id == development_item:
        raise ValueError("Development audiobook is excluded")
    if genre not in ("stem", "non-stem") or type(count) is not int or not 1 <= count <= MAX_SAMPLE:
        raise ValueError("Invalid sample configuration")
    if type(seed) is not int or not 0 <= seed <= 2**32 - 1:
        raise ValueError("Invalid sample seed")
    eligible = [i for i in range(1, len(windows) - 1)
                if contiguous(windows[i - 1], windows[i]) and contiguous(windows[i], windows[i + 1])]
    if len(eligible) < count:
        raise ValueError("Insufficient windows with adjacent context")
    selected = sorted(sorted(eligible, key=lambda i: digest(
        ["independent-window-v1", seed, identity.cache_key(), windows[i].start_ms]))[:count])
    cases = []
    for i in selected:
        window = windows[i]
        before, after = windows[i - 1], windows[i + 1]
        cases.append({
            "window": window.to_json(),
            "preceding_cue": before.to_json()["cues"][-1] if before.cues else None,
            "following_cue": after.to_json()["cues"][0] if after.cues else None,
            "expected": None,
        })
    return {"schema": SCHEMA, "genre": genre, "count": count, "seed": seed,
            "source_sha256": digest({"scope": scope, "windows": records}),
            "eligible_windows": len(eligible), "cases": cases,
            "labeling_attestation": None}


def load_pack(path):
    if link_like(path) or not path.is_file():
        raise ValueError("Expected an ordinary review file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_PACK_BYTES + 1)
    if len(raw) > MAX_PACK_BYTES:
        raise ValueError("Review exceeds size limit")
    return json.loads(raw, object_pairs_hook=strict_object,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))


def expected_keys(rows, window):
    if type(rows) is not list or len(rows) > MAX_LABELS:
        raise ValueError("All windows require complete expected labels")
    keys, occupied = [], {}
    for row in rows:
        fields(row, {"latex", "spans"})
        latex = row["latex"]
        if type(latex) is not str or not latex or validate_latex(latex) != latex:
            raise ValueError("Invalid canonical label LaTeX")
        spans = row["spans"]
        if type(spans) is not list or not 1 <= len(spans) <= 32:
            raise ValueError("Invalid label spans")
        parts = []
        previous = -1
        for part in spans:
            fields(part, {"cue_index", "start", "end"})
            i, start, end = part["cue_index"], part["start"], part["end"]
            if (any(type(v) is not int for v in (i, start, end))
                    or not 0 <= i < len(window.cues) or previous >= 0 and i != previous + 1):
                raise ValueError("Invalid label cue order")
            cue = window.cues[i]
            if not 0 <= start < end <= len(cue.text) or not cue.text[start:end].strip():
                raise ValueError("Invalid label offsets")
            if any(start < b and a < end for a, b in occupied.get(i, ())):
                raise ValueError("Overlapping labels")
            occupied.setdefault(i, []).append((start, end))
            parts.append((i, start, end, cue.start_ms, cue.end_ms, cue.text[start:end]))
            previous = i
        keys.append((latex, tuple(parts)))
    return Counter(keys)


def actual_keys(result, window):
    keys = []
    for match in result.matches:
        parts = []
        for part in match.spans:
            if not 0 <= part.cue_index < len(window.cues):
                raise ValueError("Recognizer returned invalid cue index")
            cue = window.cues[part.cue_index]
            if (not 0 <= part.start < part.end <= len(cue.text)
                    or part.source_text != cue.text[part.start:part.end]
                    or (part.start_ms, part.end_ms) != (cue.start_ms, cue.end_ms)):
                raise ValueError("Recognizer returned invalid provenance")
            parts.append((part.cue_index, part.start, part.end, part.start_ms,
                          part.end_ms, part.source_text))
        if not parts:
            raise ValueError("Recognizer returned empty spans")
        keys.append((match.latex, tuple(parts)))
    return Counter(keys)


def score(pack, scope, windows, *, development_item):
    fields(pack, {"schema", "genre", "count", "seed", "source_sha256", "eligible_windows",
                  "cases", "labeling_attestation"})
    if pack["schema"] != SCHEMA or pack["labeling_attestation"] != "complete_unseen_predictions":
        raise ValueError("Complete blind-label attestation required")
    frozen = sample(scope, windows, genre=pack["genre"], count=pack["count"],
                    seed=pack["seed"], development_item=development_item)
    if type(pack["cases"]) is not list or len(pack["cases"]) != len(frozen["cases"]):
        raise ValueError("Invalid sample cases")
    stripped = []
    for row in pack["cases"]:
        fields(row, {"window", "preceding_cue", "following_cue", "expected"})
        stripped.append({**row, "expected": None})
    if {**pack, "cases": stripped, "labeling_attestation": None} != frozen:
        raise ValueError("Sample source or selection changed")
    indices = {w.start_ms: i for i, w in enumerate(windows)}
    prepared = []
    for row in pack["cases"]:
        i = indices[row["window"]["coverage"]["start_ms"]]
        prepared.append((i, expected_keys(row["expected"], windows[i])))
    totals = Counter(true_positive=0, false_positive=0, false_negative=0,
                     cues=0, windows=0, duration_ms=0, negative_windows=0, negative_windows_with_fp=0)
    differences = []
    for i, expected in prepared:
        w = windows[i]
        actual = actual_keys(recognize_window(w, following_window=windows[i + 1],
                                             preceding_window=windows[i - 1]), w)
        fp, fn = actual - expected, expected - actual
        totals.update(true_positive=sum((actual & expected).values()),
                      false_positive=sum(fp.values()), false_negative=sum(fn.values()),
                      cues=len(w.cues), windows=1, duration_ms=w.end_ms - w.start_ms,
                      negative_windows=int(not expected), negative_windows_with_fp=int(not expected and bool(fp)))
        if fp or fn:
            differences.append({"window_start_ms": w.start_ms,
                                "false_positive": list(fp.elements()),
                                "false_negative": list(fn.elements())})
    tp, fp, fn = (totals[k] for k in ("true_positive", "false_positive", "false_negative"))
    return {"schema": SCORE_SCHEMA, "genre": pack["genre"], "sample_sha256": digest(frozen),
            "labels_sha256": digest(pack), "policy": {"recognition": NOTATION_VERSION,
                "latex": LATEX_VERSION, "narration": NARRATION_NOTATION_VERSION},
            "implementation_sha256": source_hashes(("independent_review.py",)),
            "metrics": {**dict(totals), "precision": tp / (tp + fp) if tp + fp else None,
                        "recall": tp / (tp + fn) if tp + fn else None,
                        "false_positives_per_hour": fp * 3600000 / totals["duration_ms"]},
            "differences": differences, "label_provenance_verified": False,
            "semantic_accuracy_qualified": False, "render_qualified": False,
            "playback_qualified": False, "published": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Blind full-window annotation evaluation, offline only")
    parser.add_argument("action", choices=("sample", "score"))
    parser.add_argument("--work-dir", type=Path, default=OUTPUT_ROOT.parent)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--book")
    sources.add_argument("--vega-export", type=Path)
    parser.add_argument("--profile-key")
    parser.add_argument("--genre", choices=("stem", "non-stem"))
    parser.add_argument("--count", type=int, default=6)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--labels", type=Path)
    parser.add_argument("--name", required=True)
    args = parser.parse_args(argv)
    if args.profile_key and not args.book:
        parser.error("--profile-key requires --book")
    if (args.action == "sample" and (not args.genre or args.labels)
            or args.action == "score" and (not args.labels or args.genre)):
        parser.error("sample requires --genre; score requires --labels")
    try:
        _, development = read_candidate(args.work_dir, MEASUREMENT_BASELINE)
        excluded = development["identity"]["item_id"]
        if args.book:
            scope, windows = checkpoint_scope(args.work_dir, args.book, args.profile_key)
        else:
            scope, windows = export_scope(args.vega_export)
        if args.action == "sample":
            result = sample(scope, windows, genre=args.genre, count=args.count, seed=args.seed,
                            development_item=excluded)
            summary = {k: result[k] for k in ("genre", "count", "source_sha256", "eligible_windows")}
            summary["sample_sha256"] = digest(result)
        else:
            result = score(load_pack(args.labels), scope, windows, development_item=excluded)
            summary = {k: v for k, v in result.items() if k != "differences"}
        save_review(args.work_dir, args.name, result)
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
        parser.exit(1, "Independent review failed: " + type(error).__name__ +
                    "; check source, complete labels, sample parameters and fresh output name.\n")


if __name__ == "__main__":
    raise SystemExit(main())
