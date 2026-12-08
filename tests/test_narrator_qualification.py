import copy
import io
import itertools
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from transcriber.narrator_source import manifest, section
from transcriber.narrator_qualification import (
    REFERENCE_SCHEMA, QualificationError, canonical, compare, edit_distance, main, read_json, sha,
)


RAW = b"%PDF-1.4\nqualification fixture"


def candidate(texts):
    return manifest(RAW, "pdf", None, None,
                    [section(i, {"page": i + 1}, text, {"reading_order_review": 1})
                     for i, text in enumerate(texts)],
                    extraction={"engine": "test", "reading_order": "page"})


def reference(texts):
    return {"schema": REFERENCE_SCHEMA, "source_sha256": sha(RAW), "source_format": "pdf",
            "sections": [{"index": i, "locator": {"page": i + 1},
                          "category": "prose" if text.strip() else "blank", "text": text}
                         for i, text in enumerate(texts)]}


def reseal(value):
    value["manifest_sha256"] = sha(canonical({k: v for k, v in value.items() if k != "manifest_sha256"}))
    return value


def scalar_distance(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        following = [i]
        for j, y in enumerate(b, 1):
            following.append(min(row[j] + 1, following[-1] + 1, row[j - 1] + (x != y)))
        row = following
    return row[-1]


class NarratorQualificationTests(unittest.TestCase):
    def test_edit_distance_matches_independent_dynamic_program(self):
        strings = ["".join(x) for n in range(5) for x in itertools.product("ab", repeat=n)]
        for a in strings:
            for b in strings:
                self.assertEqual(edit_distance(a, b), scalar_distance(a, b), (a, b))
        self.assertEqual(edit_distance("αβγ", "αγδ"), 2)
        self.assertEqual(edit_distance(["one", "two"], ["two", "one"]), 2)
        a = "abc" * 3000
        self.assertEqual(edit_distance(a, a[:-1]), 1)

    def test_exact_whitespace_and_case_sensitive_scoring(self):
        labels = reference(["One, two.", ""])
        good = candidate(["One,\n two.", ""])
        bad = candidate(["one, two", "Invented."])
        report = compare(labels, [good, bad])
        self.assertEqual(report["status"], "REVIEW_REQUIRED")
        self.assertFalse(report["synthesis_qualified"])
        a, b = report["candidates"]
        self.assertEqual(a["aggregate"]["character_error_rate"], 0)
        self.assertEqual(a["aggregate"]["exact_after_whitespace"], 2)
        self.assertTrue(a["all_sections_labeled"])
        self.assertEqual(b["sections"][0]["character_edits"], 2)
        self.assertEqual(b["aggregate"]["unexpected_text_on_blank"], 1)
        self.assertIsNone(b["categories"]["blank"]["word_error_rate"])
        self.assertNotIn("Invented.", json.dumps(report))
        self.assertNotIn("One, two.", json.dumps(report))

    def test_word_order_and_missing_text(self):
        result = compare(reference(["one two three", "Important text", ""]),
                         [candidate(["three two one", "", ""])])["candidates"][0]
        self.assertTrue(result["sections"][0]["word_order_mismatch_same_bag"])
        self.assertEqual(result["sections"][0]["missing_word_occurrences"], 0)
        self.assertEqual(result["sections"][0]["extra_word_occurrences"], 0)
        self.assertEqual(result["sections"][1]["missing_word_occurrences"], 2)
        self.assertEqual(result["aggregate"]["empty_expected_text_missing"], 1)

    def test_partial_reference_is_never_full_coverage(self):
        labels = reference(["first", "second"])
        labels["sections"] = labels["sections"][1:]
        result = compare(labels, [candidate(["first", "second", "third"])])["candidates"][0]
        self.assertFalse(result["all_sections_labeled"])
        self.assertEqual(result["source_section_count"], 3)
        self.assertEqual(result["aggregate"]["section_count"], 1)

    def test_tampering_wrong_source_wrong_locator_and_bad_counts_rejected(self):
        labels = reference(["first"])
        original = candidate(["first"])
        for mutate in (
            lambda v: v.update(source_sha256="a" * 64),
            lambda v: v["sections"][0].update(text="changed"),
            lambda v: v["sections"][0].update(locator={"page": 2}),
            lambda v: v.update(word_count=999),
            lambda v: v.update(synthesis_qualified=True),
        ):
            value = copy.deepcopy(original)
            mutate(value)
            with self.assertRaises(QualificationError):
                compare(labels, [reseal(value)])
        value = copy.deepcopy(original)
        value["title"] = "changed without resealing"
        with self.assertRaises(QualificationError):
            compare(labels, [value])
        with self.assertRaises(QualificationError):
            compare(labels, [original, original])

    def test_invalid_reference_labels_and_scoring_bounds_rejected(self):
        original = reference(["first", ""])
        for mutate in (
            lambda v: v["sections"].reverse(),
            lambda v: v["sections"][1].update(category="prose"),
            lambda v: v["sections"][0].update(text="x" * 16001),
            lambda v: v["sections"][0].update(locator={"page": 2}),
            lambda v: v["sections"].append(v["sections"][0]),
        ):
            labels = copy.deepcopy(original)
            mutate(labels)
            with self.assertRaises(QualificationError):
                compare(labels, [candidate(["first", ""])])
        with self.assertRaises(QualificationError):
            compare(reference(["first"]), [candidate(["x" * 16001])])

    def test_cli_is_read_only_and_duplicate_json_keys_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            label_path, candidate_path = root / "reference.json", root / "candidate.json"
            label_path.write_bytes(canonical(reference(["first"])))
            candidate_path.write_bytes(canonical(candidate(["first"])))
            before = candidate_path.read_bytes()
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main([str(label_path), str(candidate_path)]), 0)
            self.assertFalse(json.loads(output.getvalue())["synthesis_qualified"])
            self.assertEqual(candidate_path.read_bytes(), before)
            self.assertEqual(len(list(root.iterdir())), 2)
            label_path.write_text('{"schema": 1, "schema": 2}', encoding="utf-8")
            with self.assertRaises(QualificationError):
                read_json(label_path, 1024)
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                self.assertEqual(main([str(label_path), str(candidate_path)]), 1)
            self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
