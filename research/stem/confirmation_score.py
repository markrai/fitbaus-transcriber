import argparse
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

REVISION = "ba0ce5010948aea5147f7ecac2b871467b7dfb9a"
POLICY = {"recognition": "explicit-notation-v24", "latex": "explicit-ast-latex-v13",
          "narration": "explicit-narration-v27"}
PREFIX = "v27-confirm-20261206-092917-5809bd82"
APPROVED = {
    "stem": ("cf1a3acd7fb137420de77663e4a8aa3f905622f5e2e5de3bac503d9ca900b798",
             "53c3256a8c1c8aff065e60a5678e3977a2f27a35050372a6c4d8cb9afd57adb3", 24, 276),
    "non-stem": ("b483625ba26da1c3bee8827026b80a31c8151fa174286bd6a77f0760f373544d",
                 "3da56f600fd7d06dc24443018cc1117aa9fccfea6f200b69ae54aab2738a0abf", 0, 468),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args],
                                   text=True).strip()


def combine(scores):
    metrics = [row["metrics"] for row in scores]
    totals = {key: sum(row[key] for row in metrics) for key in (
        "true_positive", "false_positive", "false_negative", "cues", "windows",
        "duration_ms", "negative_windows", "negative_windows_with_fp")}
    tp, fp, fn = (totals[k] for k in ("true_positive", "false_positive", "false_negative"))
    totals["precision"] = tp / (tp + fp) if tp + fp else None
    totals["recall"] = tp / (tp + fn) if tp + fn else None
    totals["false_positives_per_hour"] = fp * 3600000 / totals["duration_ms"]
    return totals


def numeric_gate(scores):
    combined = combine(scores)
    stem, prose = (row["metrics"] for row in scores)
    return (combined["precision"] is not None and combined["precision"] >= 0.98
            and combined["recall"] is not None and combined["recall"] >= 0.90
            and stem["precision"] is not None and stem["precision"] >= 0.98
            and stem["recall"] is not None and stem["recall"] >= 0.90
            and prose["false_positive"] == 0)


