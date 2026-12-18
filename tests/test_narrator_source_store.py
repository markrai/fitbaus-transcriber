import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

from transcriber.audiobookshelf import SourceConfig, SourceError, parse_manifest
from transcriber.narrator_synthesis import canonical, seal, sha
from transcriber.narrator_source_store import stage, preview, database_path, validate_bundle
from transcriber.workbench.narrator_timing import candidate_windows
from transcriber.workbench.narrator_refined_candidate import make_candidate, provenance, GRANULARITY
from transcriber.workbench.narrator_pause_timing import settings


AUDIO = b"mastered audiobook"
EPUB = b"original source"
SOURCE = SourceConfig("home", "http://abs:13378")


class Remote:
    config = SOURCE

    def __init__(self):
        audio = {"ino": "audio", "metadata": {"size": len(AUDIO), "mtimeMs": 1, "ctimeMs": 1},
                 "startOffset": 0, "duration": 1, "contentUrl": "/api/items/book/file/audio"}
        self.item = {"id": "book", "libraryId": "library", "mediaType": "book",
                     "isInvalid": False, "isMissing": False,
                     "media": {"tracks": [audio], "audioFiles": [copy.deepcopy(audio)],
                               "ebookFile": {"ino": "epub", "metadata": {
                                   "filename": "source.epub", "ext": ".epub", "size": len(EPUB)}}}}
        self.files = {"audio": AUDIO, "epub": EPUB}
        self.reads = []
        self.allowed = True

    def manifest(self, item_id, token):
        if not self.allowed or token != "token":
            raise SourceError("forbidden")
        return parse_manifest(self.config, item_id, self.item)

    def _get(self, path, token):
        if not self.allowed or token != "token":
            raise SourceError("forbidden")
        self.reads.append(path)
        if path.endswith("?expanded=1"):
            raw = canonical(self.item)
        else:
            raw = self.files[path.rsplit("/", 1)[-1]]
        result = io.BytesIO(raw)
        result.headers = SimpleNamespace(get_content_type=lambda: "application/json",
                                         get=lambda key: str(len(raw)) if key == "Content-Length" else None)
        return result

    def _chunks(self, response, limit, deadline):
        yield response.read(limit + 1)


def bundle(remote):
    identity = {"job_id": "1" * 64, "book_id": "2" * 64, "plan_sha256": "3" * 64,
                "source_sha256": sha(EPUB), "m4b_sha256": sha(AUDIO), "m4b_bytes": len(AUDIO),
                "timeline_sha256": "4" * 64, "publication_authorized": False,
                "playback_qualified": False, "text_basis": "intended-source-text"}
    text = "Read this."
    timing = {"duration_frames": 24000, "sample_rate": 24000, "start_frame": 0,
              "basis": "aac-stream-metadata-and-first-packet", "priming_frames": 1024,
              "duration_delta_frames": 0}
    ranges = [{"segment_index": 0, "piece_index": 0, "source_text": text,
               "source_text_sha256": sha(text.encode()), "audio_sha256": "5" * 64,
               "source_start_char": 0, "source_end_char": len(text),
               "start_frame": 0, "end_frame": 24000,
               "untrimmed_start_frame": 0, "untrimmed_end_frame": 24000}]
    candidate = seal({**identity, "schema": "fitbaus.narrator-source-window-candidate/v3",
                      "timing_granularity": "accepted-piece", "timing": timing,
                      "piece_ranges": ranges,
                      "windows": candidate_windows({"segments": []}, timing, ranges=ranges)}, "candidate_sha256")
    proof = seal({**identity, "schema": "fitbaus.narrator-source-revision-binding/v1",
                  "project_id": "6" * 64, "candidate_sha256": candidate["candidate_sha256"],
                  "remote_audio_verified": True, "remote_primary_epub_verified": True,
                  "source_address_sha256": sha(canonical(SOURCE.base_url)),
                  "manifest": remote.manifest("book", "token").to_json(),
                  "library_id": "library", "candidate_duration_ms": 1000, "duration_delta_ms": 0},
                 "binding_sha256")
    return {"binding": proof, "candidate": candidate}


