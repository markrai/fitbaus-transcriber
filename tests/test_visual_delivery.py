import base64
from contextlib import contextmanager
from types import SimpleNamespace
import hashlib
import json
import struct
import unittest
import zlib
from unittest.mock import patch

from transcriber.visual_delivery import MAX_PNGS, MAX_TOTAL_PNG, DeliveryError, canonical, import_delivery, validate_candidate
from transcriber.audiobookshelf import Audiobookshelf, SourceConfig, SourceError
from transcriber.jobs import QueueError
from transcriber.contract import Cue, TranscriptWindow
import test_heavy_import


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(pixel=b"\xff\x00\x00\xff"):
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00" + pixel)) + chunk(b"IEND", b""))


class VisualDeliveryTests(unittest.TestCase):
    def setUp(self):
        fixture = test_heavy_import.HeavyImportTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.store = fixture.store
        self.source = fixture.source
        self.source.verify_epub = lambda *args: None
        self.config = fixture.config
        self.job_id = fixture.publish()["job_id"]
        raw = png()
        key = hashlib.sha256(raw).hexdigest()
        transcript = hashlib.sha256(b"".join(canonical(w) + b"\n" for w in fixture.bundle["windows"])).hexdigest()
        self.value = {"schema": "fitbaus.epub-delivery-candidate/v1",
                      "render_policy": "static-rgba-png/v2", "timing_policy": "exact-anchor-bounds/v1",
                      "source_artifact_id": "c" * 64, "edition_verified": False,
                      "render_qualified": False, "playback_qualified": False,
                      "identity": {"source_id": "home", "item_id": "book", "file_id": "42",
                                   "audio_revision": "a" * 64, "profile": fixture.bundle["profile"],
                                   "duration_ms": 301000, "epub_sha256": "b" * 64,
                                   "transcript_sha256": transcript},
                      "summary": {"candidate_count": 1, "unique_png_count": 1,
                                  "withheld_count": 0, "withheld_reasons": {}},
                      "pngs": [{"png_sha256": key, "width": 1, "height": 1, "size": len(raw),
                                "payload_base64": base64.b64encode(raw).decode("ascii")}],
                      "occurrences": [{"occurrence_index": 0, "source_asset_id": "d" * 64,
                                       "png_sha256": key, "earliest_ms": 0, "latest_ms": 1000,
                                       "method": "within_exact_cue"}]}

    def stage(self):
        raw = canonical(self.value)
        return import_delivery(self.store, self.source, self.config, "token", raw,
                               hashlib.sha256(raw).hexdigest())

    def stored(self):
        with self.store.transaction() as db:
            row = db.execute("SELECT payload FROM visual_candidates WHERE parent_id=?", (self.job_id,)).fetchone()
            return None if row is None else json.loads(row["payload"])

    def test_stage_idempotent_and_reimport_invalidates(self):
        with patch.object(self.source, "verify_epub") as verify:
            result = self.stage()
            verify.assert_called_once_with("book", "42", "b" * 64, "token")
        self.assertEqual(result["state"], "staged")
        self.assertFalse(result["playback_qualified"])
        self.assertEqual(self.stored(), self.value)
        self.assertTrue(self.stage()["reused"])
        self.fixture.publish()
        self.assertIsNone(self.stored())

    def test_invalid_replacement_preserves_previous(self):
        self.stage()
        old = self.stored()
        self.value["occurrences"][0]["latest_ms"] = 999
        with self.assertRaisesRegex(DeliveryError, "transcript"):
            self.stage()
        self.assertEqual(self.stored(), old)
        self.value["occurrences"][0]["latest_ms"] = 1000
        self.value["identity"]["transcript_sha256"] = "e" * 64
        with self.assertRaisesRegex(DeliveryError, "transcript"):
            self.stage()
        self.assertEqual(self.stored(), old)

    def test_invalid_source_and_storage_quota(self):
        with patch.object(self.source, "verify_epub", side_effect=SourceError("stale_revision")):
            with self.assertRaises(SourceError):
                self.stage()
        self.assertIsNone(self.stored())
        with patch("transcriber.visual_delivery.MAX_STORE_BYTES", 1), self.assertRaises(QueueError):
            self.stage()
        self.assertIsNone(self.stored())

    def test_strict_candidate_validation(self):
        raw = canonical(self.value)
        with self.assertRaises(DeliveryError):
            validate_candidate(raw, "f" * 64, self.config)
        for target, key, changed in (
                (self.value, "playback_qualified", True),
                (self.value["pngs"][0], "width", True),
                (self.value["pngs"][0], "payload_base64", "AAAA"),
                (self.value["occurrences"][0], "method", "invented"),
                (self.value["summary"], "candidate_count", 2)):
            previous = target[key]
            target[key] = changed
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.stage()
            target[key] = previous

    def test_large_candidate_and_png_count_boundary(self):
        self.assertEqual(MAX_PNGS, 2048)
        images, rows = [], []
        for index in range(MAX_PNGS + 1):
            payload = png(index.to_bytes(3, "big") + b"\xff")
            key = hashlib.sha256(payload).hexdigest()
            images.append({"png_sha256": key, "width": 1, "height": 1, "size": len(payload),
                           "payload_base64": base64.b64encode(payload).decode("ascii")})
            rows.append({"occurrence_index": index, "source_asset_id": f"{index:064x}",
                         "png_sha256": key, "earliest_ms": 0, "latest_ms": 1000,
                         "method": "within_exact_cue"})
        for count in (289, MAX_PNGS):
            self.value["pngs"] = sorted(images[:count], key=lambda image: image["png_sha256"])
            self.value["occurrences"] = rows[:count]
            self.value["summary"].update(candidate_count=count, unique_png_count=count)
            self.assertEqual(self.stage()["state"], "staged")
            self.assertEqual(self.stored(), self.value)
        previous = self.stored()
        self.value["pngs"] = sorted(images, key=lambda image: image["png_sha256"])
        self.value["occurrences"] = rows
        self.value["summary"].update(candidate_count=len(rows), unique_png_count=len(images))
        with self.assertRaisesRegex(DeliveryError, "PNG count"):
            self.stage()
        self.assertEqual(self.stored(), previous)

    def test_large_deduplicated_source_catalogue(self):
        key = self.value["pngs"][0]["png_sha256"]
        self.value["occurrences"] = [
            {"occurrence_index": index, "source_asset_id": f"{index:064x}", "png_sha256": key,
             "earliest_ms": 0, "latest_ms": 1000, "method": "within_exact_cue"}
            for index in range(MAX_PNGS)]
        self.value["summary"].update(candidate_count=MAX_PNGS)
        self.assertEqual(self.stage()["state"], "staged")
        self.assertEqual(self.stored(), self.value)

    def test_aggregate_png_budget_remains_independent_of_asset_count(self):
        self.assertEqual(MAX_TOTAL_PNG, 16 * 1024 * 1024)
        with patch("transcriber.visual_delivery.MAX_TOTAL_PNG", self.value["pngs"][0]["size"] - 1):
            with self.assertRaisesRegex(DeliveryError, "PNG quota"):
                self.stage()
        self.assertIsNone(self.stored())

    def test_bounded_gap_policy_verifies_real_cue_endpoints(self):
        fixture = self.fixture
        cues = tuple(Cue(index * 1000, index * 1000 + 900, f"Cue {index}")
                     for index in range(5))
        fixture.bundle["windows"][0] = TranscriptWindow(fixture.identity, 0, 300000, cues).to_json()
        self.job_id = fixture.publish()["job_id"]
        self.value["identity"]["transcript_sha256"] = hashlib.sha256(
            b"".join(canonical(w) + b"\n" for w in fixture.bundle["windows"])).hexdigest()
        row = self.value["occurrences"][0]
        row.update(earliest_ms=0, latest_ms=2900, method="between_bounded_exact_cues")
        with self.assertRaisesRegex(DeliveryError, "occurrence"):
            self.stage()
        self.value["timing_policy"] = "exact-anchor-bounds/v2"
        for end in (2900, 3900):
            row["latest_ms"] = end
            self.assertEqual(self.stage()["state"], "staged")
        previous = self.stored()
        for end in (1900, 4900, 3899):
            row["latest_ms"] = end
            with self.assertRaisesRegex(DeliveryError, "transcript"):
                self.stage()
            self.assertEqual(self.stored(), previous)
        row.update(latest_ms=1900, method="between_adjacent_exact_cues")
        self.assertEqual(self.stage()["state"], "staged")

    def test_incomplete_transcript_is_not_accepted(self):
        with self.store.transaction() as db:
            db.execute("DELETE FROM windows WHERE parent_id=? AND start_ms=300000", (self.job_id,))
        with self.assertRaises(DeliveryError):
            self.stage()
        self.assertIsNone(self.stored())


