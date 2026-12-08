import hashlib
from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import Handler, Workbench, WorkbenchHTTPServer, load_static_assets
from epub_delivery import prepare_delivery
from epub_enrichment import canonical, prepare_artifact
from epub_timing import collect_timing
from heavy import Library, atomic_json, checkpoint_directory
from test_epub_alignment import A, B
from test_epub_assets import book
from test_epub_delivery import image_bytes
from test_epub_enrichment import PROFILE
from transcriber.contract import AudioIdentity, Cue, TranscriptWindow
from visual_review import ReviewError, VisualReview, stage_retained_delivery


class VisualReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.identity = AudioIdentity("home", "book", "a" * 64)
        self.cache = checkpoint_directory(self.root, self.identity, PROFILE)
        self.cache.mkdir(parents=True)
        self.windows = [
            TranscriptWindow(self.identity, 0, 300000, (Cue(0, 900, A), Cue(1000, 1900, B))).to_json(),
            TranscriptWindow(self.identity, 300000, 301000, ()).to_json()
        ]
        for index, window in enumerate(self.windows):
            atomic_json(self.cache / f"{index * 300000}.json", window)
        result = collect_timing(book("<p>" + A + "</p><img src='figure.png'/><img src='figure.png'/>"
                                     "<p>" + B + "</p><img src='figure.png'/>", image=image_bytes()), self.windows)
        source = prepare_artifact(self.root, {**result, "source_id": "home", "item_id": "book",
                                  "file_id": "42", "audio_revision": "a" * 64,
                                  "profile": PROFILE, "duration_ms": 301000})
        self.artifact_id = prepare_delivery(self.root, source["artifact_id"])["artifact_id"]
        self.path = self.root / "delivery" / (self.artifact_id + ".json")
        self.review = VisualReview(self.root)

    def test_review_retains_supporting_cues_and_independent_ratings(self):
        self.assertEqual(self.review.list(), {"artifacts": [self.artifact_id]})
        result = self.review.open(self.artifact_id)
        self.assertEqual(result["summary"]["candidate_count"], 2)
        self.assertEqual(result["summary"]["unique_png_count"], 1)
        rows = result["occurrences"]
        self.assertEqual(rows[0]["png_sha256"], rows[1]["png_sha256"])
        self.assertTrue(self.review.image(self.artifact_id, rows[0]["png_sha256"]).startswith(b"\x89PNG"))
        detail = self.review.detail(self.artifact_id, rows[0]["occurrence_index"])
        self.assertEqual([cue["text"] for cue in detail["cues"]], [A, B])
        self.assertTrue(all(cue["supporting"] for cue in detail["cues"]))
        self.assertEqual(detail["spine_index"], 0)
        self.assertIsInstance(detail["ebook_word_position"], int)
        original = self.path.read_bytes()
        self.review.rate(self.artifact_id, 0, "correct")
        self.review.rate(self.artifact_id, 1, "incorrect")
        reopened = VisualReview(self.root)
        self.assertEqual([row["rating"] for row in reopened.open(self.artifact_id)["occurrences"]],
                         ["correct", "incorrect"])
        reopened.rate(self.artifact_id, 0, "unreviewed")
        self.assertEqual(reopened.detail(self.artifact_id, 0)["rating"], "unreviewed")
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(json.loads(original)["playback_qualified"])

    def test_corrupt_candidate_and_changed_checkpoint_are_rejected(self):
        self.review.open(self.artifact_id)
        with self.assertRaises(ReviewError):
            self.review.image("b" * 64, "c" * 64)
        with self.assertRaises(ReviewError):
            self.review.rate(self.artifact_id, 2, "correct")
        with self.assertRaises(ReviewError):
            self.review.rate(self.artifact_id, 0, "approved")
        self.path.write_bytes(self.path.read_bytes() + b" ")
        with self.assertRaisesRegex(ReviewError, "digest"):
            self.review.open(self.artifact_id)
        self.path.write_bytes(self.path.read_bytes()[:-1])
        self.windows[0]["cues"][0]["text"] = "Changed text"
        atomic_json(self.cache / "0.json", self.windows[0])
        with self.assertRaisesRegex(ReviewError, "digest"):
            VisualReview(self.root).open(self.artifact_id)

    def test_readdressed_candidate_with_forged_timing_is_rejected(self):
        value = json.loads(self.path.read_bytes())
        value["occurrences"][0]["latest_ms"] -= 1
        raw = canonical(value)
        key = hashlib.sha256(raw).hexdigest()
        (self.path.parent / (key + ".json")).write_bytes(raw)
        with self.assertRaisesRegex(ReviewError, "does not match enrichment"):
            self.review.open(key)

    def test_failed_rating_write_does_not_change_session(self):
        self.review.open(self.artifact_id)
        with patch("visual_review.os.replace", side_effect=OSError("failed")):
            with self.assertRaises(OSError):
                self.review.rate(self.artifact_id, 0, "correct")
        self.assertEqual(self.review.detail(self.artifact_id, 0)["rating"], "unreviewed")
        self.assertEqual(list((self.root / "review").iterdir()), [])

    def test_retained_stage_validates_provenance_and_uses_exact_bytes(self):
        library = Library("https://example.test", "home", "token")
        server = Mock()
        server.stage_visuals.return_value = {"state": "staged"}
        with patch.object(library.source, "manifest", return_value=SimpleNamespace(
                identity=self.identity, duration_ms=301000)) as manifest:
            result = stage_retained_delivery(self.root, library, server, PROFILE, self.artifact_id)
            self.assertEqual(result, {"state": "staged"})
            args = server.stage_visuals.call_args.args
            self.assertEqual(args[:3], ("token", self.artifact_id, self.path.read_bytes()))
            self.assertEqual(args[4], 2)
            manifest.assert_called_once_with("book", "token")
            server.reset_mock()
            with self.assertRaisesRegex(ReviewError, "configured source"):
                stage_retained_delivery(self.root, library, server, PROFILE + "wrong", self.artifact_id)
            with self.assertRaisesRegex(ReviewError, "selected book"):
                stage_retained_delivery(self.root, library, server, PROFILE, self.artifact_id, expected_item="other")
            manifest.return_value.duration_ms = 300000
            with self.assertRaisesRegex(ReviewError, "revision changed"):
                stage_retained_delivery(self.root, library, server, PROFILE, self.artifact_id)
            self.path.write_bytes(self.path.read_bytes() + b" ")
            with self.assertRaisesRegex(ReviewError, "digest"):
                stage_retained_delivery(self.root, library, server, PROFILE, self.artifact_id)
            server.stage_visuals.assert_not_called()

    def test_actual_http_routes_and_origin_restrictions(self):
        with WorkbenchHTTPServer(("127.0.0.1", 0), Handler) as server, patch("app.GpuEngine"):
            server.host = "127.0.0.1:" + str(server.server_port)
            server.static_assets = load_static_assets()
            instance = Workbench(Library("https://example.test/audiobookshelf", "home", "token"),
                                 None, PROFILE, self.root)
            server.workbench = SimpleNamespace(transcriber=lambda: nullcontext(instance))
            instance.catalog["book"] = {"title": "Test Book"}
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            base = "http://" + server.host

            def post(route, value, origin=base):
                request = Request(base + "/api/review/" + route, data=canonical(value),
                                  headers={"Origin": origin, "Content-Type": "application/json"})
                with urlopen(request, timeout=10) as response:
                    return json.load(response)

            try:
                with urlopen(base + "/review", timeout=10) as response:
                    self.assertIn(b"Visual review", response.read())
                self.assertEqual(post("list", {}), {"artifacts": [self.artifact_id]})
                with self.assertRaises(HTTPError) as failure:
                    post("open", {"artifact_id": self.artifact_id}, "http://example.test")
                self.assertEqual(failure.exception.code, 403)
                failure.exception.close()
                with patch("app.stage_retained_delivery", return_value={"state": "staged"}) as transfer:
                    self.assertEqual(post("stage", {"artifact_id": self.artifact_id}), {"state": "staged"})
                    transfer.assert_called_once_with(self.root, instance.library, None, PROFILE, self.artifact_id)
                    instance.running = True
                    with self.assertRaises(HTTPError) as failure:
                        post("stage", {"artifact_id": self.artifact_id})
                    self.assertEqual(failure.exception.code, 409)
                    failure.exception.close()
                    instance.running = False
                result = post("open", {"artifact_id": self.artifact_id})
                self.assertEqual(result["title"], "Test Book")
                self.assertEqual(result["book_url"], "https://example.test/audiobookshelf/item/book")
                self.assertEqual(result["file_id"], "42")
                self.assertNotIn("source_id", result)
                self.assertNotIn("token", json.dumps(result))
                instance.library = Library("https://other.test", "other", "token")
                other = post("open", {"artifact_id": self.artifact_id})
                self.assertIsNone(other["book_url"])
                self.assertIsNone(other["title"])
                key = result["occurrences"][0]["png_sha256"]
                with urlopen(base + "/api/review/image/" + self.artifact_id + "/" + key, timeout=10) as response:
                    self.assertEqual(response.headers.get_content_type(), "image/png")
                    self.assertEqual(response.headers["Cross-Origin-Resource-Policy"], "same-origin")
                    self.assertEqual(hashlib.sha256(response.read()).hexdigest(), key)
                self.assertEqual(post("detail", {"artifact_id": self.artifact_id, "index": 0})["rating"],
                                 "unreviewed")
                self.assertEqual(post("rate", {"artifact_id": self.artifact_id, "index": 0,
                                               "state": "correct"})["rating"], "correct")
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