class NarratorSourceStoreTests(unittest.TestCase):
    def setUp(self):
        self.remote = Remote()
        self.value = bundle(self.remote)
        self.ident = self.value["binding"]["binding_sha256"]
        self.revision = self.value["binding"]["manifest"]["audio_revision"]
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def stage(self):
        return stage(self.root, self.remote, "token", canonical(self.value), self.ident)

    def preview(self):
        return preview(self.root, self.remote, "token", "book", self.revision, 0, 1000)

    def test_stage_and_read_only_preview(self):
        receipt = self.stage()
        self.assertEqual(receipt["state"], "staged")
        self.assertFalse(receipt["publication_authorized"])
        self.assertFalse(receipt["reused"])
        self.assertTrue(self.stage()["reused"])
        self.assertEqual(self.preview()["window"]["cues"],
                         [{"start_ms": 0, "end_ms": 1000, "text": "Read this."}])
        self.assertIn("/api/items/book/file/audio", self.remote.reads)
        self.assertIn("/api/items/book/file/epub", self.remote.reads)

    def test_refined_candidate_stages_with_separate_provenance(self):
        self.remote.item["media"]["tracks"][0]["duration"] = 20
        self.remote.item["media"]["audioFiles"][0]["duration"] = 20
        value = bundle(self.remote)
        base = value["candidate"]
        row = base["piece_ranges"][0]
        text = "Some people walked home. Then they made dinner."
        row.update(source_text=text, source_text_sha256=sha(text.encode()),
                   source_end_char=len(text), end_frame=480000, untrimmed_end_frame=480000)
        base["timing"]["duration_frames"] = 480000
        base["windows"] = candidate_windows({}, base["timing"], ranges=[row])
        base = seal({k: v for k, v in base.items() if k != "candidate_sha256"}, "candidate_sha256")
        candidate = make_candidate(base, {
            "policy": settings(), "model_sha256": "9" * 64,
            "versions": {"faster-whisper": "1.2.1"},
            "pieces": [{"segment_index": 0, "piece_index": 0,
                        "source_text_sha256": row["source_text_sha256"], "probe_audio_sha256": "8" * 64,
                        "cuts": [{"source_offset": text.index("Then"), "cut_frame": 240000,
                                  "pause_start_frame": 235200, "pause_end_frame": 244800,
                                  "anchor_end_frame": 235200, "anchor_start_frame": 244800,
                                  "observed_word_index": 4}]}]})
        proof = value["binding"]
        proof.update(candidate_sha256=candidate["candidate_sha256"], candidate_duration_ms=20000,
                     timing_granularity=GRANULARITY, refinement_provenance=provenance(candidate))
        proof = seal({k: v for k, v in proof.items() if k != "binding_sha256"}, "binding_sha256")
        self.value = {"binding": proof, "candidate": candidate}
        self.ident = proof["binding_sha256"]
        self.revision = proof["manifest"]["audio_revision"]
        self.stage()
        result = preview(self.root, self.remote, "token", "book", self.revision, 0, 20000)
        self.assertEqual(result["timing_granularity"], GRANULARITY)
        self.assertEqual(result["refinement_provenance"], provenance(candidate))
        self.assertEqual(len(result["window"]["cues"]), 2)
        self.assertFalse(result["publication_authorized"])

    def test_auth_required_before_staging_and_preview(self):
        self.remote.allowed = False
        with self.assertRaises(SourceError):
            self.stage()
        self.assertFalse(database_path(self.root).exists())
        self.remote.allowed = True
        self.stage()
        self.remote.allowed = False
        with self.assertRaises(SourceError):
            self.preview()

    def test_same_size_wrong_remote_bytes_refused(self):
        for file_id in ("audio", "epub"):
            with self.subTest(file_id=file_id):
                original = self.remote.files[file_id]
                self.remote.files[file_id] = b"x" * len(original)
                with self.assertRaises(SourceError):
                    self.stage()
                self.assertFalse(database_path(self.root).exists())
                self.remote.files[file_id] = original

    def test_stale_revision_or_primary_epub_blocks_preview(self):
        self.stage()
        self.remote.item["media"]["tracks"][0]["metadata"]["mtimeMs"] = 2
        with self.assertRaises(SourceError):
            self.preview()
        self.remote.item["media"]["tracks"][0]["metadata"]["mtimeMs"] = 1
        self.remote.item["media"]["ebookFile"]["ino"] = "different"
        with self.assertRaises(SourceError):
            self.preview()

    def test_conflicting_binding_preserves_existing(self):
        self.stage()
        proof = self.value["binding"]
        self.value["binding"] = seal({**{k: v for k, v in proof.items() if k != "binding_sha256"},
                                       "checked_at": 123}, "binding_sha256")
        self.ident = self.value["binding"]["binding_sha256"]
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.stage()
        self.assertEqual(self.preview()["binding_sha256"], proof["binding_sha256"])

    def test_tampered_windows_rejected_even_if_resealed(self):
        candidate = self.value["candidate"]
        candidate["windows"][0]["cues"][0]["text"] = "Wrong text."
        self.value["candidate"] = seal({k: v for k, v in candidate.items() if k != "candidate_sha256"},
                                       "candidate_sha256")
        proof = self.value["binding"]
        proof["candidate_sha256"] = self.value["candidate"]["candidate_sha256"]
        self.value["binding"] = seal({k: v for k, v in proof.items() if k != "binding_sha256"}, "binding_sha256")
        self.ident = self.value["binding"]["binding_sha256"]
        with self.assertRaisesRegex(ValueError, "do not reproduce"):
            self.stage()
        self.assertEqual(self.remote.reads, [])


if __name__ == "__main__":
    unittest.main()
