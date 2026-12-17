import copy
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
from pathlib import PurePosixPath
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from transcriber.audiobookshelf import SourceError
from transcriber.narrator_synthesis import SynthesisError
from transcriber.workbench import audiobook_epub_audit as audit


JOB = "1" * 64
BOOK = "2" * 64
PLAN = "3" * 64
PROJECT = "4" * 64
ROOT = PurePosixPath("/library/book")
AUDIO = b"mastered audio"
EPUB = b"original epub"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_row(name, ident, data, kind):
    return {"ino": ident, "fileType": kind, "metadata": {
        "filename": name, "ext": "." + name.rsplit(".", 1)[1],
        "size": len(data), "mtimeMs": 1, "path": str(ROOT / name)}}


class Library:
    def __init__(self):
        self.source = SimpleNamespace(_get=self.get_file, _chunks=self.chunks)
        self.files = {"audio": AUDIO, "ebook": EPUB}
        self.reads = []
        self.item = {"id": "item", "libraryId": "library", "path": str(ROOT),
                     "mediaType": "book", "isMissing": False, "isInvalid": False,
                     "media": {"audioFiles": [file_row("book.m4b", "audio", AUDIO, "audio")],
                               "ebookFile": None}, "libraryFiles": []}

    def authorized(self, action):
        return action("token")

    def get_json(self, path):
        if path != "/api/items/item?expanded=1":
            raise AssertionError(path)
        return copy.deepcopy(self.item)

    def get_file(self, path, token):
        self.reads.append(path)
        return io.BytesIO(self.files[path.rsplit("/", 1)[1]])

    def chunks(self, response, limit, deadline):
        yield response.read(limit + 1)


class EpubAuditTests(unittest.TestCase):
    def setUp(self):
        self.library = Library()
        self.config = {}
        self.record = {"job_id": JOB, "book_id": BOOK, "plan_sha256": PLAN,
                       "m4b_bytes": len(AUDIO), "m4b_sha256": digest(AUDIO)}
        self.project = {"plan_sha256": PLAN, "source_sha256": digest(EPUB),
                        "source_bytes": len(EPUB)}
        self.binding = ("library", ROOT, ROOT / "book.m4b", PROJECT, "api_transferred")
        self.stack = [
            patch.object(audit, "retained_record", return_value=(self.record, True)),
            patch.object(audit, "read_project", return_value=(self.project, EPUB)),
            patch.object(audit, "delivery_binding", return_value=self.binding),
        ]
        for patcher in self.stack:
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_audit(self):
        return audit.audit(self.config, self.library, JOB, "item")

    def attach(self, primary=False, data=EPUB, ident="ebook"):
        row = file_row("source.epub", ident, data, "ebook")
        self.library.item["libraryFiles"].append(row)
        self.library.files[ident] = data
        if primary:
            self.library.item["media"]["ebookFile"] = copy.deepcopy(row)

    def test_missing_metadata_is_not_proof_of_missing_disk_file(self):
        report = self.run_audit()
        self.assertEqual(report["state"], "epub_not_reported")
        self.assertTrue(report["audio_verified"])
        self.assertFalse(report["mutated"])
        self.assertEqual(self.library.reads, ["/api/items/item/file/audio"])

    def test_exact_primary_and_attached_are_distinct(self):
        self.attach()
        self.assertEqual(self.run_audit()["state"], "exact_attached_not_primary")
        self.library.item["media"]["ebookFile"] = self.library.item["libraryFiles"][0]
        self.assertEqual(self.run_audit()["state"], "exact_primary")

    def test_wrong_same_size_ebook_does_not_pass(self):
        self.attach(primary=True, data=b"x" * len(EPUB))
        self.assertEqual(self.run_audit()["state"], "different_ebook")

    def test_non_epub_only_primary_and_attached(self):
        row = file_row("source.pdf", "pdf", b"PDF", "ebook")
        self.library.item["libraryFiles"].append(row)
        self.assertEqual(self.run_audit()["state"], "non_epub_only")
        self.library.item["media"]["ebookFile"] = copy.deepcopy(row)
        self.assertEqual(self.run_audit()["state"], "non_epub_only")

    def test_wrong_epub_with_pdf_is_still_different_ebook(self):
        row = file_row("source.pdf", "pdf", b"PDF", "ebook")
        self.library.item["libraryFiles"].append(row)
        self.library.item["media"]["ebookFile"] = copy.deepcopy(row)
        self.attach(data=b"x" * len(EPUB))
        self.assertEqual(self.run_audit()["state"], "different_ebook")

    def test_exact_epub_with_pdf_primary_is_not_primary(self):
        row = file_row("source.pdf", "pdf", b"PDF", "ebook")
        self.library.item["libraryFiles"].append(row)
        self.library.item["media"]["ebookFile"] = copy.deepcopy(row)
        self.attach()
        self.assertEqual(self.run_audit()["state"], "exact_attached_not_primary")

    def test_item_not_found_has_specific_blocker(self):
        with patch.object(self.library, "get_json", side_effect=SourceError("not_found")):
            with self.assertRaises(audit.AuditBlocked) as caught:
                self.run_audit()
        self.assertEqual(caught.exception.code, "item_lookup_not_found")

    def test_missing_local_record_has_specific_blocker(self):
        with patch.object(audit, "retained_record", side_effect=FileNotFoundError("private path")):
            with self.assertRaises(audit.AuditBlocked) as caught:
                self.run_audit()
        self.assertEqual(caught.exception.code, "local_record")
        self.assertNotIn("private path", str(caught.exception))

    def test_duplicate_exact_ebooks_are_ambiguous(self):
        self.attach(primary=True)
        self.attach(ident="duplicate")
        self.assertEqual(self.run_audit()["state"], "multiple_exact_epubs")

    def test_wrong_audio_stops_before_ebook_download(self):
        self.attach(primary=True)
        self.library.files["audio"] = b"x" * len(AUDIO)
        with self.assertRaisesRegex(SynthesisError, "Remote audiobook bytes differ"):
            self.run_audit()
        self.assertEqual(self.library.reads, ["/api/items/item/file/audio"])

    def test_wrong_item_path_stops_before_download(self):
        self.library.item["path"] = "/library/other"
        with self.assertRaisesRegex(SynthesisError, "exact delivery"):
            self.run_audit()
        self.assertEqual(self.library.reads, [])

    def test_wrong_project_stops_before_download(self):
        self.project["plan_sha256"] = "5" * 64
        with self.assertRaisesRegex(SynthesisError, "mastered plan"):
            self.run_audit()
        self.assertEqual(self.library.reads, [])

    def test_changed_remote_metadata_blocks_report(self):
        original = copy.deepcopy(self.library.item)
        self.attach(primary=True)
        with patch.object(self.library, "get_json", side_effect=[original, self.library.item]):
            with self.assertRaisesRegex(SynthesisError, "metadata changed"):
                self.run_audit()

    def test_candidate_limit(self):
        for i in range(audit.MAX_EPUBS + 1):
            self.attach(ident="ebook" + str(i))
        with self.assertRaisesRegex(SynthesisError, "Too many EPUB"):
            self.run_audit()
        self.assertEqual(self.library.reads, [])


