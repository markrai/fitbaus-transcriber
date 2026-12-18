import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest

from transcriber import narrator_linguistic_qualification as qualification
from transcriber import narrator_linguistic_resources as resources


class LinguisticQualificationTests(unittest.TestCase):
    def test_pinned_fixtures_and_candidates(self):
        rows = qualification.load_fixtures()
        self.assertEqual(len(rows), 509)
        self.assertEqual(len({r["category"] for r in rows}), 20)
        self.assertEqual(len({r["id"] for r in rows}), len(rows))
        self.assertEqual(len(resources.Catalog().spelling_pairs()), 1739)

    def test_parse_alternatives_and_preserve_empty_reference(self):
        rows = qualification.parse_fixture("1~one~a single\n\n~\n", "example")
        self.assertEqual(rows[0]["references"], ["one", "a single"])
        self.assertEqual(rows[1]["id"], "nemo:example:3")
        self.assertEqual(rows[1]["references"], [""])
        with self.assertRaises(ValueError):
            qualification.parse_fixture("invalid", "example")

    def test_corrupt_fixture_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "fixtures"
            shutil.copytree(qualification.FIXTURES, root)
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
            path = root / manifest["files"][0]["path"]
            path.write_bytes(path.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "integrity mismatch"):
                qualification.load_fixtures(root)

    def test_variant_is_not_an_exact_match(self):
        module = SimpleNamespace(compare=lambda source, reference: {"edits": [{"kind": "variant"}]})
        self.assertEqual(qualification.compare(module, "a", "b")["status"], "variant-only")

    def test_wrong_number_is_detected(self):
        row = next(r for r in qualification.negative_controls() if r["category"] == "wrong-number")
        result = qualification.score(row)["equivalence"]
        self.assertTrue(all(r["status"] == "differences" for r in result.values()))

    def test_negative_suite_and_summary_preserve_unsafe_matches(self):
        rows = qualification.negative_controls()
        self.assertEqual(len(rows), 116)
        self.assertEqual(len({r["id"] for r in rows}), 116)
        summary = qualification.summarize([{"suite": "negative", "category": "test",
            "equivalence": {"v": {"status": "no-edits"}}}])
        self.assertEqual(summary[0]["counts"]["no-edits"], 1)
        self.assertEqual(summary[0]["counts"]["differences"], 0)


if __name__ == "__main__":
    unittest.main()
