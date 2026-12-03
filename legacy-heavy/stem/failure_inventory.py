import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import hashlib
import html
import json
from pathlib import Path
import re
import time

from transcriber.contract import AudioIdentity, Cue, MAX_WINDOW_MS, TranscriptWindow
from transcriber.stem.explicit_notation import NAMED_SYMBOL_RULE, NOTATION_VERSION
from transcriber.stem.notation_latex import LATEX_VERSION
from transcriber.stem.notation_narration import NARRATION_NOTATION_VERSION, recognize_window

from .implementation_binding import source_hashes
from .sample_checkpoints import (OUTPUT_ROOT, PROFILE_KEYS, FORMULA_HINT, checkpoint_directories,
                                 read_checkpoint, window_paths, rank, offer, ordered, link_like)
from .corpus_model import strict_object
from .notation_artifact import retained_windows
from .notation_compare import checked_windows
from .notation_publish import read_candidate

SCHEMA = "fitbaus.stem.failure-inventory/v1"
EXPORT_SCHEMA = "fitbaus.stem.retained-transcripts/v1"
MAX_BYTES = 32 * 1024 * 1024
MAX_WINDOWS = 1200
MAX_CUES = 100000
BLOCK_MS = 6 * MAX_WINDOW_MS
CATEGORIES = ("hint_without_match", "hint_symbol_only", "hint_with_expression", "other_recognized")
HINTS = {
    "legacy_math_hint": FORMULA_HINT,
    "function_application": re.compile(r"\b[a-z]\s+(?:(?:double\s+|triple\s+)?prime\s+)?of\s+(?:[a-z]\b|pi\b|theta\b|[0-9]|the\s+quantity\b|zero\b|one\b|two\b|three\b)|\b[a-z]\s*\(", re.I),
    "named_symbols": re.compile(r"\b(?:pi|theta|alpha|beta|gamma|delta|epsilon|lambda|sigma|omega|infinity)\b|[α-ωΑ-Ω∞]", re.I),
    "calculus_series": re.compile(r"\b(?:limit|summation|sum\s+from|integral|derivative|differential|tends\s+to|approaches|partial\s+derivative)\b", re.I),
    "spoken_operators": re.compile(r"\b(?:plus|minus|times|over|is\s+equal|equals\s+to|open\s+parenthes[ie]s|close\s+parenthes[ie]s|quantity|prime)\b", re.I),
}

