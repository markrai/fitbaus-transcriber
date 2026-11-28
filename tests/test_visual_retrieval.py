import hashlib
import http.client
import json
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from transcriber.audiobookshelf import SourceConfig, SourceError
from transcriber.config import Config
from transcriber.contract import AudioIdentity
from transcriber.jobs import JobStore, QueueError
from transcriber.runner import JobRunner
from transcriber.server import Service
from transcriber.visual_delivery import DeliveryError
from transcriber.visual_retrieval import CACHE_SECONDS, VisualRetrieval
import test_visual_delivery


OPERATOR = "a" * 64
USER = "source-user"
METADATA = ("Book.epub", 123, 1000)


class VisualRetrievalTests(unittest.TestCase):
    def setUp(self):
        fixture = test_visual_delivery.VisualDeliveryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.store = fixture.store
        self.config = fixture.config
        self.manifest = fixture.fixture.manifest
        self.metadata = METADATA
        self.allowed = True
        self.source = fixture.source
        self.source.manifest = Mock(side_effect=self.authorize)
        self.source.epub_metadata = Mock(side_effect=self.epub_metadata)
        self.source.verify_epub = Mock(side_effect=self.verify)
        self.key = fixture.stage()["candidate_id"]
        self.png_id = fixture.value["pngs"][0]["png_sha256"]
        self.source.verify_epub.reset_mock()
        self.now = 0
        self.retrieval = VisualRetrieval(clock=lambda: self.now)

    def authorize(self, item, token):
        if not self.allowed or token not in (USER, "second-user", "token"):
            raise SourceError("forbidden")
        if item != self.manifest.identity.item_id:
            raise SourceError("not_found")
        return self.manifest

    def epub_metadata(self, item, file_id, token):
        self.authorize(item, token)
        if file_id != "42":
            raise SourceError("not_found")
        return self.metadata

    def verify(self, item, file_id, expected_digest, token):
        return self.epub_metadata(item, file_id, token)

    def retrieve(self, *, image=False, **kwargs):
        return self.retrieval.retrieve(self.store, self.source, self.config,
                                       kwargs.pop("token", USER), "book",
                                       kwargs.pop("revision", "a" * 64),
                                       **({"candidate_id": self.key, "image_id": self.png_id} if image else {}),
                                       **kwargs)

    def test_manifest_and_individual_image(self):
        manifest = self.retrieve()
        self.assertEqual(manifest["schema"], "fitbaus.visual-manifest/v1")
        self.assertEqual(manifest["state"], "staged_preview")
        self.assertTrue(manifest["available"])
        self.assertEqual(manifest["candidate_id"], self.key)
        self.assertFalse(manifest["playback_qualified"])
        self.assertFalse(manifest["edition_verified"])
        self.assertFalse(manifest["render_qualified"])
        self.assertEqual(manifest["summary"]["candidate_count"], 1)
        self.assertEqual(manifest["images"][0]["png_sha256"], self.png_id)
        self.assertEqual(manifest["occurrences"][0]["png_sha256"], self.png_id)
        self.assertNotIn("payload_base64", json.dumps(manifest))
        self.assertEqual(self.retrieve(image=True), test_visual_delivery.png())
        self.assertEqual(self.source.verify_epub.call_count, 1)
        self.assertEqual(self.retrieve(image=True, token="second-user"), test_visual_delivery.png())
        self.assertEqual(self.source.verify_epub.call_count, 2)
        self.now += CACHE_SECONDS
        self.retrieve(image=True, token="second-user")
        self.assertEqual(self.source.verify_epub.call_count, 3)
        self.metadata = ("Book.epub", 123, 2000)
        self.retrieve(image=True, token="second-user")
        self.assertEqual(self.source.verify_epub.call_count, 4)

    def test_access_and_revision_are_rechecked_even_on_cache_hit(self):
        self.retrieve()
        self.allowed = False
        with self.assertRaisesRegex(SourceError, "forbidden"):
            self.retrieve(image=True)
        self.allowed = True
        with self.assertRaisesRegex(SourceError, "unauthorized"):
            self.retrieve(image=True, guard=lambda: False)
        self.manifest.identity = AudioIdentity("home", "book", "b" * 64)
        with self.assertRaisesRegex(SourceError, "stale_revision"):
            self.retrieve(image=True)
        self.assertEqual(self.retrieve(revision="b" * 64)["state"], "unavailable")

    def test_candidate_replacement_and_reimport_invalidate_cache(self):
        self.retrieve()
        self.fixture.value["source_artifact_id"] = "f" * 64
        new_key = self.fixture.stage()["candidate_id"]
        self.assertNotEqual(new_key, self.key)
        with self.assertRaisesRegex(QueueError, "visual_candidate_changed"):
            self.retrieve(image=True)
        self.assertEqual(self.retrieve()["candidate_id"], new_key)
        with self.assertRaisesRegex(QueueError, "visual_not_found"):
            self.retrieve(candidate_id=new_key, image_id="0" * 64)
        self.fixture.fixture.publish()
        self.assertFalse(self.retrieve()["available"])
        with self.assertRaisesRegex(QueueError, "visual_not_found"):
            self.retrieve(image=True)

    def test_replacement_during_authorization_is_not_served(self):
        self.retrieve()
        def replace(*args):
            self.fixture.fixture.publish()
            return self.metadata
        self.source.epub_metadata.side_effect = replace
        with self.assertRaisesRegex(QueueError, "visual_candidate_changed"):
            self.retrieve(image=True)

    def test_corrupt_payload_and_missing_transcript_fail_closed(self):
        self.retrieve()
        self.now += CACHE_SECONDS
        with self.store.transaction() as db:
            row = db.execute("SELECT payload FROM visual_candidates").fetchone()
            raw = row["payload"]
            db.execute("UPDATE visual_candidates SET payload=?", (b" " + raw[1:],))
        with self.assertRaises(DeliveryError):
            self.retrieve()
        with self.store.transaction() as db:
            db.execute("UPDATE visual_candidates SET payload=?", (raw,))
            db.execute("DELETE FROM windows WHERE start_ms=300000")
        with self.assertRaises(DeliveryError):
            self.retrieve()

    def test_epub_digest_failure_after_metadata_change_is_not_served(self):
        self.retrieve()
        self.metadata = ("Book.epub", 124, 2000)
        self.source.verify_epub.side_effect = SourceError("stale_revision")
        with self.assertRaisesRegex(SourceError, "stale_revision"):
            self.retrieve(image=True)

    def test_http_routes_require_both_credentials(self):
        root = Path(self.fixture.fixture.temp.name)
        limits = Config(OPERATOR, "127.0.0.1", 8765, root,
                        SourceConfig("home", "http://localhost:13378"))
        runner = JobRunner(JobStore(root / "queue", limits.queue), self.source,
                           SimpleNamespace(config=self.config), root)
        service = Service(("127.0.0.1", 0), limits, runner, lambda: False)
        service.source = self.source
        service.background.store = self.store
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()

        def request(path, operator=OPERATOR, user=USER):
            headers = {}
            if operator is not None:
                headers["Authorization"] = "Bearer " + operator
            if user is not None:
                headers["X-Audiobookshelf-Token"] = user
            conn = http.client.HTTPConnection("127.0.0.1", service.server_port, timeout=5)
            try:
                conn.request("GET", path, headers=headers)
                response = conn.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                conn.close()

        path = "/v1/items/book/visuals/" + "a" * 64
        image_path = path + "/" + self.key + "/png/" + self.png_id
        try:
            self.assertTrue(json.loads(request("/v1/capabilities")[2])["visual_preview_api"])
            self.assertEqual(request(path, operator=None)[0], 401)
            self.assertEqual(request(image_path, user=None)[0], 401)
            self.assertEqual(request(image_path, user="denied")[0], 403)
            status, headers, raw = request(path)
            self.assertEqual(status, 200)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(json.loads(raw)["state"], "staged_preview")
            _, redeemed = service.pairing.redeem(service.pairing.issue())
            status, headers, raw = request(image_path, operator=redeemed["token"])
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"], "image/png")
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(int(headers["Content-Length"]), len(raw))
            self.assertEqual(hashlib.sha256(raw).hexdigest(), self.png_id)
            service.pairing.revoke_all()
            self.assertEqual(request(image_path, operator=redeemed["token"])[0], 401)
            self.assertEqual(request(path + "/" + self.key + "/png/" + "0" * 64)[0], 404)
            self.assertEqual(request(path + "/" + "0" * 64 + "/png/" + self.png_id)[0], 409)
            self.assertEqual(request("/v1/items/book/visuals/" + "b" * 64)[0], 409)
            service.visual_slot.acquire()
            try:
                self.assertEqual(request(path)[0], 429)
            finally:
                service.visual_slot.release()
        finally:
            service.shutdown()
            service.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
