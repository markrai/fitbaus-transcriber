from contextlib import closing
import hashlib
from pathlib import Path
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from transcriber.contract import AudioIdentity, Cue, MAX_WINDOW_MS, TranscriptWindow
from stem.failure_inventory import (build, canonical, candidate_scope, construct_markers, context_rows, export_scope, hint_names,
                                    partition, report_html, save)
from tools.export_retained_transcripts import (inspect_target, match_key, read_cache, run)

W = MAX_WINDOW_MS
IDENTITY = AudioIdentity("home", "book", "a" * 64)
SCOPE = {"kind": "live", "source_id": "home", "item_id": "book", "revision": "a" * 64,
         "profile": "tiny:test:auto", "parent_id": None, "duration_ms": None}


def window(index, texts):
    start = index * W
    return TranscriptWindow(IDENTITY, start, start + W,
                            tuple(Cue(start + i * 3000, start + i * 3000 + 2000, text)
                                  for i, text in enumerate(texts)))


class FailureInventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_actual_baseline_and_independent_review_queues(self):
        windows = [window(0, ("F of pi.", "F of x.", "Ordinary prose.",
                              "At this point x squared.", "HTML example: <script>alert(1)</script>",
                              "F of pi equals to zero."))]
        pack, _ = build(SCOPE, windows, incident=True)
        self.assertEqual(pack["counts"]["scanned_cues"], 6)
        self.assertEqual(pack["partition"], "incident_development_only")
        by_anchor = {case["cue_index"]: case for case in pack["cases"]}
        self.assertEqual(by_anchor[0]["category"], "hint_symbol_only")
        self.assertEqual(by_anchor[0]["baseline"][0]["latex"], r"\pi")
        self.assertIn("function_application", by_anchor[0]["hints"])
        self.assertEqual(by_anchor[1]["category"], "hint_without_match")
        self.assertEqual(by_anchor[3]["category"], "hint_with_expression")
        self.assertEqual([row["latex"] for row in by_anchor[3]["baseline"]], ["x^{2}"])
        self.assertIsNone(by_anchor[2]["category"])
        self.assertIn("function_application", by_anchor[5]["hints"])
        self.assertFalse(any(match["latex"].endswith("=0") for match in by_anchor[5]["baseline"]))
        self.assertTrue(all(row["expected"] is None for row in pack["cases"]))
        self.assertFalse(pack["recognition_qualified"])
        self.assertEqual(pack, build(SCOPE, windows, incident=True)[0])
        page = report_html(pack)
        self.assertNotIn(b"<script>", page)
        self.assertIn(b"&lt;script&gt;", page)
        paths = save(pack, "review", self.root)
        self.assertEqual(json.loads(paths[0].read_bytes()), pack)
        with self.assertRaises(FileExistsError):
            save(pack, "review", self.root)
        self.assertEqual(len(list(self.root.iterdir())), 2)

    def test_html_like_continuation_preserves_baseline_abstention(self):
        windows = [window(0, ("At this point x squared.", "<script>alert(1)</script>"))]
        pack, _ = build(SCOPE, windows, incident=True)
        by_anchor = {case["cue_index"]: case for case in pack["cases"]}
        self.assertEqual(by_anchor[0]["category"], "hint_without_match")
        self.assertEqual(by_anchor[0]["baseline"], [])
        page = report_html(pack)
        self.assertNotIn(b"<script>", page)
        self.assertIn(b"&lt;script&gt;", page)

    def test_construct_focus_samples_each_marker_and_not_unrelated_prose(self):
        source = ["The integral of x.", "The derivative of y.", "The limit approaches zero.",
                  "The sum from one to five.", "The logarithm of ten.", "Ordinary prose."]
        pack, _ = build(SCOPE, [window(0, source)], incident=True, focus_constructs=True,
                        per_queue=2)
        self.assertEqual(pack["focus"], "construct_markers")
        self.assertEqual(set(pack["construct_counts"]), {"summation", "integral", "limit",
                                                         "derivative", "logarithm"})
        self.assertEqual(sum(pack["construct_counts"]["limit"].values()), 2)
        self.assertEqual(len(pack["cases"]), 5)
        self.assertTrue(all(row["construct_markers"] for row in pack["cases"]))
        self.assertEqual(pack, build(SCOPE, [window(0, source)], incident=True,
                                     focus_constructs=True, per_queue=2)[0])
        self.assertIn(b"not error labels", report_html(pack))

    def test_construct_marker_coverage_requires_exact_overlap(self):
        cue = Cue(0, 1000, "integral x squared")
        for start, end, state in ((9, 18, "uncovered"), (0, 3, "partial_marker"),
                                  (0, 8, "covered_marker")):
            matches = [{"spans": [{"cue_index": 0, "start": start, "end": end}]}]
            self.assertEqual(construct_markers(cue, 0, matches),
                             [{"construct": "integral", "start": 0, "end": 8, "state": state}])

    def test_candidate_source_binds_exact_retained_transcript(self):
        first = window(0, ("The integral of x.",))
        raw = canonical(first.to_json())
        binding = {"source_id": "home", "item_id": "book", "audio_revision": "a" * 64,
                   "profile": "tiny:test:auto", "duration_ms": W,
                   "transcript_sha256": hashlib.sha256(raw + b"\n").hexdigest()}
        candidate = {"identity": binding, "annotations": [],
                     "source_windows": [{"start_ms": 0, "end_ms": W,
                                         "sha256": hashlib.sha256(raw).hexdigest(), "cue_count": 1}]}
        with patch("stem.failure_inventory.read_candidate", return_value=(b"", candidate)), \
                patch("stem.failure_inventory.retained_windows", return_value=iter([first])):
            scope, windows = candidate_scope(self.root, "b" * 64)
            self.assertEqual(scope["kind"], "heavy_checkpoint")
            self.assertEqual(windows, [first])
        binding["transcript_sha256"] = "0" * 64
        with patch("stem.failure_inventory.read_candidate", return_value=(b"", candidate)), \
                patch("stem.failure_inventory.retained_windows", return_value=iter([first])):
            with self.assertRaisesRegex(ValueError, "source mismatch"):
                candidate_scope(self.root, "b" * 64)

    def test_context_and_cross_cue_hints(self):
        left = window(0, ("First.", "Second."))
        right = window(1, ("F of", "pi equals zero.", "End."))
        rows = context_rows(right, 0, left, None)
        self.assertEqual([row["text"] for row in rows],
                         ["First.", "Second.", "F of", "pi equals zero.", "End."])
        self.assertEqual(sum(row["anchor"] for row in rows), 1)
        self.assertIn("function_application", hint_names(right.cues[0], right.cues[1]))

    def test_holdout_not_scanned_or_present_in_development_context(self):
        windows = [window(i, (("holdout secret" if partition(42, IDENTITY.cache_key(), i * W) == "holdout"
                               else "x squared."),)) for i in range(48)]
        pack, _ = build(SCOPE, windows)
        self.assertGreater(pack["window_counts"]["holdout"], 0)
        self.assertGreater(pack["counts"]["scanned_windows"], 0)
        self.assertNotIn("holdout secret", json.dumps(pack))
        for case in pack["cases"]:
            self.assertEqual(partition(42, IDENTITY.cache_key(), case["window_start_ms"]), "development")

    def test_reject_mixed_or_overlapping_windows(self):
        first = window(0, ("x squared.",))
        with self.assertRaises(ValueError):
            build(SCOPE, [first, first], incident=True)
        with self.assertRaises(ValueError):
            build({**SCOPE, "revision": "b" * 64}, [first], incident=True)

    def test_export_inventory_exact_selection_and_read_only(self):
        queue = self.root / "queue"
        queue.mkdir()
        path = queue / "jobs.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE jobs (source_id TEXT, item_id TEXT, revision TEXT, profile TEXT,
                state TEXT, start_ms INTEGER, end_ms INTEGER, result_bytes INTEGER, result TEXT)""")
            for profile, text, state in (("tiny:test:auto", "F of pi equals to zero.", "ready"),
                                         ("base:test:auto", "Different profile.", "ready"),
                                         ("tiny:test:auto", "Not ready.", "failed")):
                raw = canonical(window(0, (text,)).to_json()).decode("ascii")
                db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)",
                           ("home", "book", "a" * 64, profile, state, 0, W, len(raw), raw))
        before = path.read_bytes()
        inventory = json.loads(run(self.root))
        self.assertEqual(len(inventory["scopes"]), 2)
        self.assertNotIn("F of pi", json.dumps(inventory))
        entry = next(row for row in inventory["scopes"] if row["scope"]["profile"] == "tiny:test:auto")
        exported = self.root / "export.json"
        exported.write_bytes(b"\xef\xbb\xbf" + run(self.root, entry["scope_id"]) + b"\n")
        scope, windows = export_scope(exported)
        self.assertEqual(scope, SCOPE)
        self.assertEqual(windows[0].cues[0].text, "F of pi equals to zero.")
        self.assertEqual(path.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "not found"):
            run(self.root, "0" * 64)

    def test_prepared_export_excludes_beyond_cursor_and_keeps_parent(self):
        folder = self.root / "background"
        folder.mkdir()
        parent = "c" * 64
        with closing(sqlite3.connect(folder / "background.sqlite3")) as db, db:
            db.execute("""CREATE TABLE books(id TEXT,source_id TEXT,item_id TEXT,revision TEXT,
                profile TEXT,duration_ms INTEGER,cursor_ms INTEGER)""")
            db.execute("""CREATE TABLE windows(parent_id TEXT,start_ms INTEGER,end_ms INTEGER,
                result_bytes INTEGER,result TEXT)""")
            db.execute("INSERT INTO books VALUES (?,?,?,?,?,?,?)",
                       (parent, "home", "book", "a" * 64, "small:test:auto", 2 * W, W))
            for i in range(2):
                raw = canonical(window(i, ("x squared.",)).to_json()).decode("ascii")
                db.execute("INSERT INTO windows VALUES (?,?,?,?,?)", (parent, i * W, (i + 1) * W, len(raw), raw))
        entry = json.loads(run(self.root))["scopes"][0]
        self.assertEqual(entry["scope"]["parent_id"], parent)
        self.assertEqual(entry["windows"], 1)
        pack = json.loads(run(self.root, entry["scope_id"]))
        self.assertEqual(len(pack["windows"]), 1)


    def test_cache_diagnostic_validates_without_touching_or_creating_database(self):
        path = self.root / "notation.sqlite3"
        value = {"binding": {"test": True}, "annotations": [], "pngs": [],
                 "summary": {"recognized_count": 0, "candidate_count": 0, "withheld_reasons": {}}}
        raw = canonical(value)
        key = hashlib.sha256(canonical(value["binding"])).hexdigest()
        checked = []
        self.assertEqual(read_cache(path, key, checked.append)[0]["state"], "missing_database")
        self.assertFalse(path.exists())
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE entries (key TEXT PRIMARY KEY,payload BLOB,sha256 TEXT,size INTEGER,touched INTEGER)")
            db.execute("INSERT INTO entries VALUES (?,?,?,?,?)",
                       (key, raw, hashlib.sha256(raw).hexdigest(), len(raw), 42))
        before = path.read_bytes()
        info, result = read_cache(path, key, checked.append)
        self.assertEqual(info["state"], "validated")
        self.assertEqual(result, value)
        self.assertEqual(checked, [value])
        self.assertEqual(read_cache(path, "0" * 64, checked.append)[0]["state"], "missing_entry")
        self.assertEqual(path.read_bytes(), before)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE entries SET sha256=?", ("0" * 64,))
        self.assertEqual(read_cache(path, key, checked.append)[0]["state"], "invalid_payload")
        self.assertEqual(len(checked), 1)

    def test_target_diagnostic_distinguishes_recognition_and_assets(self):
        cue = Cue(0, 1000, "Theta.")
        row = {"latex": r"\theta", "rule": "named_math_symbol",
               "spans": [{"cue_index": 0, "start": 0, "end": 5, "start_ms": 0,
                          "end_ms": 1000, "source_text": "Theta"}]}
        asset = {**row, "png_sha256": "a" * 64}
        for annotations, edges, state, expected in (
            ([asset], set(), "validated", "present"),
            ([], {match_key(row)}, "validated", "withheld_missing_neighbor"),
            ([], set(), "validated", "absent_from_validated_assets"),
            ([], set(), "missing_entry", "asset_unverified"),
        ):
            result = inspect_target(cue, 0, [row], annotations, edges, state)
            self.assertEqual(result["recognized"][0]["asset_status"], expected)
        result = inspect_target(cue, 0, [], [asset], set(), "validated")
        self.assertEqual(result["recognized"], [])
        self.assertEqual(result["asset_only_count"], 1)
