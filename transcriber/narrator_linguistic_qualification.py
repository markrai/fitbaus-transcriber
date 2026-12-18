"""Offline diagnostic comparison; no production verdicts or inference."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from . import narrator_equivalence as v2, narrator_equivalence_v3 as v3
from . import narrator_presentation as presentation
from . import narrator_presentation_v5_candidate as candidate
from .narrator_linguistic_resources import Catalog, relative_path, verify_bytes
from .narrator_synthesis import SynthesisError

NAME = "linguistic-qualification-v1"
FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "narrator_linguistic"
VERIFIERS = {v2.NAME: v2, v3.NAME: v3}
STATUSES = ("no-edits", "variant-only", "differences", "unscorable")


def parse_fixture(text, category):
    rows = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split("~")
        if len(parts) < 2:
            raise ValueError(f"Malformed fixture {category}:{number}")
        rows.append({"id": f"nemo:{category}:{number}", "category": category,
                     "source": parts[0], "references": parts[1:], "suite": "nemo"})
    return rows


def load_fixtures(root=FIXTURES):
    root = Path(root).resolve()
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if (manifest.get("schema") != "fitbaus.narrator-linguistic-fixtures/v1"
            or manifest.get("identity") != "linguistic-fixtures-v1"):
        raise ValueError("Unsupported fixture identity")
    rows, paths = [], set()
    for entry in manifest["files"]:
        name = entry["path"]
        path = root.joinpath(*relative_path(name).parts)
        if name in paths or not path.resolve().is_relative_to(root):
            raise ValueError("Duplicate or escaped fixture path: " + name)
        paths.add(name)
        raw = verify_bytes(path.read_bytes(), entry)
        rows.extend(parse_fixture(raw.decode("utf-8"), path.stem.removeprefix("test_cases_")))
    return rows


def negative_controls():
    examples = (
        ("The keeper climbed the old stair.", "The keeper climbed the stair.", "omission"),
        ("The keeper climbed the old stair.", "The keeper climbed the old old stair.", "repetition"),
        ("The keeper climbed the old stair.", "The keeper climbed the cold stair.", "substitution"),
        ("The keeper climbed the old stair.", "The keeper climbed the old stair thank you.", "extra-phrase"),
        ("The fisherman returned.", "The fishermen returned.", "inflection"),
        ("Her allusion was clear.", "Her illusion was clear.", "substitution"),
        ("He saw the residence.", "He saw the residents.", "substitution"),
        ("They arrived too late.", "They arrived two late.", "numeric-word"),
        ("The 2d stamp arrived.", "The second stamp arrived.", "ambiguous-currency"),
        ("September 2d.", "September two.", "ordinal-cardinal"),
        ("September 2d.", "September third.", "wrong-ordinal"),
        ("She owes two pounds.", "She owes two dollars.", "wrong-currency"),
        ("He walked five miles.", "He walked five meters.", "wrong-unit"),
        ("The doctor left.", "The doctor arrived.", "substitution"),
        ("He did not go.", "He did go.", "negation"),
        ("She whispered softly.", "She whispered loudly.", "substitution"),
    )
    rows = [{"id": f"negative:contrast:{i}", "category": category, "source": source,
             "references": [wrong], "suite": "negative"} for i, (source, wrong, category) in enumerate(examples, 1)]
    rows.extend({"id": f"negative:integer:{value}", "category": "wrong-number",
                 "source": f"There were {value} books.", "references": [f"There were {value + 1} books."],
                 "suite": "negative"} for value in range(1, 101))
    return rows


def compare(module, source, reference):
    try:
        result = module.compare(source, reference)
    except (ValueError, OverflowError) as exc:
        return {"status": "unscorable", "error": str(exc)}
    edits = result["edits"]
    status = "no-edits" if not edits else (
        "variant-only" if all(row["kind"] == "variant" for row in edits) else "differences")
    return {"status": status, "edits": edits}


def presentation_result(source, references):
    try:
        spoken, _ = presentation.present(source, presentation.SPOKEN_PRESENTATION_V4)
    except SynthesisError as exc:
        return {"status": "unscorable", "error": str(exc)}
    def compact(value):
        return re.sub(r"\s+", " ", value.strip())
    return {"status": "reference-text-match" if any(compact(spoken) == compact(r) for r in references)
            else "different-text", "spoken": spoken}


def score(row):
    result = dict(row)
    result["equivalence"] = {}
    for name, module in VERIFIERS.items():
        findings = [compare(module, row["source"], ref) for ref in row["references"]]
        aggregate = next(s for s in STATUSES if any(f["status"] == s for f in findings))
        result["equivalence"][name] = {"status": aggregate, "alternatives": findings}
    if row["suite"] == "nemo":
        result["presentation"] = presentation_result(row["source"], row["references"])
        try:
            proposed = candidate.propose(row["source"])
            compact = lambda value: re.sub(r"\s+", " ", value.strip())
            proposed["status"] = ("reference-text-match" if any(compact(proposed["spoken"]) == compact(r)
                                  for r in row["references"]) else "different-text")
        except SynthesisError as exc:
            proposed = {"status": "unscorable", "error": str(exc)}
        result["presentation_candidate"] = proposed
    return result


def summarize(rows):
    counts = defaultdict(Counter)
    for row in rows:
        for name, finding in row["equivalence"].items():
            counts[(row["suite"], row["category"], name)][finding["status"]] += 1
    return [{"suite": suite, "category": category, "verifier": name,
             "counts": {s: counter[s] for s in STATUSES}}
            for (suite, category, name), counter in sorted(counts.items())]


def run(root=FIXTURES):
    catalog = Catalog()
    cases = load_fixtures(root)
    cases.extend({"id": f"whisper:{i}", "category": "spelling-candidate", "source": source,
                  "references": [target], "suite": "whisper"}
                 for i, (source, target) in enumerate(catalog.spelling_pairs(), 1))
    cases.extend(negative_controls())
    rows = [score(row) for row in cases]
    return {"identity": NAME, "resources": catalog.summary()["identity"],
            "fixtures": "linguistic-fixtures-v1",
            "disclaimer": "Text diagnostics only; references are not audio labels or acceptance authority.",
            "suite_sizes": dict(sorted(Counter(row["suite"] for row in rows).items())),
            "summary": summarize(rows), "rows": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=FIXTURES)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = run(args.fixtures)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"identity": NAME, "suite_sizes": report["suite_sizes"], "summary": report["summary"],
                      "presentation": {field: dict(Counter(row[field]["status"] for row in report["rows"] if field in row))
                                       for field in ("presentation", "presentation_candidate")}, "out": str(args.out)},
                     ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