def worker(work, run_id):
    repo = Path.cwd()
    require(git(repo, "rev-parse", "HEAD") == REVISION, "Frozen engine revision mismatch")
    require(not git(repo, "status", "--porcelain", "--untracked-files=all"),
            "Frozen engine worktree is not clean")
    sys.path.insert(0, str(repo))
    from research.stem.failure_inventory import checkpoint_scope, digest
    from research.stem.independent_review import expected_keys, load_pack, sample, score
    from research.stem.notation_compare import MEASUREMENT_BASELINE, save_review
    from research.stem.notation_publish import read_candidate
    from research.stem.sample_checkpoints import link_like
    from transcriber.stem.explicit_notation import NOTATION_VERSION
    from transcriber.stem.notation_latex import LATEX_VERSION
    from transcriber.stem.notation_narration import NARRATION_NOTATION_VERSION

    require(POLICY == {"recognition": NOTATION_VERSION, "latex": LATEX_VERSION,
                       "narration": NARRATION_NOTATION_VERSION}, "Policy mismatch")
    directory = work / "stem-qualification"
    require(not any(link_like(p) for p in (directory, *directory.parents)),
            "Unsafe review directory")
    manifest = load_pack(directory / (PREFIX + "-manifest.json"))
    require(manifest["schema"] == "fitbaus.stem.confirmation-manifest/v1"
            and manifest["engine_revision"] == REVISION and manifest["policy"] == POLICY
            and manifest["predictions_generated"] is False
            and manifest["operator_unseen_attestation"] is True
            and manifest["seed"] == 42 and manifest["windows_per_title"] == 6,
            "Manifest mismatch")
    require([s["genre"] for s in manifest["sources"]] == list(APPROVED),
            "Unexpected source genres")
    _, measurement = read_candidate(work, MEASUREMENT_BASELINE)
    excluded = measurement["identity"]["item_id"]
    prepared = []
    items = set()
    for entry in manifest["sources"]:
        genre = entry["genre"]
        sample_hash, label_hash, count, cues = APPROVED[genre]
        source = entry["source"]
        require(source["kind"] == "checkpoint" and entry["sample_sha256"] == sample_hash
                and entry["sample_file"] == PREFIX + "-" + genre + ".json",
                "Unexpected source")
        scope, windows = checkpoint_scope(work, *source["locator"])
        item = scope["item_id"]
        require(item == source["item_id"] and item != excluded and item not in items
                and item not in manifest["excluded_item_ids"] and scope["profile"] == source["profile"],
                "Source identity or exclusion mismatch")
        items.add(item)
        frozen = load_pack(directory / entry["sample_file"])
        pack = load_pack(directory / (PREFIX + "-" + genre + "-labeled.json"))
        require(digest(frozen) == sample_hash and digest(pack) == label_hash
                and pack["labeling_attestation"] == "complete_unseen_predictions",
                "Approved label or sample hash mismatch")
        stripped = {**pack, "labeling_attestation": None,
                    "cases": [{**c, "expected": None} for c in pack["cases"]]}
        require(stripped == frozen == sample(scope, windows, genre=genre, count=6,
                                             seed=42, development_item=excluded),
                "Frozen selection changed")
        require(frozen["source_sha256"] == source["source_sha256"]
                and entry["selected_windows"] == [c["window"]["coverage"]["start_ms"]
                                                 for c in pack["cases"]],
                "Source or window selection mismatch")
        by_start = {w.start_ms: w for w in windows}
        require(sum(len(c["expected"]) for c in pack["cases"]) == count
                and sum(len(c["window"]["cues"]) for c in pack["cases"]) == cues,
                "Approved label or cue count changed")
        for case in pack["cases"]:
            expected_keys(case["expected"], by_start[case["window"]["coverage"]["start_ms"]])
        prepared.append((genre, pack, scope, windows))

    names = ["v27-confirm-score-" + run_id + "-" + genre for genre in APPROVED]
    combined_name = "v27-confirm-score-" + run_id + "-combined"
    require(not any((directory / (name + ".json")).exists()
                    for name in [*names, combined_name]), "Output already exists")
    scores = []
    for genre, pack, scope, windows in prepared:
        result = score(pack, scope, windows, development_item=excluded)
        require(result["policy"] == POLICY
                and (result["sample_sha256"], result["labels_sha256"]) == APPROVED[genre][:2],
                "Score identity mismatch")
        require(result["metrics"]["true_positive"] + result["metrics"]["false_negative"]
                == APPROVED[genre][2], "Score label count mismatch")
        scores.append(result)

    report = {"schema": "fitbaus.stem.confirmation-score/v1",
              "engine_revision": REVISION, "policy": POLICY,
              "qualification": "REVIEW_REQUIRED",
              "numeric_targets_met": numeric_gate(scores),
              "semantic_accuracy_qualified": False,
              "label_provenance_verified": False,
              "render_qualified": False, "playback_qualified": False,
              "published": False, "combined": combine(scores),
              "sources": [{**{k: v for k, v in result.items() if k != "differences"},
                           "report_file": name + ".json"}
                          for result, name in zip(scores, names)]}
    for result, name in zip(scores, names):
        save_review(work, name, result)
    save_review(work, combined_name, report)
    print(json.dumps({**report, "report_file": combined_name + ".json"}, indent=2))
    print("RESULT: REVIEW_REQUIRED")


def main():
    parser = argparse.ArgumentParser(description="Score the approved v27 confirmation on the frozen engine")
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--worker", metavar="RUN_ID")
    args = parser.parse_args()
    work = args.work_dir.resolve(strict=True)
    if args.worker:
        require(len(args.worker) == 23 and all(c in "0123456789abcdef-" for c in args.worker),
                "Invalid run identifier")
        worker(work, args.worker)
        return
    require(sys.version_info[:2] == (3, 12), "Expected Python 3.12")
    repo = Path(__file__).resolve().parents[2]
    run_id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:7]
    git(repo, "fetch", "origin", "main")
    with tempfile.TemporaryDirectory(prefix="fitbaus-v27-score-") as temp:
        checkout = Path(temp) / "engine"
        git(repo, "worktree", "add", "--detach", str(checkout), REVISION)
        try:
            env = os.environ.copy()
            env.pop("PYTHONPATH", None)
            subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()),
                            "--work-dir", str(work), "--worker", run_id],
                           cwd=checkout, env=env, check=True)
        finally:
            git(repo, "worktree", "remove", str(checkout))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
        print("RESULT: FAIL (" + type(error).__name__ + ": " + str(error) + ")", file=sys.stderr)
        raise SystemExit(1)