class DeliveryBindingTests(unittest.TestCase):
    def setUp(self):
        self.record = {"job_id": JOB, "book_id": BOOK, "title": "Book"}
        self.target = {"root": "/library", "library": "library", "account": "account",
                       "folder": "folder", "server": "https://example.test"}
        self.library = SimpleNamespace(get_json=lambda path: {
            "id": "library", "mediaType": "book", "folders": [{"fullPath": "/library"}]})

    def test_api_binding_requires_original_destination(self):
        receipt = {"target": self.target, "project_id": PROJECT, "state": "transferred"}
        with patch.object(audit.api, "api_receipt", return_value=receipt), \
                patch.object(audit, "delivery_receipt", return_value=None), \
                patch.object(audit, "resolve_api_target", return_value=self.target):
            result = audit.delivery_binding({}, self.library, self.record)
            self.assertEqual(result[1], PurePosixPath("/library") / audit.api.directory_name(self.record))
            self.assertEqual(result[2], result[1] / "book.m4b")
            self.assertEqual(result[3:], (PROJECT, "api_transferred"))
        with patch.object(audit.api, "api_receipt", return_value=receipt), \
                patch.object(audit, "delivery_receipt", return_value=None), \
                patch.object(audit, "resolve_api_target", return_value={}):
            with self.assertRaisesRegex(SynthesisError, "destination changed"):
                audit.delivery_binding({}, self.library, self.record)

    def test_legacy_without_receipt_requires_exact_project_and_flat_path(self):
        with patch.object(audit.api, "api_receipt", return_value=None), \
                patch.object(audit, "delivery_receipt", return_value=None), \
                patch.object(audit, "index_configuration", return_value=("library", PurePosixPath("/library"))), \
                patch.object(audit, "destination_identity", return_value="destination"), \
                patch.object(audit.api, "matching_project", return_value=PROJECT):
            result = audit.delivery_binding({}, self.library, self.record)
            self.assertEqual(result[1], PurePosixPath("/library") / audit.delivery_name(self.record))
            self.assertEqual(result[1], result[2])
            self.assertEqual(result[3:], (PROJECT, "legacy_without_receipt"))

    def test_conflicting_receipts_fail_closed(self):
        with patch.object(audit.api, "api_receipt", return_value={}), \
                patch.object(audit, "delivery_receipt", return_value={}):
            with self.assertRaisesRegex(SynthesisError, "Conflicting delivery receipts"):
                audit.delivery_binding({}, self.library, self.record)


class DiagnosticCLITests(unittest.TestCase):
    def run_cli(self, *, job=JOB, auth_error=None, config_error=None):
        stderr, stdout = io.StringIO(), io.StringIO()
        with patch("transcriber.workbench.narrator.read_config", side_effect=config_error, return_value={}), \
                patch("transcriber.workbench.abs_auth.authenticate", side_effect=auth_error), \
                redirect_stderr(stderr), redirect_stdout(stdout):
            status = audit.main(["--job-id", job, "--item-id", "item", "--abs-url", "https://example.test"])
        self.assertEqual(status, 2)
        self.assertEqual(stdout.getvalue(), "")
        return stderr.getvalue()

    def test_invalid_job(self):
        self.assertIn("[invalid_job_id]", self.run_cli(job="invalid"))

    def test_configuration_failure_redacts_details(self):
        result = self.run_cli(config_error=ValueError("private configuration"))
        self.assertIn("[configuration]", result)
        self.assertNotIn("private configuration", result)

    def test_server_and_login_failures_are_distinct(self):
        for reason in ("login_unavailable", "login_rejected"):
            with self.subTest(reason=reason):
                result = self.run_cli(auth_error=SourceError(reason))
                self.assertIn("[authentication_" + reason + "]", result)

    def test_unknown_source_error_is_redacted(self):
        result = self.run_cli(auth_error=SourceError("secret upstream detail"))
        self.assertIn("[authentication_source_error]", result)
        self.assertNotIn("secret upstream detail", result)


if __name__ == "__main__":
    unittest.main()
