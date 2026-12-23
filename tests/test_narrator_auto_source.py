import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from transcriber.narrator_synthesis import SynthesisError, canonical, seal, sha
from transcriber.workbench import narrator_auto_source as auto
from transcriber.workbench import narrator_source_binding as binding_module
from transcriber.workbench.narrator_screen_candidate import SCHEMA as SCREEN_SCHEMA
from transcriber.workbench.narrator_timing import PIECE_SCHEMA


class AutomaticSourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config = {"work_dir": temporary.name}
        self.job, self.book, self.project = "a"*64, "b"*64, "c"*64
        (Path(temporary.name)/"audiobooks"/self.job).mkdir(parents=True)
        self.target = {"server": "https://abs.test", "account": "account", "library": "books",
                       "folder": "folder", "root": "/books"}
        self.receipt = {"job_id": self.job, "book_id": self.book, "project_id": self.project,
                        "target": self.target, "state": "indexed"}
        self.manifest = {"item_id": "item", "source_id": "home", "audio_revision": "d"*64}
        self.candidate = {"schema": PIECE_SCHEMA, "candidate_sha256": "e"*64, "windows": [{}]}
        self.binding = seal({"job_id": self.job, "book_id": self.book, "project_id": self.project,
                             "candidate_sha256": self.candidate["candidate_sha256"],
                             "library_id": "books", "delivery_route": "api_indexed",
                             "source_address_sha256": sha(canonical(self.target["server"])),
                             "manifest": self.manifest}, "binding_sha256")
        self.bundle = {"binding": self.binding, "candidate": self.candidate}
        self.library = Mock()
        self.library.source.config = SimpleNamespace(base_url=self.target["server"], source_id="home")
        self.library.source.manifest.return_value.to_json.return_value = self.manifest
        self.library.authorized.side_effect = lambda action: action("token")
        self.destination = Mock()
        self.ack = {"state": "published", "publication_authorized": True, "playback_qualified": False,
                    "binding_sha256": self.binding["binding_sha256"], **self.manifest, "windows": 1}
        self.destination.register_narrator_source.return_value = self.ack
        patches = [
            patch.object(auto.api, "api_receipt", return_value=self.receipt),
            patch.object(auto.api, "resolve_destination", return_value=self.target),
            patch.object(auto.api, "check_api_index", return_value={"state": "indexed", "item_id": "item"}),
            patch.object(auto, "list_books", return_value={"books": [{"job_id": self.job, "book_id": self.book}],
                                                          "truncated": False, "skipped": 0}),
            patch.object(auto, "record_for", return_value=({}, None)),
            patch.object(binding_module, "validate_candidate_identity"),
            patch.object(binding_module, "bind_source", return_value=self.bundle),
            patch.object(binding_module, "publication_schema", return_value=PIECE_SCHEMA),
        ]
        self.mocks = [p.start() for p in patches]
        for p in patches:
            self.addCleanup(p.stop)

    def tick(self, now):
        return auto.tick(self.config, self.library, self.destination, now=now)

    def test_unreserved_books_are_not_published(self):
        self.assertIsNone(self.tick(100))
        self.destination.register_narrator_source.assert_not_called()
        self.assertIsNone(auto.require_release(self.config, self.receipt))

    def test_retry_uses_exact_retained_bundle_and_blocks_release_until_ack(self):
        auto.reserve(self.config, self.receipt)
        with self.assertRaises(SynthesisError):
            auto.require_release(self.config, self.receipt)
        self.destination.register_narrator_source.side_effect = [OSError("lost response"), self.ack]
        self.assertEqual(self.tick(100)["state"], "retry")
        row = auto.read(self.config, self.receipt)
        self.assertEqual(row["bundle_sha256"], sha(canonical(self.bundle)))
        self.assertIsNone(self.tick(101))
        self.assertEqual(self.tick(131)["state"], "published")
        self.assertEqual(self.destination.register_narrator_source.call_args_list[0],
                         self.destination.register_narrator_source.call_args_list[1])
        self.mocks[6].assert_called_once()
        self.assertTrue(auto.require_release(self.config, self.receipt))
        self.assertIsNone(self.tick(10000))

    def test_accepted_piece_retries_exact_bundle_without_refinement(self):
        auto.reserve(self.config, self.receipt)
        self.destination.register_narrator_source.side_effect = [OSError("lost response"), self.ack]
        self.assertEqual(self.tick(100)["state"], "retry")
        self.assertFalse(self.mocks[6].call_args.kwargs["screen_chunks"])
        self.assertEqual(self.tick(131)["state"], "published")
        self.assertEqual(self.destination.register_narrator_source.call_args_list[0],
                         self.destination.register_narrator_source.call_args_list[1])
        self.mocks[6].assert_called_once()

    def test_automatic_binding_explicitly_disables_screen_chunks(self):
        auto.reserve(self.config, self.receipt)
        self.assertEqual(self.tick(100)["state"], "published")
        self.assertFalse(self.mocks[6].call_args.kwargs["screen_chunks"])

    def test_retained_screen_bundle_is_blocked_not_rewritten(self):
        self.candidate["schema"] = SCREEN_SCHEMA
        _, path = auto.paths(self.config, self.job)
        original = canonical(self.bundle)
        path.write_bytes(original)
        auto.write(self.config, self.receipt, state="retry", attempts=1, next_at=100,
                   binding_id=self.binding["binding_sha256"], bundle_sha256=sha(original))
        self.assertEqual(self.tick(100)["state"], "retry")
        self.assertEqual(path.read_bytes(), original)
        row = auto.read(self.config, self.receipt)
        self.assertEqual(row["binding_id"], self.binding["binding_sha256"])
        self.assertEqual(row["bundle_sha256"], sha(original))
        self.destination.register_narrator_source.assert_not_called()
        self.mocks[6].assert_not_called()
        with self.assertRaises(SynthesisError):
            auto.require_release(self.config, self.receipt)

    def test_unexpected_new_screen_bundle_is_rejected(self):
        self.candidate["schema"] = SCREEN_SCHEMA
        auto.reserve(self.config, self.receipt)
        self.assertEqual(self.tick(100)["state"], "retry")
        self.assertFalse(auto.paths(self.config, self.job)[1].exists())
        self.destination.register_narrator_source.assert_not_called()

    def test_unexpected_refinement_policy_is_rejected_before_binding(self):
        self.mocks[7].return_value = SCREEN_SCHEMA
        auto.reserve(self.config, self.receipt)
        self.assertEqual(self.tick(100)["state"], "retry")
        self.mocks[6].assert_not_called()
        self.destination.register_narrator_source.assert_not_called()

    def test_unexpected_refined_binding_cannot_authorize_release(self):
        self.candidate["schema"] = binding_module.REFINED_SCHEMA
        auto.reserve(self.config, self.receipt)
        self.assertEqual(self.tick(100)["state"], "retry")
        self.assertFalse(auto.paths(self.config, self.job)[1].exists())
        self.destination.register_narrator_source.assert_not_called()
        with self.assertRaises(SynthesisError):
            auto.require_release(self.config, self.receipt)

    def test_malformed_candidate_is_retried_without_sending(self):
        self.bundle["candidate"] = []
        auto.reserve(self.config, self.receipt)
        self.assertEqual(self.tick(100)["state"], "retry")
        self.assertFalse(auto.paths(self.config, self.job)[1].exists())
        self.destination.register_narrator_source.assert_not_called()

    def test_wrong_ack_never_authorizes_cleanup(self):
        auto.reserve(self.config, self.receipt)
        self.destination.register_narrator_source.return_value = {**self.ack, "item_id": "other"}
        self.assertEqual(self.tick(100)["state"], "retry")
        with self.assertRaises(SynthesisError):
            auto.require_release(self.config, self.receipt)

    def test_changed_retained_bundle_is_never_resent(self):
        auto.reserve(self.config, self.receipt)
        self.destination.register_narrator_source.side_effect = OSError("lost response")
        self.tick(100)
        _, path = auto.paths(self.config, self.job)
        value = json.loads(path.read_bytes())
        value["candidate"]["windows"].append({})
        path.write_bytes(canonical(value))
        self.assertEqual(self.tick(131)["state"], "retry")
        self.destination.register_narrator_source.assert_called_once()

    def test_destination_mismatch_prevents_binding_and_transfer(self):
        auto.reserve(self.config, self.receipt)
        self.mocks[1].return_value = {**self.target, "account": "other"}
        self.assertEqual(self.tick(100)["state"], "retry")
        self.mocks[6].assert_not_called()
        self.destination.register_narrator_source.assert_not_called()


    def test_manual_retry_preserves_bundle_and_rejects_stale_action(self):
        auto.reserve(self.config, self.receipt)
        self.destination.register_narrator_source.side_effect = [OSError("lost response"), self.ack]
        self.tick(100)
        before = auto.read(self.config, self.receipt)
        with self.assertRaises(SynthesisError):
            auto.resolve(self.config, self.job, self.book, "0" * 64, "retry")
        row = auto.resolve(self.config, self.job, self.book, before["receipt_sha256"], "retry")
        self.assertEqual(row["state"], "pending")
        self.assertEqual(row["binding_id"], before["binding_id"])
        self.assertEqual(row["bundle_sha256"], before["bundle_sha256"])
        self.assertEqual(self.tick(101)["state"], "published")
        self.mocks[6].assert_called_once()

    def test_decline_stops_retries_without_remote_mutation(self):
        auto.reserve(self.config, self.receipt)
        before = auto.read(self.config, self.receipt)
        row = auto.resolve(self.config, self.job, self.book, before["receipt_sha256"], "decline")
        self.assertEqual(row["state"], "declined")
        self.assertEqual(auto.require_release(self.config, self.receipt), row["receipt_sha256"])
        self.assertIsNone(self.tick(100))
        self.destination.register_narrator_source.assert_not_called()
        with self.assertRaises(SynthesisError):
            auto.resolve(self.config, self.job, self.book, row["receipt_sha256"], "retry")


if __name__ == "__main__":
    unittest.main()
