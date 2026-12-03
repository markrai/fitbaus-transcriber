import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys

SCHEMA = "fitbaus.stem.retained-transcripts/v1"
MAX_BYTES = 32 * 1024 * 1024
MAX_WINDOWS = 1200
MAX_SCOPES = 2048


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def scope_id(scope):
    return hashlib.sha256(canonical(scope)).hexdigest()


def connect(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return db


def scopes(db, kind):
    if kind == "live":
        sql = """SELECT source_id,item_id,revision,profile,NULL AS parent_id,
                 NULL AS duration_ms,count(*) AS windows,sum(end_ms-start_ms) AS covered_ms
                 FROM jobs WHERE state='ready' GROUP BY source_id,item_id,revision,profile"""
    else:
        sql = """SELECT b.source_id,b.item_id,b.revision,b.profile,b.id AS parent_id,
                 b.duration_ms,count(*) AS windows,sum(w.end_ms-w.start_ms) AS covered_ms
                 FROM books b JOIN windows w ON w.parent_id=b.id
                 WHERE w.end_ms<=b.cursor_ms GROUP BY b.id"""
    result = []
    for row in db.execute(sql + " LIMIT ?", (MAX_SCOPES + 1,)):
        if len(result) >= MAX_SCOPES:
            raise ValueError("Too many retained scopes")
        scope = {key: row[key] for key in ("source_id", "item_id", "revision", "profile",
                                           "parent_id", "duration_ms")}
        scope["kind"] = kind
        result.append({"scope_id": scope_id(scope), "scope": scope,
                       "windows": row["windows"], "covered_ms": row["covered_ms"]})
    return sorted(result, key=lambda row: row["scope_id"])


def export(db, entry):
    scope = entry["scope"]
    if not 0 < entry["windows"] <= MAX_WINDOWS:
        raise ValueError("Window count exceeds export budget")
    if scope["kind"] == "live":
        sql = """SELECT start_ms,end_ms,result_bytes,result FROM jobs
                 WHERE state='ready' AND source_id=? AND item_id=? AND revision=? AND profile=?
                 ORDER BY start_ms"""
        args = tuple(scope[key] for key in ("source_id", "item_id", "revision", "profile"))
    else:
        sql = """SELECT w.start_ms,w.end_ms,w.result_bytes,w.result FROM windows w
                 JOIN books b ON b.id=w.parent_id WHERE b.id=? AND w.end_ms<=b.cursor_ms
                 ORDER BY w.start_ms"""
        args = (scope["parent_id"],)
    windows = []
    consumed = 0
    for row in db.execute(sql, args):
        if (type(row["result"]) is not str or not 0 < row["result_bytes"] <= 1024 * 1024
                or len(row["result"].encode("utf-8")) != row["result_bytes"]):
            raise ValueError("Invalid retained transcript size")
        consumed += row["result_bytes"]
        if consumed > MAX_BYTES or len(windows) >= MAX_WINDOWS:
            raise ValueError("Retained transcript export exceeds budget")
        value = json.loads(row["result"])
        if (value["coverage"] != {"start_ms": row["start_ms"], "end_ms": row["end_ms"]}
                or value["source_id"] != scope["source_id"] or value["item_id"] != scope["item_id"]
                or value["audio_revision"] != scope["revision"]):
            raise ValueError("Retained transcript identity mismatch")
        windows.append(value)
    if len(windows) != entry["windows"]:
        raise ValueError("Retained scope changed during export")
    pack = {"schema": SCHEMA, "scope": scope, "windows": windows}
    raw = canonical(pack)
    if len(raw) > MAX_BYTES:
        raise ValueError("Export exceeds byte budget")
    return raw


def run(data, selected=None):
    inventory = []
    result = None
    for kind, path in (("live", data / "queue" / "jobs.sqlite3"),
                       ("prepared", data / "background" / "background.sqlite3")):
        if not path.exists():
            continue
        with closing(connect(path)) as db:
            entries = scopes(db, kind)
            if selected is None:
                inventory.extend(entries)
            else:
                for entry in entries:
                    if entry["scope_id"] == selected:
                        if result is not None:
                            raise ValueError("Ambiguous retained scope")
                        result = export(db, entry)
    if selected is None:
        return canonical({"schema": SCHEMA, "scopes": inventory})
    if result is None:
        raise ValueError("Selected retained scope not found")
    return result



BASELINE_REVISION = "34e89522280507a66b680547a5421c664ed54438"
BASELINE_BLOBS = {
    "contract.py": "bfa3fdb226ca0a283f26ab63f78ab16b3585bd1a",
    "stem/__init__.py": "73f556e2f544fc1eab680ae029694f5daac94df9",
    "stem/explicit_notation.py": "9b4d5d8ce9af8bd0193f88d70bfa95f97ef4e0a4",
    "stem/expression.py": "8894821aff982c2becc48556a85455968d8426cb",
    "stem/latex_validation.py": "126ad9f25d01ab8333399c0031328654d9791519",
    "stem/notation_latex.py": "8a0c88b6d1088d84579e0dddd5c10eecf3a2e4d9",
    "stem/notation_narration.py": "b73f0c93d0708dc2217e6ab4fb08aee88f422614",
    "stem/parser.py": "29e0d71f9d4891d18ad8b28ae94435f5b53854a4",
    "stem/spoken_numbers.py": "7d417f6ddfd915fc644ec7161ca76c96d7bc78dd",
    "stem/tokenizer.py": "ecb7a1770932e626b886c6f5098ca671ce8a1e79"
}


def baseline_identity():
    import transcriber
    root = Path(transcriber.__file__).resolve().parent
    changed = []
    for name, expected in BASELINE_BLOBS.items():
        raw = (root / name).read_bytes()
        actual = hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()
        if actual != expected:
            changed.append(name)
    return {"revision": BASELINE_REVISION, "identical_recognition_sources": not changed,
            "changed_files": changed, "independent_old_execution": False}


def read_cache(path, key, validate):
    if not path.is_file():
        return {"state": "missing_database"}, None
    with closing(connect(path)) as db:
        row = db.execute("SELECT size,length(payload) AS actual,sha256 FROM entries WHERE key=?",
                         (key,)).fetchone()
        if row is None:
            return {"state": "missing_entry"}, None
        if not 0 < row["size"] <= 4 * 1024 * 1024 or row["size"] != row["actual"]:
            return {"state": "invalid_size"}, None
        raw = db.execute("SELECT payload FROM entries WHERE key=?", (key,)).fetchone()[0]
        try:
            if not isinstance(raw, bytes) or hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise ValueError("Digest mismatch")
            value = json.loads(raw)
            if canonical(value) != raw or hashlib.sha256(canonical(value["binding"])).hexdigest() != key:
                raise ValueError("Binding mismatch")
            validate(value)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
            return {"state": "invalid_payload"}, None
        return {"state": "validated", "candidate_id": row["sha256"],
                "summary": value["summary"], "png_count": len(value["pngs"])}, value


def observed_duration(data, scope):
    path = data / "stem-relevance" / "relevance.sqlite3"
    if not path.is_file():
        return None
    with closing(connect(path)) as db:
        rows = db.execute("""SELECT DISTINCT json_extract(CAST(payload AS TEXT),'$.scope.duration_ms')
            FROM observations WHERE json_extract(CAST(payload AS TEXT),'$.scope.identity.source_id')=?
            AND json_extract(CAST(payload AS TEXT),'$.scope.identity.item_id')=?
            AND json_extract(CAST(payload AS TEXT),'$.scope.identity.audio_revision')=?
            AND json_extract(CAST(payload AS TEXT),'$.scope.profile')=?
            AND json_extract(CAST(payload AS TEXT),'$.scope.parent_id') IS ? LIMIT 2""",
                          tuple(scope[k] for k in ("source_id", "item_id", "revision", "profile", "parent_id"))).fetchall()
    if len(rows) == 1 and type(rows[0][0]) is int:
        return rows[0][0]
    return None


def staged_candidate(data, identity, profile, duration):
    from transcriber.background import BookJob, HEAVY_MODEL, heavy_profile
    from transcriber.config import Config
    from transcriber.notation_delivery import validate_candidate, verify_transcript
    from transcriber.visual_delivery import MAX_CANDIDATE_BYTES
    config = Config.from_env().engine
    if profile != heavy_profile(config):
        return {"state": "not_large_v3"}, None
    path = data / "background" / "background.sqlite3"
    if not path.is_file():
        return {"state": "missing_database"}, None
    job = BookJob(identity, HEAVY_MODEL, profile, duration, 0, duration, "completed", None)
    with closing(connect(path)) as db:
        row = db.execute("""SELECT candidate_id,payload_bytes,length(payload) AS actual
            FROM notation_candidates WHERE parent_id=?""", (job.id,)).fetchone()
        if row is None:
            return {"state": "missing_entry"}, None
        if not 0 < row["payload_bytes"] <= MAX_CANDIDATE_BYTES or row["actual"] != row["payload_bytes"]:
            return {"state": "invalid_size"}, None
        raw = db.execute("SELECT payload FROM notation_candidates WHERE parent_id=?", (job.id,)).fetchone()[0]
        try:
            value, stored = validate_candidate(raw, row["candidate_id"], config)
            if stored != job:
                raise ValueError("Parent mismatch")
            verify_transcript(db, job, value)
        except (ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            return {"state": "invalid_payload"}, None
        return {"state": "validated", "candidate_id": row["candidate_id"], "policy": value["policy"]}, value


def match_key(row):
    return canonical({k: row[k] for k in ("latex", "rule", "spans")})


def inspect_target(cue, index, matches, annotations, edge_keys, asset_state):
    relevant = [m for m in matches if any(span["cue_index"] == index for span in m["spans"])]
    assets = [m for m in annotations if any(span["cue_index"] == index for span in m["spans"])]
    keys = {match_key(m) for m in assets}
    return {"cue_index": index, "start_ms": cue.start_ms, "end_ms": cue.end_ms, "text": cue.text,
            "recognized": [{**m, "asset_status": "present" if match_key(m) in keys
                            else "withheld_missing_neighbor" if match_key(m) in edge_keys
                            else "absent_from_validated_assets" if asset_state == "validated"
                            else "asset_unverified"} for m in relevant],
            "annotations": [{k: m[k] for k in ("latex", "rule", "spans", "png_sha256")} for m in assets],
            "asset_only_count": sum(match_key(m) not in {match_key(x) for x in relevant} for m in assets)}


def diagnose(data, selected, duration_ms=None, position_ms=None):
    from dataclasses import asdict
    from transcriber.background import PreparedSpec
    from transcriber.contract import AudioIdentity, Cue, TranscriptWindow
    from transcriber.jobs import JobSpec
    from transcriber.notation_window import SourceWindow, WindowEvidence, validate_payload
    from transcriber.stem.notation_narration import recognize_window
    from transcriber.stem.notation_render import renderer_identity
    from transcriber.visual_delivery import canonical as service_canonical
    pack = json.loads(run(data, selected))
    scope = pack["scope"]
    identity = AudioIdentity(scope["source_id"], scope["item_id"], scope["revision"])
    duration = scope["duration_ms"] or duration_ms or observed_duration(data, scope)
    if duration_ms is not None and duration != duration_ms:
        raise ValueError("Duration mismatch")
    if type(duration) is not int or not 0 < duration <= 360000000:
        raise ValueError("Exact book duration required; use --duration-ms")
    if position_ms is not None and not 0 <= position_ms < duration:
        raise ValueError("Playback position outside book")
    sources = []
    for value in pack["windows"]:
        start, end = value["coverage"]["start_ms"], value["coverage"]["end_ms"]
        if start % 300000 or end != min(start + 300000, duration):
            raise ValueError("Noncanonical transcript window")
        w = TranscriptWindow(identity, start, end, tuple(Cue(c["start_ms"], c["end_ms"], c["text"]) for c in value["cues"]))
        if w.to_json() != value:
            raise ValueError("Invalid retained transcript")
        args = (identity, start, end, scope["profile"])
        spec = PreparedSpec(*args, scope["parent_id"]) if scope["parent_id"] is not None else JobSpec(*args)
        sources.append(SourceWindow(spec, w))
    by_start = {w.window.start_ms: w for w in sources}
    if len(by_start) != len(sources):
        raise ValueError("Duplicate transcript windows")
    staged, staged_value = staged_candidate(data, identity, scope["profile"], duration)
    renderer = renderer_identity()
    baseline = baseline_identity()
    reports = []
    pattern = re.compile(r"\b(?:theta|pi)\b|[θΘπΠ]", re.I)
    candidates = []
    for current in sources:
        w = current.window
        if position_ms is not None:
            if not w.start_ms <= position_ms < w.end_ms:
                continue
            indices = [i for i, cue in enumerate(w.cues) if cue.start_ms <= position_ms < cue.end_ms]
            if not indices:
                indices = sorted(range(len(w.cues)), key=lambda i: abs(w.cues[i].start_ms - position_ms))[:1]
        else:
            indices = [i for i, cue in enumerate(w.cues) if pattern.search(cue.text)]
        if indices:
            candidates.append((current, indices))
    for current, indices in candidates[:12]:
        w = current.window
        previous = by_start.get(w.start_ms - 300000)
        following = by_start.get(w.end_ms)
        evidence = WindowEvidence(current, duration, previous, following)
        matches = recognize_window(w, following.window if following else None,
                                   previous.window if previous else None).matches
        normalized = [{"latex": m.latex, "rule": m.rule, "spans": [asdict(s) for s in m.spans]} for m in matches]
        edges = {match_key(row) for row, m in zip(normalized, matches) if evidence.uncertain_edge(m)}
        binding = evidence.binding(renderer)
        key = hashlib.sha256(service_canonical(binding)).hexdigest()
        local, value = read_cache(data / "local-notation" / "notation.sqlite3", key,
                                  lambda value: validate_payload(value, evidence, binding))
        chosen = "local" if staged["state"] not in ("invalid_size", "invalid_payload") else "staged_error_local_not_verified"
        annotations = value["annotations"] if value is not None else []
        asset_state = local["state"] if chosen == "local" else "staged_error"
        if staged_value is not None:
            source = next((row for row in staged_value["source_windows"]
                           if row["start_ms"] == w.start_ms), None)
            if source is not None and source["sha256"] == current.sha256:
                chosen = "staged"
                annotations = [row for row in staged_value["annotations"] if row["window_start_ms"] == w.start_ms]
                asset_state = "validated"
            else:
                chosen = "staged_window_mismatch"
                asset_state = "staged_window_mismatch"
                annotations = []
        reports.append({"window_start_ms": w.start_ms, "window_sha256": current.sha256,
                        "job_id": current.spec.id, "preceding": binding["preceding"],
                        "following": binding["following"], "cache_key": key, "local_cache": local,
                        "expected_asset_route": chosen, "recognized_count": len(matches),
                        "baseline_equivalence": "identical_sources_same_input_expected" if baseline["identical_recognition_sources"] else "unverified",
                        "target_count": len(indices), "targets": [inspect_target(w.cues[i], i, normalized, annotations,
                                                                                edges if chosen == "local" else set(),
                                                                                asset_state) for i in indices[:12]]})
    return {"schema": "fitbaus.stem.pipeline-diagnostic/v1", "scope": scope, "duration_ms": duration,
            "baseline": baseline, "renderer": renderer, "staged": staged,
            "matching_windows": len(candidates), "reported_windows": len(reports),
            "windows": reports, "http_delivery_verified": False, "bike_presentation_verified": False,
            "note": "Read-only retained snapshot; no inference, rendering, scheduling or historical cache comparison."}


def main():
    parser = argparse.ArgumentParser(description="Read-only local administrator transcript export")
    parser.add_argument("--data-dir", type=Path, default=Path("/data"))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inventory", action="store_true")
    mode.add_argument("--scope")
    mode.add_argument("--diagnose")
    parser.add_argument("--duration-ms", type=int)
    parser.add_argument("--position-ms", type=int)
    args = parser.parse_args()
    selected = args.scope or args.diagnose
    if selected is not None and not re.fullmatch(r"[0-9a-f]{64}", selected):
        parser.error("Use an exact scope ID from inventory")
    try:
        if args.diagnose is not None:
            result = canonical(diagnose(args.data_dir, args.diagnose, args.duration_ms, args.position_ms))
        else:
            result = run(args.data_dir, args.scope)
        sys.stdout.buffer.write(result + b"\n")
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError) as error:
        parser.exit(1, "Retained transcript operation failed: " + type(error).__name__ +
                    "; check scope, exact duration, database and size limits.\n")


if __name__ == "__main__":
    main()
