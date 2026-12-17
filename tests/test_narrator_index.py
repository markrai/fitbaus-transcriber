import unittest
import hashlib
import io
from pathlib import PurePosixPath
from types import SimpleNamespace
from unittest.mock import Mock, patch

from transcriber.workbench.audiobook_index import confirm_index, index_configuration, LIBRARY_ENV, PATH_ENV
from transcriber.workbench.audiobook_delivery import delivery_name
from transcriber.narrator_synthesis import SynthesisError


class AudiobookIndexTests(unittest.TestCase):
    def setUp(self):
        self.audio = b"a" * 1234
        self.epub = b"e" * 456
        self.record = {"title": "Fixture", "job_id": "a" * 64, "m4b_bytes": 1234,
                       "m4b_sha256": hashlib.sha256(self.audio).hexdigest()}
        self.project = {"source_bytes": 456, "source_sha256": hashlib.sha256(self.epub).hexdigest()}
        self.receipt = {"state": "transferred"}
        self.root = PurePosixPath("/fitbaus-narrated")
        self.path = str(self.root / PurePosixPath(delivery_name(self.record)).stem)
        self.library = Mock()
        self.library.source.config.base_url = "https://example.test"
        self.library.authorized.side_effect = lambda verify: verify("fixture-token")
        self.library.source._get.side_effect = lambda path, token: io.BytesIO(
            self.audio if path.endswith("/audio") else self.epub)
        self.library.source._chunks.side_effect = lambda response, size, deadline: iter([response.read()])
        self.details = {"id": "private", "mediaType": "book", "folders": [{"fullPath": str(self.root)}]}
        self.row = {"id": "item1", "path": self.path}
        self.item = {"id": "item1", "libraryId": "private", "path": self.path,
                     "isMissing": False, "isInvalid": False, "media": {
                         "audioFiles": [{"ino": "audio", "metadata": {"path": self.path + "/book.m4b", "size": 1234}}],
                         "ebookFile": {"ino": "ebook", "metadata": {"path": self.path + "/source.epub", "size": 456}}}}

    def check(self, *responses):
        self.library.get_json.side_effect = list(responses)
        return confirm_index(self.library, "private", self.root, self.receipt, self.record, self.project)

    def test_exact_grouped_item(self):
        self.assertEqual(self.check(self.details, {"results": [self.row], "total": 1}, self.item, self.item),
                         {"state": "indexed", "item_id": "item1", "url": "https://example.test/item/item1"})

    def test_same_size_wrong_remote_epub_is_conflict(self):
        self.epub = b"x" * 456
        self.assertEqual(self.check(self.details, {"results": [self.row], "total": 1}, self.item)["state"], "conflict")

    def test_same_size_wrong_remote_audio_is_conflict(self):
        self.audio = b"x" * 1234
        self.assertEqual(self.check(self.details, {"results": [self.row], "total": 1}, self.item)["state"], "conflict")

    def test_metadata_change_after_readback_is_not_confirmation(self):
        changed = {**self.item, "media": {**self.item["media"], "ebookFile": None}}
        self.assertEqual(self.check(self.details, {"results": [self.row], "total": 1}, self.item, changed)["state"],
                         "inconclusive")

    def test_duplicate_file_identity_is_conflict(self):
        self.item["media"]["ebookFile"]["ino"] = "audio"
        self.assertEqual(self.check(self.details, {"results": [self.row], "total": 1}, self.item)["state"], "conflict")
        self.library.source._get.assert_not_called()

    def test_legacy_audio_only_does_not_claim_bundle_verification(self):
        self.receipt["state"] = "audio_only"
        self.path = str(self.root / delivery_name(self.record))
        self.row["path"] = self.path
        self.item["path"] = self.path
        self.item["media"]["audioFiles"][0]["metadata"]["path"] = self.path
        self.item["media"]["ebookFile"] = None
        self.assertEqual(self.check(self.details, {"results": [self.row], "total": 1}, self.item)["state"],
                         "indexed_audio_only")
        self.library.source._get.assert_not_called()

    def test_title_match_elsewhere_is_not_confirmation(self):
        other = {"id": "other", "path": "/other/Fixture", "media": {"metadata": {"title": "Fixture"}}}
        self.assertEqual(self.check(self.details, {"results": [other], "total": 1})["state"], "not_indexed")

    def test_wrong_size_or_missing_ebook_is_incomplete(self):
        self.item["media"]["ebookFile"]["metadata"]["size"] += 1
        self.assertEqual(self.check(self.details, {"results": [self.row], "total": 1}, self.item)["state"], "incomplete")
        self.item["media"]["ebookFile"] = None
        self.assertEqual(self.check(self.details, {"results": [self.row], "total": 1}, self.item)["state"], "incomplete")

    def test_duplicate_path_is_conflict(self):
        self.assertEqual(self.check(self.details, {"results": [self.row, {**self.row, "id": "other"}], "total": 2})["state"], "conflict")

    def test_wrong_library_folder_and_incomplete_pagination(self):
        self.assertEqual(self.check({**self.details, "folders": []})["state"], "configuration_mismatch")
        self.assertEqual(self.check(self.details, {"results": [], "total": 100})["state"], "inconclusive")

    def test_config_requires_exact_absolute_path(self):
        with patch.dict("os.environ", {LIBRARY_ENV: "private", PATH_ENV: "/fitbaus-narrated"}):
            self.assertEqual(index_configuration(), ("private", self.root))
        for path in ("/", "relative", "/a/../b", "/a/", "//a"):
            with patch.dict("os.environ", {LIBRARY_ENV: "private", PATH_ENV: path}):
                with self.assertRaises(SynthesisError):
                    index_configuration()


if __name__ == "__main__":
    unittest.main()
