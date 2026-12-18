import json
from pathlib import Path
import shutil
import tempfile
import unittest

from transcriber import narrator_contract
from transcriber import narrator_linguistic_resources as resources


class LinguisticResourcesTests(unittest.TestCase):
    def test_vendored_bytes_and_known_candidates(self):
        catalog = resources.Catalog()
        result = catalog.summary()
        self.assertEqual(result["identity"], "linguistic-resources-v1")
        self.assertEqual(result["files"], 25)
        self.assertEqual(result["bytes"], 110471)
        self.assertEqual(result["whisper_mappings"], 1739)
        self.assertEqual(result["nemo_tables"], 22)
        self.assertEqual(catalog.spelling_candidate("tranquillity"), "tranquility")
        self.assertEqual(catalog.spelling_candidate("fulfil"), "fulfill")
        self.assertEqual(catalog.spelling_candidate("mhm"), "hmm")
        self.assertIsNone(catalog.spelling_candidate("nought"))
        self.assertIsNone(catalog.spelling_candidate("residents"))

    def test_raw_tables_keep_original_structure(self):
        catalog = resources.Catalog()
        self.assertEqual(len(catalog.nemo_rows("date/day.tsv")), 31)
        self.assertIn(("Ph.D.", "PHD"), catalog.nemo_rows("whitelist/tts.tsv"))
        self.assertIn(("one",), catalog.nemo_rows("date/day.tsv"))
        with self.assertRaises(KeyError):
            catalog.nemo_rows("LICENSE")
        with self.assertRaises(ValueError):
            catalog.nemo_rows("../whisper/english.json")

    def test_corrupt_and_missing_data_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "resources"
            shutil.copytree(resources.ROOT, root)
            path = root / "whisper" / "english.json"
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            with self.assertRaisesRegex(ValueError, "integrity mismatch"):
                resources.Catalog(root)
            path.unlink()
            with self.assertRaises(FileNotFoundError):
                resources.Catalog(root)

    def test_manifest_duplicate_and_traversal_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "resources"
            shutil.copytree(resources.ROOT, root)
            path = root / "manifest.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["files"].append(manifest["files"][0])
            path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                resources.Catalog(root)
            manifest["files"].pop()
            manifest["files"][0]["path"] = "../outside.tsv"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid resource path"):
                resources.Catalog(root)

    def test_mfa_is_optional_and_only_exact_blob_is_accepted(self):
        catalog = resources.Catalog()
        external = catalog.manifest["external"]["mfa_uk"]
        self.assertEqual(external["release"], "dictionary-english_uk_mfa-v3.1.0")
        self.assertEqual(external["license"], "CC-BY-4.0")
        self.assertEqual(external["git_blob_sha1"], "6aa401dfd400ea41d838db554ff0c0947fcbe86d")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dictionary.dict"
            path.write_text("read\tr i d\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "integrity mismatch"):
                catalog.mfa_uk(path)

    def test_pronunciation_parser_preserves_multiple_readings(self):
        data = resources.parse_pronunciations("read\tɹ iː d\nread\tɹ ɛ d\nred\tɹ ɛ d\n")
        self.assertEqual(data["read"], (("ɹ", "iː", "d"), ("ɹ", "ɛ", "d")))
        self.assertEqual(data["red"], (("ɹ", "ɛ", "d"),))
        with self.assertRaises(ValueError):
            resources.parse_pronunciations("read\t0.9\tɹ iː d")

    def test_no_existing_contract_binds_or_imports_catalog(self):
        directory = Path(narrator_contract.__file__).resolve().parent
        for schema in narrator_contract.SCHEMAS:
            for table in narrator_contract.tables(schema):
                for name in table:
                    self.assertNotEqual(name, "narrator_linguistic_resources.py")
                    source = (directory / name).read_text(encoding="utf-8")
                    self.assertNotIn("narrator_linguistic_resources", source, name)


if __name__ == "__main__":
    unittest.main()
