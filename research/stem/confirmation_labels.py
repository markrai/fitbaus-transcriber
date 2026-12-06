import argparse
import json
from pathlib import Path

from .failure_inventory import checkpoint_scope, digest
from .independent_review import expected_keys, load_pack, sample
from .notation_compare import MEASUREMENT_BASELINE, save_review
from .notation_publish import read_candidate
from .sample_checkpoints import link_like
from transcriber.stem.explicit_notation import NOTATION_VERSION
from transcriber.stem.notation_latex import LATEX_VERSION
from transcriber.stem.notation_narration import NARRATION_NOTATION_VERSION

PLAN = Path(__file__).resolve().parent / "confirmation" / "v27-label-plan.json"
POLICY = {"recognition": NOTATION_VERSION, "latex": LATEX_VERSION,
          "narration": NARRATION_NOTATION_VERSION}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def local_file(directory, name):
    require(isinstance(name, str) and Path(name).name == name
            and name.endswith(".json"), "Invalid local report name")
    return directory / name


def materialize(frozen, specification, scope, windows, excluded):
    require(digest(frozen) == specification["sample_sha256"], "Frozen sample hash mismatch")
    require(frozen["genre"] == specification["genre"], "Genre mismatch")
    require(frozen["count"] == 6 and frozen["seed"] == 42, "Sample configuration changed")
    require(frozen == sample(scope, windows, genre=frozen["genre"], count=6,
                             seed=42, development_item=excluded),
            "Frozen sample differs from retained source")
    rows = specification["windows"]
    require(len(rows) == len(frozen["cases"]), "Label plan does not cover all cases")
    by_start = {w.start_ms: w for w in windows}
    labeled = []
    preview = []
    for case, row in zip(frozen["cases"], rows):
        start = case["window"]["coverage"]["start_ms"]
        require(row["start_ms"] == start, "Label window order mismatch")
        window = by_start[start]
        keys = expected_keys(row["expected"], window)
        labeled.append({**case, "expected": row["expected"]})
        preview.append({"window_start_ms": start, "labels": [
            {"latex": latex, "source_spans": parts}
            for latex, parts in keys.elements()]})
    draft = {**frozen, "cases": labeled}
    require(digest(draft) == specification["draft_sha256"], "Draft label hash mismatch")
    return draft, preview


def prepare(work, plan, approve=False):
    directory = work / "stem-qualification"
    require(not any(link_like(p) for p in (directory, *directory.parents)),
            "Unsafe review directory")
    require(plan["schema"] == "fitbaus.stem.confirmation-label-plan/v1"
            and plan["policy"] == POLICY, "Incorrect confirmation policy")
    manifest = load_pack(local_file(directory, plan["manifest"]))
    require(manifest["schema"] == "fitbaus.stem.confirmation-manifest/v1"
            and manifest["engine_revision"] == plan["engine_revision"]
            and manifest["policy"] == plan["policy"]
            and manifest["operator_unseen_attestation"] is True
            and manifest["predictions_generated"] is False
            and manifest["seed"] == 42 and manifest["windows_per_title"] == 6,
            "Confirmation manifest mismatch")
    _, measurement = read_candidate(work, MEASUREMENT_BASELINE)
    excluded = measurement["identity"]["item_id"]
    sources = manifest["sources"]
    require([r["genre"] for r in sources] == ["stem", "non-stem"]
            and [r["genre"] for r in plan["sources"]] == ["stem", "non-stem"],
            "Expected exactly two confirmation genres")
    prepared = []
    items = set()
    for entry, spec in zip(sources, plan["sources"]):
        source = entry["source"]
        require(source["kind"] == "checkpoint"
                and entry["sample_sha256"] == spec["sample_sha256"],
                "Unexpected confirmation source")
        book, profile = source["locator"]
        scope, windows = checkpoint_scope(work, book, profile)
        item = scope["item_id"]
        require(item == source["item_id"] and item not in items
                and item not in manifest["excluded_item_ids"] and item != excluded
                and scope["profile"] == source["profile"],
                "Invalid or previously excluded confirmation item")
        items.add(item)
        path = local_file(directory, entry["sample_file"])
        frozen = load_pack(path)
        require(frozen["source_sha256"] == source["source_sha256"]
                and entry["selected_windows"] == [r["start_ms"] for r in spec["windows"]],
                "Frozen source or window selection mismatch")
        draft, preview = materialize(frozen, spec, scope, windows, excluded)
        name = path.stem + "-labeled"
        pack = {**draft, "labeling_attestation": "complete_unseen_predictions"}
        prepared.append((name, pack, preview))
    if approve:
        require(not any((directory / (name + ".json")).exists()
                        for name, _, _ in prepared), "Approved labels already exist")
        for name, pack, _ in prepared:
            save_review(work, name, pack)
    return {"engine_revision": plan["engine_revision"],
            "status": "LABELS_FROZEN" if approve else "REVIEW_REQUIRED",
            "predictions_generated": False,
            "sources": [{"genre": pack["genre"],
                         "expected_count": sum(len(c["expected"]) for c in pack["cases"]),
                         "cues": sum(len(c["window"]["cues"]) for c in pack["cases"]),
                         "labels_sha256": digest(pack) if approve else None,
                         "labels_file": name + ".json" if approve else None,
                         "review": preview if not approve else None}
                        for name, pack, preview in prepared]}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Review and freeze local confirmation labels; never score")
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--approve", action="store_true",
                        help="Attest complete blind labels after maintainer review")
    args = parser.parse_args(argv)
    try:
        result = prepare(args.work_dir, load_pack(PLAN), args.approve)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
        parser.exit(1, "Confirmation label preparation failed: " + type(error).__name__
                    + "; check local frozen source and label plan.\n")
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
