import argparse
from collections import Counter
from dataclasses import asdict
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

PREFIX = "v27-confirm-20261206-092917-5809bd82"
APPROVED = {
    "stem": ("cf1a3acd7fb137420de77663e4a8aa3f905622f5e2e5de3bac503d9ca900b798",
             "53c3256a8c1c8aff065e60a5678e3977a2f27a35050372a6c4d8cb9afd57adb3"),
    "non-stem": ("b483625ba26da1c3bee8827026b80a31c8151fa174286bd6a77f0760f373544d",
                 "3da56f600fd7d06dc24443018cc1117aa9fccfea6f200b69ae54aab2738a0abf"),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


BASELINE = "ba0ce5010948aea5147f7ecac2b871467b7dfb9a"
CANDIDATE = "e1278e921c0e61961ed81b298cfc237232b02709"
VERSIONS = {BASELINE: "explicit-narration-v27", CANDIDATE: "explicit-narration-v28"}
LABEL_FILES = {
    "pilot-stem": "v23-holdout-stem-labeled.json",
    "pilot-prose": "v23-holdout-prose-labeled.json",
    "confirmation-stem": PREFIX + "-stem-labeled.json",
    "confirmation-prose": PREFIX + "-non-stem-labeled.json",
}
BASELINE_COUNTS = {"pilot-stem": (29, 0, 7), "pilot-prose": (0, 0, 0),
                   "confirmation-stem": (4, 8, 20), "confirmation-prose": (0, 2, 0)}
EXPECTED_REMOVALS = {
    "confirmation-stem": Counter({
        (2100000, "3-1", 3, 61, 64): 1,
        (2700000, "60-60s", 29, 144, 150): 1,
        (2700000, "60-60s", 29, 244, 250): 1,
        (2700000, "60-60s", 29, 256, 262): 1,
    }),
    "confirmation-prose": Counter({
        (1500000, "2008-9", 37, 43, 49): 1,
        (1800000, "-22", 52, 61, 64): 1,
    }),
}


def canonical_row(row):
    return json.dumps(row, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def delta(before, after):
    old = Counter(map(canonical_row, before))
    new = Counter(map(canonical_row, after))
    return {"before": len(before), "after": len(after), "unchanged": sum((old & new).values()),
            "added": [json.loads(row) for row in sorted((new - old).elements())],
            "removed": [json.loads(row) for row in sorted((old - new).elements())]}


def removal_signature(row):
    spans = row["spans"]
    if len(spans) != 1:
        return None
    span = spans[0]
    return (row["window_start_ms"], row["latex"], span["cue_index"],
            span["start"], span["end"])


def counts(metrics):
    return tuple(metrics[key] for key in ("true_positive", "false_positive", "false_negative"))


def compare(before, after):
    require(before["revision"] == BASELINE and after["revision"] == CANDIDATE,
            "Unexpected comparison revisions")
    require(set(before["corpora"]) == set(after["corpora"]) == {"measurement", *LABEL_FILES},
            "Incomplete comparison")
    report = {}
    for name, old in before["corpora"].items():
        new = after["corpora"][name]
        require(old["binding"] == new["binding"], "Source or labels changed: " + name)
        change = delta(old["rows"], new["rows"])
        expected = EXPECTED_REMOVALS.get(name, Counter())
        change["only_expected_removals"] = (
            not change["added"]
            and Counter(map(removal_signature, change["removed"])) == expected)
        if name == "measurement":
            require(len(old["rows"]) == 726 and old["binding"]["cues"] == 7000,
                    "Measurement baseline differs from reported v27")
        else:
            require(counts(old["metrics"]) == BASELINE_COUNTS[name],
                    "Original v27 baseline score not reproduced: " + name)
            tp, fp, fn = BASELINE_COUNTS[name]
            change["before_metrics"] = old["metrics"]
            change["after_metrics"] = new["metrics"]
            change["expected_score_delta"] = counts(new["metrics"]) == (tp, fp - sum(expected.values()), fn)
        report[name] = change
    gates = all(row["only_expected_removals"] and row.get("expected_score_delta", True)
                for row in report.values())
    return {"schema": "fitbaus.stem.v28-retained-differential/v1", "baseline": BASELINE,
            "candidate": CANDIDATE, "targeted_delta_met": gates, "status": "REVIEW_REQUIRED",
            "semantic_accuracy_qualified": False, "published": False, "corpora": report}


def collect(work, revision, output):
    repo = Path.cwd()
    require(git(repo, "rev-parse", "HEAD") == revision and not git(repo, "status", "--porcelain"),
            "Engine checkout not frozen and clean")
    sys.path.insert(0, str(repo))
    from transcriber.contract import AudioIdentity
    from transcriber.stem.explicit_notation import NOTATION_VERSION
    from transcriber.stem.notation_latex import LATEX_VERSION
    from transcriber.stem.notation_narration import NARRATION_NOTATION_VERSION, recognize_window
    from research.stem.failure_inventory import candidate_scope, checkpoint_scope, export_scope, validate_source, digest
    from research.stem.independent_review import load_pack, sample, score
    from research.stem.notation_compare import MEASUREMENT_BASELINE
    from research.stem.sample_checkpoints import checkpoint_directories, link_like

    require((NOTATION_VERSION, LATEX_VERSION, NARRATION_NOTATION_VERSION)
            == ("explicit-notation-v24", "explicit-ast-latex-v13", VERSIONS[revision]),
            "Engine policy mismatch")
    directory = work / "stem-qualification"
    require(not any(link_like(p) for p in (directory, *directory.parents)), "Unsafe review directory")

    def binding(scope, windows):
        _, records = validate_source(scope, windows)
        return digest({"scope": scope, "windows": records})

    def rows(windows, selected):
        result = []
        for i, window in enumerate(windows):
            if window.start_ms not in selected:
                continue
            matches = recognize_window(window, following_window=windows[i + 1] if i + 1 < len(windows) else None,
                                       preceding_window=windows[i - 1] if i else None).matches
            for match in matches:
                result.append({"window_start_ms": window.start_ms, "latex": match.latex,
                               "rule": match.rule, "spans": [asdict(s) for s in match.spans]})
        return result

    def locate(pack):
        w = pack["cases"][0]["window"]
        key = AudioIdentity(w["source_id"], w["item_id"], w["audio_revision"]).cache_key()
        matches = []
        try:
            candidates = list(checkpoint_directories(work, [key]))
        except ValueError:
            candidates = []
        for book, profile in candidates:
            try:
                scope, windows = checkpoint_scope(work, book, profile.name)
                if binding(scope, windows) == pack["source_sha256"]:
                    matches.append((scope, windows))
            except (OSError, ValueError, TypeError, KeyError):
                continue
        if not matches:
            paths = sorted(set(work.glob("*.json")) | set(directory.glob("*.json")))
            require(len(paths) <= 512, "Too many candidate export files")
            for path in paths:
                try:
                    scope, windows = export_scope(path)
                    if binding(scope, windows) == pack["source_sha256"]:
                        matches.append((scope, windows))
                except (OSError, ValueError, TypeError, KeyError):
                    continue
        require(len(matches) == 1, "Cannot locate unique frozen retained source")
        return matches[0]

    scope, windows = candidate_scope(work, MEASUREMENT_BASELINE)
    excluded = scope["item_id"]
    corpora = {"measurement": {
        "binding": {"source_sha256": binding(scope, windows),
                    "cues": sum(len(w.cues) for w in windows), "windows": len(windows)},
        "rows": rows(windows, {w.start_ms for w in windows})}}
    for name, filename in LABEL_FILES.items():
        pack = load_pack(directory / filename)
        scope, windows = locate(pack)
        frozen = sample(scope, windows, genre=pack["genre"], count=pack["count"], seed=pack["seed"],
                        development_item=excluded)
        if name.startswith("confirmation-"):
            require((digest(frozen), digest(pack)) == APPROVED[pack["genre"]][:2],
                    "Confirmation labels changed")
        result = score(pack, scope, windows, development_item=excluded)
        selected = {c["window"]["coverage"]["start_ms"] for c in pack["cases"]}
        recognized = rows(windows, selected)
        require(len(recognized) == result["metrics"]["true_positive"] + result["metrics"]["false_positive"],
                "Recognition and score disagree")
        corpora[name] = {"binding": {"sample_sha256": result["sample_sha256"],
                                     "labels_sha256": result["labels_sha256"],
                                     "source_sha256": pack["source_sha256"]},
                         "metrics": result["metrics"], "rows": recognized,
                         "differences": result["differences"]}
    with output.open("x", encoding="utf-8") as stream:
        json.dump({"revision": revision, "corpora": corpora}, stream, ensure_ascii=True, sort_keys=True)


def main():
    parser = argparse.ArgumentParser(description="Compare frozen v27 and v28 on retained development material")
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--worker", choices=list(VERSIONS))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    require(not args.work_dir.is_symlink(), "Unsafe work directory")
    work = args.work_dir.resolve(strict=True)
    if args.worker:
        require(args.output is not None, "Worker requires output")
        collect(work, args.worker, args.output)
        return
    require(args.output is None, "Output is selected automatically")
    require(sys.version_info[:2] == (3, 12), "Expected Python 3.12")
    repo = Path(__file__).resolve().parents[2]
    git(repo, "fetch", "origin", "main")
    directory = work / "stem-qualification"
    require(not any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
                    for p in (directory, *directory.parents)), "Unsafe review directory")
    run_id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    output = directory / ("v27-v28-" + run_id)
    output.mkdir(exist_ok=False)
    results = []
    with tempfile.TemporaryDirectory(prefix="fitbaus-v28-") as temp:
        for version, revision in (("v27", BASELINE), ("v28", CANDIDATE)):
            checkout = Path(temp) / version
            git(repo, "worktree", "add", "--detach", str(checkout), revision)
            try:
                env = os.environ.copy()
                env.pop("PYTHONPATH", None)
                target = output / (version + ".json")
                subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--work-dir", str(work), "--worker", revision,
                                "--output", str(target)], cwd=checkout, env=env, check=True)
                results.append(json.loads(target.read_text(encoding="utf-8")))
            finally:
                git(repo, "worktree", "remove", str(checkout))
    report = compare(*results)
    with (output / "delta.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=True, indent=2, sort_keys=True)
    print(json.dumps(report, ensure_ascii=True, indent=2))
    print("Private reports:", output)
    print("RESULT: REVIEW_REQUIRED")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
        print("RESULT: FAIL (" + type(error).__name__ + ": " + str(error) + ")", file=sys.stderr)
        raise SystemExit(1)
