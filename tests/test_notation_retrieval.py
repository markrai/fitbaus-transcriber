import hashlib
import http.client
import json
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from transcriber.audiobookshelf import SourceConfig, SourceError
from transcriber.config import Config
from transcriber.contract import AudioIdentity
from transcriber.jobs import JobStore, QueueError
from transcriber.runner import JobRunner
from transcriber.server import Service
from transcriber.notation_retrieval import CACHE_SECONDS, NotationRetrieval
from transcriber.visual_delivery import DeliveryError
import test_notation_delivery


class NotationRetrievalTests(unittest.TestCase):
    def setUp(self):
        fixture = test_notation_delivery.NotationDeliveryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.source = fixture.fixture.source
        self.store = fixture.fixture.store
        self.config = fixture.fixture.config
        self.manifest = fixture.fixture.manifest
        self.key = fixture.stage()["candidate_id"]
        self.png = fixture.value["pngs"][0]["png_sha256"]
        self.source.manifest = Mock(side_effect=self.authorize)
        self.now = 0
        self.retrieval = NotationRetrieval(clock=lambda: self.now)

    def authorize(self, item, token):
        if token not in ("reader", "token"):
            raise SourceError("forbidden")
        if item != "book":
            raise SourceError("not_found")
        return self.manifest

    def retrieve(self, window=0, **kwargs):
        return self.retrieval.retrieve(self.store, self.source, self.config,
                                       kwargs.pop("token", "reader"), "book",
                                       kwargs.pop("revision", "a" * 64),
                                       window_start=window, **kwargs)

    def test_window_manifest_and_scoped_image(self):
        result = self.retrieve()
        self.assertTrue(result["available"])
        self.assertEqual(result["schema"], "fitbaus.notation-window/v1")
        self.assertEqual(result["candidate_id"], self.key)
        self.assertEqual(result["annotations"][0]["spans"], self.fixture.value["annotations"][0]["spans"])
        self.assertNotIn("payload_base64", json.dumps(result))
        self.assertNotIn("latex", result["annotations"][0])
        self.assertEqual(hashlib.sha256(self.retrieve(candidate_id=self.key, image_id=self.png)).hexdigest(), self.png)
        empty = self.retrieve(300000)
        self.assertFalse(empty["available"])
        self.assertEqual(empty["state"], "staged_preview")
        self.assertEqual(empty["images"], [])
        self.assertEqual(empty["window_end_ms"], 301000)
        with self.assertRaisesRegex(QueueError, "notation_not_found"):
            self.retrieve(300000, candidate_id=self.key, image_id=self.png)
        with self.assertRaisesRegex(QueueError, "notation_not_found"):
            self.retrieve(1)

    def test_access_and_revision_even_on_cached_snapshot(self):
        self.retrieve()
        with self.assertRaises(SourceError):
            self.retrieve(token="denied", candidate_id=self.key, image_id=self.png)
        with self.assertRaisesRegex(SourceError, "unauthorized"):
            self.retrieve(guard=lambda: False)
        self.manifest.identity = AudioIdentity("home", "book", "b" * 64)
        with self.assertRaisesRegex(SourceError, "stale_revision"):
            self.retrieve()
        self.assertEqual(self.retrieve(revision="b" * 64)["state"], "unavailable")

    def test_candidate_change_and_reimport(self):
        self.retrieve()
        self.fixture.value["policy"]["renderer"]["lock_sha256"] = "d" * 64
        new = self.fixture.stage()["candidate_id"]
        with self.assertRaisesRegex(QueueError, "notation_candidate_changed"):
            self.retrieve(candidate_id=self.key, image_id=self.png)
        self.assertEqual(self.retrieve()["candidate_id"], new)
        self.fixture.fixture.publish()
        self.assertEqual(self.retrieve()["state"], "unavailable")

    def test_replacement_during_reauthorization_is_rejected(self):
        self.retrieve()
        calls = 0
        def replace(item, token):
            nonlocal calls
            calls += 1
            if calls == 2:
                self.fixture.fixture.publish()
            return self.manifest
        self.source.manifest.side_effect = replace
        with self.assertRaisesRegex(QueueError, "notation_candidate_changed"):
            self.retrieve(candidate_id=self.key, image_id=self.png)

    def test_corrupt_transcript_after_cache_expiry_and_manifest_budget(self):
        self.retrieve()
        with patch("transcriber.notation_retrieval.MAX_MANIFEST_BYTES", 1):
            with self.assertRaises(DeliveryError):
                self.retrieve()
        self.now += CACHE_SECONDS
        with self.store.transaction() as db:
            db.execute("DELETE FROM windows WHERE start_ms=300000")
        with self.assertRaises(DeliveryError):
            self.retrieve()

    def test_actual_http_dual_auth_and_png_headers(self):
        root = Path(self.fixture.fixture.temp.name)
        operator = "a" * 64
        limits = Config(operator, "127.0.0.1", 8765, root,
                        SourceConfig("home", "http://localhost:13378"))
        runner = JobRunner(JobStore(root / "queue", limits.queue), self.source,
                           SimpleNamespace(config=self.config), root)
        service = Service(("127.0.0.1", 0), limits, runner, lambda: False)
        service.source = self.source
        service.background.store = self.store
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        def request(path, device=operator, user="reader"):
            headers = {}
            if device is not None:
                headers["Authorization"] = "Bearer " + device
            if user is not None:
                headers["X-Audiobookshelf-Token"] = user
            conn = http.client.HTTPConnection("127.0.0.1", service.server_port, timeout=5)
            try:
                conn.request("GET", path, headers=headers)
                response = conn.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                conn.close()
        path = "/v1/items/book/notation/" + "a" * 64 + "/0"
        image = path + "/" + self.key + "/png/" + self.png
        try:
            self.assertTrue(json.loads(request("/v1/capabilities")[2])["notation_preview_api"])
            self.assertEqual(request(path, device=None)[0], 401)
            self.assertEqual(request(image, user=None)[0], 401)
            self.assertEqual(request(image, user="denied")[0], 403)
            status, headers, body = request(path)
            self.assertEqual(status, 200)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertTrue(json.loads(body)["available"])
            _, paired = service.pairing.redeem(service.pairing.issue())
            status, headers, body = request(image, device=paired["token"])
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"], "image/png")
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(int(headers["Content-Length"]), len(body))
            self.assertEqual(hashlib.sha256(body).hexdigest(), self.png)
            service.pairing.revoke_all()
            self.assertEqual(request(image, device=paired["token"])[0], 401)
            self.assertEqual(request(path.replace("/0", "/300000") + "/" + self.key + "/png/" + self.png)[0], 404)
            self.assertEqual(request(path + "/" + "0" * 64 + "/png/" + self.png)[0], 409)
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