CONSTRUCT_HINTS = {
    "summation": re.compile(r"∑|\b(?:summations?|sum\s+(?:from|over|of))\b", re.I),
    "integral": re.compile(r"∫|\b(?:integrals?|integrate[ds]?|integration)\b", re.I),
    "limit": re.compile(r"\b(?:limits?|tends\s+to|approaches)\b", re.I),
    "derivative": re.compile(r"\b(?:derivatives?|differentiat(?:e[ds]?|ion)|differentials?)\b", re.I),
    "logarithm": re.compile(r"\b(?:logarithms?|log\s+(?:base|of)|natural\s+log|ln)\b", re.I),
}
CONSTRUCT_STATES = ("uncovered", "partial_marker", "covered_marker")


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def partition(seed, book_key, start_ms):
    return "holdout" if rank(seed, "failure-inventory-block-v1", [book_key, start_ms // BLOCK_MS]) % 4 == 0 else "development"


def checkpoint_scope(work, book, profile_key):
    dirs = list(checkpoint_directories(work, [book], profile_key))
    if len(dirs) != 1:
        raise ValueError("Select exactly one heavy checkpoint book and profile")
    key, directory = dirs[0]
    windows = []
    consumed = cues = 0
    for path in window_paths(directory):
        window, _ = read_checkpoint(path, key)
        consumed += len(canonical(window.to_json()))
        cues += len(window.cues)
        if consumed > MAX_BYTES or cues > MAX_CUES:
            raise ValueError("Retained source exceeds review budget")
        windows.append(window)
    if not windows:
        raise ValueError("No retained checkpoints")
    identity = windows[0].identity
    scope = {"kind": "heavy_checkpoint", "source_id": identity.source_id, "item_id": identity.item_id,
             "revision": identity.audio_revision, "profile": PROFILE_KEYS[directory.name],
             "parent_id": None, "duration_ms": None}
    return scope, windows


def candidate_scope(work, candidate_id):
    _, candidate = read_candidate(work, candidate_id)
    binding = candidate["identity"]
    identity = AudioIdentity(binding["source_id"], binding["item_id"], binding["audio_revision"])
    profile, duration = binding["profile"], binding["duration_ms"]
    windows, records = [], []
    transcript = hashlib.sha256()
    total = cues = 0
    cursor = 0
    for window in checked_windows(retained_windows(work, identity, profile, duration), candidate):
        raw = canonical(window.to_json())
        total += len(raw) + 1
        cues += len(window.cues)
        if (total > MAX_BYTES or cues > MAX_CUES or len(windows) >= MAX_WINDOWS
                or window.start_ms != cursor):
            raise ValueError("Retained candidate source exceeds audit budget or is incomplete")
        transcript.update(raw + b"\n")
        records.append({"start_ms": window.start_ms, "end_ms": window.end_ms,
                        "sha256": hashlib.sha256(raw).hexdigest(), "cue_count": len(window.cues)})
        windows.append(window)
        cursor = window.end_ms
    if (cursor != duration or records != candidate["source_windows"]
            or transcript.hexdigest() != binding["transcript_sha256"]):
        raise ValueError("Retained candidate source mismatch")
    scope = {"kind": "heavy_checkpoint", "source_id": identity.source_id,
             "item_id": identity.item_id, "revision": identity.audio_revision,
             "profile": profile, "parent_id": None, "duration_ms": None}
    return scope, windows


def export_scope(path):
    if link_like(path) or not path.is_file():
        raise ValueError("Expected an ordinary retained export file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 6)
    if len(raw) > MAX_BYTES + 5:
        raise ValueError("Retained export exceeds byte budget")
    text = raw.decode("utf-8-sig").rstrip("\r\n")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Retained export exceeds byte budget")
    pack = json.loads(text, object_pairs_hook=strict_object)
    if set(pack) != {"schema", "scope", "windows"} or pack["schema"] != EXPORT_SCHEMA:
        raise ValueError("Expected retained transcript export")
    scope = pack["scope"]
    if set(scope) != {"kind", "source_id", "item_id", "revision", "profile", "parent_id", "duration_ms"}:
        raise ValueError("Invalid retained scope")
    if scope["kind"] not in ("live", "prepared"):
        raise ValueError("Invalid retained scope kind")
    if not isinstance(pack["windows"], list) or not 0 < len(pack["windows"]) <= MAX_WINDOWS:
        raise ValueError("Invalid retained window count")
    windows = []
    for value in pack["windows"]:
        identity = AudioIdentity(value["source_id"], value["item_id"], value["audio_revision"])
        window = TranscriptWindow(identity, value["coverage"]["start_ms"], value["coverage"]["end_ms"],
                                  tuple(Cue(row["start_ms"], row["end_ms"], row["text"]) for row in value["cues"]))
        if window.to_json() != value:
            raise ValueError("Retained window does not match transcript contract")
        windows.append(window)
    return scope, windows


def validate_source(scope, windows):
    identity = AudioIdentity(scope["source_id"], scope["item_id"], scope["revision"])
    profile = scope["profile"]
    if not isinstance(profile, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", profile):
        raise ValueError("Invalid transcript profile")
    parent, duration = scope["parent_id"], scope["duration_ms"]
    if scope["kind"] == "prepared":
        if not isinstance(parent, str) or not re.fullmatch(r"[0-9a-f]{64}", parent):
            raise ValueError("Invalid prepared parent")
        if type(duration) is not int or not 0 < duration <= MAX_WINDOWS * MAX_WINDOW_MS:
            raise ValueError("Invalid prepared duration")
    elif parent is not None or duration is not None:
        raise ValueError("Unexpected live or checkpoint provenance")
    if not 0 < len(windows) <= MAX_WINDOWS:
        raise ValueError("Invalid window count")
    previous_end = -1
    records = []
    total_bytes = total_cues = 0
    for window in windows:
        if (window.identity != identity or window.start_ms % MAX_WINDOW_MS
                or window.start_ms < previous_end or previous_end > 0 and previous_end % MAX_WINDOW_MS
                or window.end_ms > MAX_WINDOWS * MAX_WINDOW_MS
                or duration is not None and window.end_ms != min(window.start_ms + MAX_WINDOW_MS, duration)):
            raise ValueError("Mixed, overlapping or noncanonical retained windows")
        raw = canonical(window.to_json())
        total_bytes += len(raw)
        total_cues += len(window.cues)
        if len(raw) > 1024 * 1024 or total_bytes > MAX_BYTES or total_cues > MAX_CUES:
            raise ValueError("Retained source exceeds review budget")
        previous_end = window.end_ms
        records.append({"start_ms": window.start_ms, "end_ms": window.end_ms,
                        "sha256": hashlib.sha256(raw).hexdigest()})
    return identity, records


def contiguous(left, right):
    return left is not None and right is not None and left.end_ms == right.start_ms


def hint_names(cue, following):
    source = cue.text
    if following is not None and 0 <= following.start_ms - cue.end_ms <= 1000:
        source += " " + following.text
    return [name for name, pattern in HINTS.items()
            if any(match.start() < len(cue.text) for match in pattern.finditer(source))]


def construct_markers(cue, index, matches):
    spans = [(span["start"], span["end"]) for row in matches
             for span in row["spans"] if span["cue_index"] == index]
    result = []
    for name, pattern in CONSTRUCT_HINTS.items():
        for marker in pattern.finditer(cue.text):
            start, end = marker.span()
            if any(a <= start and end <= b for a, b in spans):
                state = "covered_marker"
            elif any(a < end and start < b for a, b in spans):
                state = "partial_marker"
            else:
                state = "uncovered"
            result.append({"construct": name, "start": start, "end": end, "state": state})
    return result


def context_rows(window, index, previous, following):
    first = max(0, index - 2)
    last = min(len(window.cues), index + 3)
    rows = [(window.start_ms, i, window.cues[i]) for i in range(first, last)]
    if previous is not None and index < 2:
        rows = [(previous.start_ms, i, previous.cues[i])
                for i in range(max(0, len(previous.cues) - (2 - index)), len(previous.cues))] + rows
    if following is not None and index + 3 > len(window.cues):
        rows += [(following.start_ms, i, cue)
                 for i, cue in enumerate(following.cues[:index + 3 - len(window.cues)])]
    return [{"window_start_ms": start, "cue_index": i, **asdict(cue),
             "anchor": start == window.start_ms and i == index}
            for start, i, cue in rows]


def build(scope, windows, *, seed=42, per_queue=60, incident=False, focus_constructs=False, candidate_id=None):
    if type(seed) is not int or not 0 <= seed < 2**32 or type(per_queue) is not int or not 1 <= per_queue <= 100:
        raise ValueError("Invalid review sampling configuration")
    identity, records = validate_source(scope, windows)
    key = identity.cache_key()
    groups = ["development" if incident else partition(seed, key, window.start_ms)
              for window in windows]
    heaps = {name: [] for name in ("uniform", *CATEGORIES)}
    if focus_constructs:
        heaps = {name + ":" + state: [] for name in CONSTRUCT_HINTS for state in CONSTRUCT_STATES}
    construct_counts = {name: Counter() for name in CONSTRUCT_HINTS}
    counts = Counter()
    hints = Counter()
    window_counts = Counter()
    started = time.perf_counter()
    for i, window in enumerate(windows):
        group = groups[i]
        window_counts[group] += 1
        if group != "development":
            continue
        before = windows[i - 1] if i and contiguous(windows[i - 1], window) else None
        after = windows[i + 1] if i + 1 < len(windows) and contiguous(window, windows[i + 1]) else None
        previous = before if i and groups[i - 1] == group else None
        following = after if i + 1 < len(windows) and groups[i + 1] == group else None
        if before is not previous or after is not following:
            window_counts["partition_edge_windows"] += 1
            continue
        recognized = recognize_window(window, following, previous).matches
        by_cue = defaultdict(list)
        for match in recognized:
            entry = {"latex": match.latex, "rule": match.rule, "spans": [asdict(span) for span in match.spans]}
            for span in match.spans:
                by_cue[span.cue_index].append(entry)
            counts["recognized_expressions"] += 1
            counts["named_symbol_expressions"] += int(match.rule == NAMED_SYMBOL_RULE)
        counts["scanned_windows"] += 1
        counts["scanned_ms"] += window.end_ms - window.start_ms
        for index, cue in enumerate(window.cues):
            next_cue = window.cues[index + 1] if index + 1 < len(window.cues) else (
                following.cues[0] if following is not None and following.cues else None)
            tags = hint_names(cue, next_cue)
            matches = by_cue[index]
            counts["scanned_cues"] += 1
            counts["hint_cues"] += bool(tags)
            counts["recognized_cues"] += bool(matches)
            hints.update(tags)
            category = None
            if tags:
                category = ("hint_without_match" if not matches else "hint_symbol_only"
                            if all(row["rule"] == NAMED_SYMBOL_RULE for row in matches) else "hint_with_expression")
            elif matches:
                category = "other_recognized"
            if category:
                counts[category] += 1
            case_id = digest([key, scope["profile"], scope["parent_id"], records[i]["sha256"], index])
            row = {"id": case_id, "window_start_ms": window.start_ms, "window_sha256": records[i]["sha256"],
                   "cue_index": index, "start_ms": cue.start_ms, "end_ms": cue.end_ms,
                   "hints": tags, "category": category, "baseline": matches,
                   "context": context_rows(window, index, previous, following), "expected": None}
            if focus_constructs:
                markers = construct_markers(cue, index, matches)
                row["construct_markers"] = markers
                queues = set()
                for marker in markers:
                    name, state = marker["construct"], marker["state"]
                    construct_counts[name][state] += 1
                    queues.add(name + ":" + state)
                for queue in sorted(queues):
                    offer(heaps[queue], per_queue, row, rank(seed, queue, case_id))
            else:
                offer(heaps["uniform"], per_queue, row, rank(seed, "uniform", case_id))
                if category:
                    offer(heaps[category], per_queue, row, rank(seed, category, case_id))
    if not counts["scanned_cues"]:
        raise ValueError("No development cues outside partition edges; use --incident for a development-only source")
    selected = {}
    for queue, heap in heaps.items():
        for row in ordered(heap):
            if row["id"] not in selected:
                selected[row["id"]] = {**row, "review_queues": []}
            selected[row["id"]]["review_queues"].append(queue)
    pack = {"schema": SCHEMA, "scope": scope, "book_key": key,
            "source_snapshot_sha256": digest({"scope": scope, "windows": records}),
            "source_windows": records, "policy": [NOTATION_VERSION, LATEX_VERSION, NARRATION_NOTATION_VERSION],
            "implementation_sha256": digest(source_hashes(("failure_inventory.py",))),
            "seed": seed, "block_ms": BLOCK_MS, "partition": "incident_development_only" if incident else "development",
            "per_queue": per_queue, "window_counts": dict(window_counts),
            "counts": dict(counts), "hint_counts": dict(hints), "cases": list(selected.values()),
            "labels_complete": False, "recognition_qualified": False}
    if focus_constructs:
        pack["focus"] = "construct_markers"
        pack["construct_counts"] = {name: {state: counter[state] for state in CONSTRUCT_STATES}
                                    for name, counter in construct_counts.items()}
    if candidate_id is not None:
        pack["baseline_candidate_id"] = candidate_id
    pack["inventory_sha256"] = digest(pack)
    return pack, time.perf_counter() - started


def report_html(pack):
    escape = lambda value: html.escape(str(value), quote=True)
    parts = ['<!doctype html><html lang="en"><meta charset="utf-8"><title>STEM failure inventory</title>',
             '<style>body{font:16px system-ui;max-width:1000px;margin:40px auto;padding:0 20px;color:#222;background:#fafafa}article{border:1px solid #ccc;background:white;padding:18px;margin:18px 0;border-radius:8px}pre{white-space:pre-wrap;overflow-wrap:anywhere}mark{background:#ffe28a}.muted{color:#666}code{overflow-wrap:anywhere}</style>',
             '<h1>STEM failure inventory</h1><p>Development sample only. Hints and matches are review candidates, not truth labels or measured errors. LaTeX is shown as text. No holdout narration is included.</p>',
             '<pre>' + escape(json.dumps({"scope": pack["scope"], "counts": pack["counts"],
                                         "window_counts": pack["window_counts"], "policy": pack["policy"],
                                         "partition": pack["partition"]}, indent=2)) + '</pre>']
    if "construct_counts" in pack:
        parts.append("<h2>Construct markers (not error labels)</h2><pre>" +
                     escape(json.dumps(pack["construct_counts"], indent=2)) + "</pre>")
    for case in pack["cases"]:
        parts.append('<article><h2>' + escape(" · ".join(case["review_queues"])) + '</h2><p class="muted">'
                     + escape(str(case["start_ms"]) + " ms · " + case["id"]) + '</p>')
        for cue in case["context"]:
            text = escape(cue["text"])
            parts.append('<p>' + ('<mark>' + text + '</mark>' if cue["anchor"] else text) + '</p>')
        if "construct_markers" in case:
            parts.append("<pre>" + escape(json.dumps(case["construct_markers"], indent=2)) + "</pre>")
        parts.append('<h3>Baseline output</h3>')
        for match in case["baseline"]:
            parts.append('<pre>' + escape(match["latex"]) + '\n' +
                         escape(" | ".join(span["source_text"] for span in match["spans"])) + '</pre>')
        if not case["baseline"]:
            parts.append('<p>No annotation.</p>')
        parts.append('<p class="muted">Expected: not reviewed</p></article>')
    return ("\n".join(parts) + "</html>\n").encode("utf-8")


def save(pack, name, root=OUTPUT_ROOT):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", name):
        raise ValueError("Use a simple report name without extension")
    if any(link_like(path) for path in (root, *root.parents)):
        raise ValueError("Report directory must not traverse a link")
    raw = canonical(pack)
    page = report_html(pack)
    if max(len(raw), len(page)) > MAX_BYTES:
        raise ValueError("Review report exceeds size budget")
    root.mkdir(parents=True, exist_ok=True)
    created = []
    try:
        for path, content in ((root / (name + ".json"), raw), (root / (name + ".html"), page)):
            with path.open("xb") as stream:
                created.append(path)
                stream.write(content)
    except BaseException:
        for path in created:
            path.unlink()
        raise
    return tuple(created)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline development failure inventory for the production recognizer")
    parser.add_argument("--work-dir", type=Path, default=OUTPUT_ROOT.parent)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--book")
    mode.add_argument("--vega-export", type=Path)
    mode.add_argument("--baseline-id", help="Select the exact retained source of a notation candidate")
    parser.add_argument("--focus-constructs", action="store_true", help="Sample each calculus/logarithm marker by annotation overlap")
    parser.add_argument("--profile-key")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--per-queue", type=int, default=60)
    parser.add_argument("--incident", action="store_true",
                        help="Treat entire audiobook as development-only; exclude from future holdout")
    parser.add_argument("--name", required=True)
    args = parser.parse_args(argv)
    if args.book is None and args.profile_key is not None:
        parser.error("Profile selection is only available with --book")
    try:
        if args.baseline_id is not None:
            scope, windows = candidate_scope(args.work_dir, args.baseline_id)
        elif args.vega_export is not None:
            scope, windows = export_scope(args.vega_export)
        else:
            scope, windows = checkpoint_scope(args.work_dir, args.book, args.profile_key)
        pack, elapsed = build(scope, windows, seed=args.seed, per_queue=args.per_queue,
                              incident=args.incident, focus_constructs=args.focus_constructs,
                              candidate_id=args.baseline_id)
        paths = save(pack, args.name)
        print(json.dumps({"inventory_sha256": pack["inventory_sha256"], "policy": pack["policy"],
                          "counts": pack["counts"], "window_counts": pack["window_counts"],
                          "hint_counts": pack["hint_counts"],
                          **({"construct_counts": pack["construct_counts"]} if args.focus_constructs else {}),
                          "review_cases": len(pack["cases"]),
                          "elapsed_seconds": round(elapsed, 3), "recognition_qualified": False,
                          "outputs": [str(path) for path in paths]}, indent=2))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
        parser.exit(1, "Failure inventory failed: " + type(error).__name__ +
                    "; check retained source, report name and limits. If no development windows remain, use --incident.\n")


if __name__ == "__main__":
    main()