class CompanionVerificationTests(unittest.TestCase):
    def test_streams_only_selected_epub_and_rechecks_metadata(self):
        source = Audiobookshelf(SourceConfig("home", "https://example.test"))
        payload = b"example EPUB bytes"
        calls = []
        row = {"ino": "42", "fileType": "ebook",
               "metadata": {"filename": "Book.epub", "ext": ".epub", "size": len(payload), "mtimeMs": 1}}
        item = {"id": "book", "mediaType": "book", "media": {"ebookFile": row},
                "libraryFiles": [row]}

        @contextmanager
        def get(path, token):
            calls.append((path, token))
            data = json.dumps(item).encode() if path.endswith("?expanded=1") else payload
            headers = SimpleNamespace(get_content_type=lambda: "application/json",
                                      get=lambda key: str(len(data)) if key == "Content-Length" else None)
            yield SimpleNamespace(headers=headers, data=data)

        with patch.object(source, "_get", side_effect=get), \
                patch.object(source, "_chunks", side_effect=lambda response, *args: [response.data]):
            source.verify_epub("book", "42", hashlib.sha256(payload).hexdigest(), "token")
            self.assertEqual(calls, [("/api/items/book?expanded=1", "token"),
                                     ("/api/items/book/file/42", "token"),
                                     ("/api/items/book?expanded=1", "token")])
            with self.assertRaisesRegex(SourceError, "stale_revision"):
                source.verify_epub("book", "42", "a" * 64, "token")
            with self.assertRaisesRegex(SourceError, "not_found"):
                source.verify_epub("book", "43", "a" * 64, "token")


if __name__ == "__main__":
    unittest.main()
