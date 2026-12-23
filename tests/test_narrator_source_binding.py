import copy
import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path, PurePosixPath
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from transcriber.audiobookshelf import SourceConfig, SourceError
from transcriber.narrator_synthesis import SynthesisError, canonical, seal, sha
from transcriber.workbench import narrator_source_binding as binding

JOB = "1" * 64
BOOK = "2" * 64
PLAN = "3" * 64
PROJECT = "4" * 64
SOURCE = "5" * 64
AUDIO = "6" * 64
TIMELINE = "7" * 64
ROOT = PurePosixPath("/library/book")


class SourceBindingTests(unittest.TestCase):
    def setUp(self):
        self.record = {"job_id": JOB, "book_id": BOOK, "plan_sha256": PLAN,
                       "m4b_sha256": AUDIO, "m4b_bytes": 123}
        self.candidate = seal({
            "schema": binding.PIECE_SCHEMA, **self.record, "source_sha256": SOURCE,
            "timeline_sha256": TIMELINE, "timing": {"duration_frames": 24000},
            "publication_authorized": False, "playback_qualified": False,
            "text_basis": "intended-source-text", "timing_granularity": "accepted-piece",
            "windows": []}, "candidate_sha256")
        self.destination = ("library", ROOT, ROOT / "book.m4b", PROJECT, "api_transferred")
        self.report = {"state": "exact_primary", "audio_verified": True, "mutated": False,
                       "job_id": JOB, "book_id": BOOK, "item_id": "item", "project_id": PROJECT,
                       "route": "api_transferred", "source_sha256": SOURCE}
        self.track = {"ino": "audio", "metadata": {"size": 123, "mtimeMs": 1000, "ctimeMs": 1000,
                                                  "path": str(ROOT / "book.m4b")},
                      "contentUrl": "/api/items/item/file/audio", "startOffset": 0, "duration": 1}
        self.item = {"id": "item", "libraryId": "library", "path": str(ROOT), "mediaType": "book",
                     "isMissing": False, "isInvalid": False, "libraryFiles": [],
                     "media": {"audioFiles": [copy.deepcopy(self.track)], "tracks": [self.track]}}
        self.library = SimpleNamespace(
            source=SimpleNamespace(config=SourceConfig("home", "https://abs.example")),
            get_json=lambda _: copy.deepcopy(self.item))
        self.config = {}
        self.patches = [
            patch.object(binding, "record_for", return_value=(self.record, None)),
            patch.object(binding, "delivery_binding", return_value=self.destination),
            patch.object(binding, "build_candidate", return_value=self.candidate),
            patch.object(binding, "audit", return_value=self.report),
            patch.object(binding, "open_verified", side_effect=lambda *a: (io.BytesIO(), 123)),
        ]
        self.mocks = []
        for patcher in self.patches:
            self.mocks.append(patcher.start())
            self.addCleanup(patcher.stop)

    def bind(self):
        return binding.bind_source(self.config, self.library, JOB, "item", "ffprobe")

    def test_exact_binding_is_private_and_uses_fresh_readback(self):
        value = self.bind()
        proof = value["binding"]
        self.assertEqual(value["candidate"], self.candidate)
        self.assertEqual(proof["manifest"]["source_id"], "home")
        self.assertEqual(proof["manifest"]["item_id"], "item")
        self.assertEqual(proof["manifest"]["duration_ms"], 1000)
        self.assertEqual(proof["source_address_sha256"], sha(canonical("https://abs.example")))
        self.assertTrue(proof["remote_audio_verified"])
        self.assertTrue(proof["remote_primary_epub_verified"])
        self.assertFalse(proof["playback_qualified"])
        self.assertFalse(proof["publication_authorized"])
        self.assertEqual(proof, seal({k: v for k, v in proof.items() if k != "binding_sha256"},
                                     "binding_sha256"))
        self.mocks[2].assert_called_once_with({}, JOB, "ffprobe", ffmpeg=None,
                                              reconstruct=True, piece_timing=True)
        self.mocks[3].assert_called_once_with({}, self.library, JOB, "item")

    def cuda_admission(self, path):
        marker = path.parent / "cuda-admission.json"
        receipt = seal({"schema": binding.admission.ADMISSION, "handoff_sha256": "8" * 64,
                        "job_id": JOB, "plan_sha256": PLAN, "project_id": PROJECT, "book_id": BOOK,
                        "workbench_admitted": True, "publication_authorized": False}, "admission_sha256")
        marker.write_bytes(canonical(receipt))
        return marker, receipt

    def test_cuda_binding_and_schema_follow_sealed_admission(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "book.m4b"
            self.cuda_admission(path)
            self.mocks[0].return_value = (self.record, path)
            with patch.object(binding, "cuda_candidate", return_value=self.candidate) as build:
                self.assertEqual(binding.publication_schema({}, self.record, path, PROJECT),
                                 binding.PIECE_SCHEMA)
                self.assertEqual(self.bind()["candidate"], self.candidate)
                build.assert_called_once_with({}, self.record, path, PROJECT)
                with self.assertRaisesRegex(SynthesisError, "accepted-piece"):
                    binding.bind_source({}, self.library, JOB, "item", None, screen_chunks=True)
                with self.assertRaisesRegex(SynthesisError, "accepted-piece"):
                    binding.bind_source({}, self.library, JOB, "item", None, model_directory="model")
            self.mocks[2].assert_not_called()

    def test_tampered_cuda_admission_cannot_fall_back_to_mlx(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "book.m4b"
            marker, receipt = self.cuda_admission(path)
            receipt["project_id"] = "9" * 64
            marker.write_bytes(canonical(seal({k: v for k, v in receipt.items() if k != "admission_sha256"},
                                              "admission_sha256")))
            self.mocks[0].return_value = (self.record, path)
            with self.assertRaisesRegex(SynthesisError, "admission identity"):
                binding.publication_schema({}, self.record, path, PROJECT)
            with self.assertRaisesRegex(SynthesisError, "admission identity"):
                self.bind()
            self.mocks[2].assert_not_called()

    def test_absent_cuda_marker_requires_verified_non_cuda_job(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "book.m4b"
            with patch.object(binding, "checked_plan", return_value={"plan_sha256": PLAN}) as plan, \
                    patch.object(binding, "checkpoint_reader") as job:
                job.side_effect = SynthesisError("Missing retained job")
                with self.assertRaisesRegex(SynthesisError, "Missing retained job"):
                    binding.publication_schema({}, self.record, path, PROJECT)
                job.side_effect = None
                self.assertEqual(binding.publication_schema({}, self.record, path, PROJECT),
                                 binding.screen.SCHEMA)
                plan.assert_called_with({}, self.record, path.parent)
                job.assert_called_with({}, self.record, {"plan_sha256": PLAN})

    def test_mismatched_primary_or_source_blocks_binding(self):
        for change in ({"state": "exact_attached_not_primary"}, {"source_sha256": "8" * 64},
                       {"audio_verified": False}, {"project_id": "8" * 64}):
            with self.subTest(change=change):
                self.mocks[3].return_value = {**self.report, **change}
                with self.assertRaises(SynthesisError):
                    self.bind()

    def test_other_playback_track_rejected(self):
        self.track["ino"] = "different"
        self.track["contentUrl"] = "/api/items/item/file/different"
        with self.assertRaisesRegex(SynthesisError, "Playback track"):
            self.bind()
        self.mocks[3].assert_not_called()

    def test_duration_disagreement_rejected(self):
        self.track["duration"] = 1.1
        with self.assertRaisesRegex(SynthesisError, "duration differs"):
            self.bind()

    def test_one_ms_rounding_is_reported_not_silently_changed(self):
        self.track["duration"] = 1.001
        proof = self.bind()["binding"]
        self.assertEqual(proof["duration_delta_ms"], 1)
        self.assertEqual(proof["candidate_duration_ms"], 1000)
        self.assertEqual(proof["manifest"]["duration_ms"], 1001)

    def test_remote_revision_changed_during_audit(self):
        def change(*args):
            self.track["metadata"]["mtimeMs"] += 1
            return self.report
        self.mocks[3].side_effect = change
        with self.assertRaisesRegex(SynthesisError, "metadata changed"):
            self.bind()

    def test_changed_destination_rejected(self):
        self.mocks[1].side_effect = [self.destination, (*self.destination[:4], "api_indexed")]
        with self.assertRaisesRegex(SynthesisError, "destination changed"):
            self.bind()

    def test_tampered_candidate_rejected_before_remote_readback(self):
        self.candidate["windows"].append({"start_ms": 0})
        with self.assertRaisesRegex(SynthesisError, "candidate does not match"):
            self.bind()
        self.mocks[3].assert_not_called()

    def test_authentication_failure_does_not_emit_candidate(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("transcriber.workbench.narrator.read_config", return_value={}), \
                patch("transcriber.workbench.abs_auth.authenticate", side_effect=SourceError("unauthorized")), \
                patch.object(binding.shutil, "which", return_value="ffprobe"), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(binding.main(["--job-id", JOB, "--item-id", "item", "--source-id", "home",
                                           "--abs-url", "https://abs.example"]), 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("Source binding blocked", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
