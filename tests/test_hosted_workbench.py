from dataclasses import replace
import http.client
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from transcriber.audiobookshelf import SourceError, SourceConfig
from transcriber.config import Config
from transcriber.background import HEAVY_MODEL, heavy_profile
from transcriber.contract import AudioIdentity, TranscriptWindow
from transcriber.server import Service
from transcriber.workbench.coordinator import Library
from transcriber.workbench.hosted import LOGIN_LIMIT
from transcriber.workbench.direct import DirectTranscriberServer
from transcriber.workbench.coordinator import WorkbenchError
from transcriber.visual_delivery import canonical
import test_visual_delivery
import test_notation_delivery


API_TOKEN = "a" * 64
WORKBENCH_TOKEN = "b" * 64
ORIGIN = "https://transcriber.example.test"
HOST = "transcriber.example.test"
SOURCE = "https://library.example.test"
LOGIN = {"token": WORKBENCH_TOKEN, "username": "reader", "password": "fixture-password"}


def environment(path, **extra):
    return {
        "TRANSCRIBER_TOKEN": API_TOKEN,
        "TRANSCRIBER_DATA_DIR": str(path),
        "AUDIOBOOKSHELF_URL": SOURCE,
        "AUDIOBOOKSHELF_SOURCE_ID": "fixture",
        "TRANSCRIBER_WORKBENCH_ORIGIN": ORIGIN,
        "TRANSCRIBER_WORKBENCH_TOKEN": WORKBENCH_TOKEN,
        **extra,
    }


class HostedConfigurationTests(unittest.TestCase):
    def test_default_disabled_and_valid_opt_in(self):
        self.assertIsNone(Config.from_env({"TRANSCRIBER_TOKEN": API_TOKEN}).workbench)
        config = Config.from_env(environment("/data")).workbench
        self.assertTrue(config.secure)
        self.assertFalse(config.direct_publication)
        direct = Config.from_env(environment("/data", TRANSCRIBER_WORKBENCH_DIRECT_PUBLICATION="true"))
        self.assertTrue(direct.workbench.direct_publication)
        with self.assertRaises(ValueError):
            Config.from_env({"TRANSCRIBER_TOKEN": API_TOKEN, "TRANSCRIBER_WORKBENCH_DIRECT_PUBLICATION": "true"})
        self.assertEqual((config.origin, config.host, config.peer), (ORIGIN, HOST, "127.0.0.1"))
        self.assertNotIn(WORKBENCH_TOKEN, repr(config))
        local = Config.from_env(environment("/data", TRANSCRIBER_WORKBENCH_ORIGIN="http://127.0.0.1:8765"))
        self.assertFalse(local.workbench.secure)

    def test_invalid_configuration(self):
        for extra in (
            {"TRANSCRIBER_WORKBENCH_ORIGIN": ""},
            {"TRANSCRIBER_WORKBENCH_TOKEN": API_TOKEN},
            {"TRANSCRIBER_WORKBENCH_TOKEN": "short"},
            {"TRANSCRIBER_WORKBENCH_ORIGIN": "http://transcriber.example.test"},
            {"TRANSCRIBER_WORKBENCH_ORIGIN": ORIGIN + "/"},
            {"TRANSCRIBER_WORKBENCH_ORIGIN": ORIGIN + ":443"},
            {"TRANSCRIBER_WORKBENCH_PEER": "0.0.0.0"},
            {"TRANSCRIBER_WORKBENCH_PEER": "127.0.0.0/24"},
            {"AUDIOBOOKSHELF_URL": "", "AUDIOBOOKSHELF_SOURCE_ID": ""},
            {"AUDIOBOOKSHELF_URL": "http://library.example.test"},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                Config.from_env(environment("/data", **extra))
        config = Config.from_env(environment("/data", AUDIOBOOKSHELF_URL="http://library.example.test",
                                             TRANSCRIBER_WORKBENCH_ALLOW_HTTP_SOURCE="true"))
        self.assertIsNotNone(config.workbench)

    def test_catalog_pagination_bound(self):
        library = Library(SOURCE, "fixture", "source-token")
        libraries = {"libraries": [{"mediaType": "book", "id": "books"}]}
        page = {"results": [{"id": f"book-{i}", "media": {"numTracks": 1}} for i in range(100)],
                "total": 200}
        for bounds in ({"max_pages": 1}, {"max_books": 99}):
            with patch.object(library, "get_json", side_effect=[libraries, page]):
                with self.assertRaises(SourceError):
                    library.books(**bounds)


class HostedHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Config.from_env(environment(Path(self.temp.name)))
        self.library = Mock()
        self.library.source.check_access.return_value = 1
        self.library.authorized.side_effect = lambda action: action("source-token")
        self.library.books.return_value = [{"id": "book", "title": "Example", "author": "Author",
                                            "duration": 60, "ebook_format": "epub"}]
        self.library.cover.return_value = ("image/png", b"fixture-cover")
        self.library.companions.return_value = [SimpleNamespace(public=lambda: {
            "file_id": "epub", "filename": "example.epub", "format": "epub", "size": 42, "role": "primary"})]
        patcher = patch("transcriber.workbench.hosted.Library.login", return_value=self.library)
        self.login_mock = patcher.start()
        self.addCleanup(patcher.stop)
        self.server = Service(("127.0.0.1", 0), self.config, model_available=lambda: False)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None, cookie=None, headers=None):
        values = {"Host": HOST}
        if body is not None:
            values.update({"Content-Type": "application/json", "Origin": ORIGIN})
            body = json.dumps(body)
        if cookie is not None:
            values["Cookie"] = cookie
        values.update(headers or {})
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request(method, path, body, values)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def login(self):
        status, headers, raw = self.request("POST", "/workbench/login", LOGIN)
        self.assertEqual(status, 200, raw)
        self.assertEqual(json.loads(raw), {"authenticated": True})
        value = headers["Set-Cookie"]
        for attribute in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/workbench/", "Max-Age=3600"):
            self.assertIn(attribute, value)
        self.assertNotIn(WORKBENCH_TOKEN, value)
        self.assertNotIn("fixture-password", raw.decode())
        return value.split(";", 1)[0]

    def test_disabled_mode_and_existing_api(self):
        self.server.workbench = None
        self.assertEqual(self.request("GET", "/workbench/")[0], 404)
        self.assertEqual(self.request("POST", "/workbench/login", LOGIN)[0], 404)
        self.assertEqual(self.request("GET", "/healthz")[0], 200)
        self.assertEqual(self.request("GET", "/v1/capabilities",
                                      headers={"Authorization": "Bearer " + API_TOKEN})[0], 200)

    def test_login_security_and_separate_api_authorization(self):
        self.assertEqual(self.request("GET", "/workbench/")[1]["Location"], "/workbench/login")
        status, headers, raw = self.request("GET", "/workbench/login")
        self.assertEqual(status, 200)
        self.assertIn(b'Audiobookshelf password', raw)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(self.request("GET", "/workbench/api/books",
                                      headers={"Authorization": "Bearer " + API_TOKEN})[0], 401)
        self.assertEqual(self.request("POST", "/workbench/login", LOGIN,
                                      headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.request("POST", "/workbench/login", LOGIN,
                                      headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.request("POST", "/workbench/login", {**LOGIN, "token": API_TOKEN})[0], 401)
        self.assertEqual(self.request("POST", "/workbench/login", {**LOGIN, "source_url": SOURCE})[0], 400)
        self.login_mock.assert_not_called()
        cookie = self.login()
        self.login_mock.assert_called_once_with(SOURCE, "fixture", "reader", "fixture-password")
        self.library.source.check_access.assert_called_once_with("source-token")
        status, _, page = self.request("GET", "/workbench/", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'id="books"', page)
        self.assertNotIn(b'{{transcriber_panel}}', page)
        self.assertNotIn(b'id="narrator-panel"', page)
        self.assertNotIn(b'/narrator.js', page)
        self.assertNotIn(b'/workbench.js', page)
        for path in ("/workbench/narrator", "/workbench/narrator.js", "/workbench/workbench.js",
                     "/workbench/narrator-index.mjs", "/workbench/api/narrator/status"):
            self.assertEqual(self.request("GET", path, cookie=cookie)[0], 404)
        self.assertEqual(self.request("GET", "/v1/capabilities", cookie=cookie)[0], 401)
        self.assertEqual(self.request("GET", "/v1/capabilities",
                                      headers={"Authorization": "Bearer " + WORKBENCH_TOKEN})[0], 401)

    def test_trusted_peer_is_not_a_forwarded_header(self):
        hosted = self.server.workbench
        hosted.config = replace(hosted.config, peer="192.0.2.1")
        self.assertEqual(self.request("GET", "/workbench/login",
                         headers={"X-Forwarded-For": "192.0.2.1", "X-Forwarded-Proto": "https"})[0], 403)

    def test_catalog_and_item_authorization(self):
        cookie = self.login()
        cover = "/workbench/api/cover/book"
        self.assertEqual(self.request("GET", cover, cookie=cookie)[0], 404)
        self.library.cover.assert_not_called()
        status, _, raw = self.request("GET", "/workbench/api/books", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), self.library.books.return_value)
        self.assertEqual(self.library.books.call_args.kwargs["max_pages"], 100)
        self.assertEqual(self.request("GET", "/workbench/api/cover/unknown", cookie=cookie)[0], 404)
        status, headers, raw = self.request("GET", cover, cookie=cookie)
        self.assertEqual((status, headers["Content-Type"], raw), (200, "image/png", b"fixture-cover"))
        status, _, raw = self.request("GET", "/workbench/api/companions/book", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["files"][0]["file_id"], "epub")
        self.library.cover.side_effect = SourceError("forbidden")
        self.assertEqual(self.request("GET", cover, cookie=cookie)[0], 403)
        self.library.cover.side_effect = None
        self.library.cover.return_value = ("image/svg+xml", b"<svg/>")
        self.assertEqual(self.request("GET", cover, cookie=cookie)[0], 502)
        self.library.books.return_value = []
        self.assertEqual(self.request("GET", "/workbench/api/books", cookie=cookie)[0], 200)
        self.assertEqual(self.request("GET", cover, cookie=cookie)[0], 404)

    def test_write_routes_not_exposed_and_busy_admission(self):
        cookie = self.login()
        for path in ("/api/start", "/api/review/list", "/api/review/stage", "/api/epub-enrichment"):
            self.assertEqual(self.request("POST", "/workbench" + path, {}, cookie=cookie)[0], 404)
        self.assertEqual(self.request("DELETE", "/workbench/api/books", cookie=cookie)[0], 405)
        slots = self.server.workbench.slots
        slots.acquire()
        slots.acquire()
        try:
            self.assertEqual(self.request("GET", "/workbench/api/books", cookie=cookie)[0], 429)
            self.assertEqual(self.request("GET", "/healthz")[0], 200)
        finally:
            slots.release()
            slots.release()

    def test_session_replacement_expiry_and_logout(self):
        first = self.login()
        second = self.login()
        self.assertNotEqual(first, second)
        self.assertEqual(self.request("GET", "/workbench/api/books", cookie=first)[0], 401)
        self.assertEqual(self.request("GET", "/workbench/api/books",
                                      cookie=second + "; " + second)[0], 401)
        self.assertEqual(self.request("POST", "/workbench/logout", {}, cookie=second,
                                      headers={"Origin": "https://evil.example"})[0], 403)
        self.server.workbench.session.expires = time.monotonic() - 1
        self.assertEqual(self.request("GET", "/workbench/api/books", cookie=second)[0], 401)
        self.assertIsNone(self.server.workbench.session)
        third = self.login()
        status, headers, _ = self.request("POST", "/workbench/logout", {}, cookie=third)
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        self.assertEqual(self.request("GET", "/workbench/api/books", cookie=third)[0], 401)
        self.assertIsNone(self.server.workbench.session)

    def test_source_login_denial_and_rate_limit(self):
        self.login_mock.side_effect = SourceError("login_rejected")
        for _ in range(LOGIN_LIMIT):
            status, headers, raw = self.request("POST", "/workbench/login", LOGIN)
            self.assertEqual(status, 401)
            self.assertNotIn("Set-Cookie", headers)
            self.assertNotIn(b"fixture-password", raw)
        self.assertEqual(self.request("POST", "/workbench/login", LOGIN)[0], 429)
        self.assertEqual(self.login_mock.call_count, LOGIN_LIMIT)
        self.assertIsNone(self.server.workbench.session)


    def test_hosted_jobs_use_real_background_store_and_session_guard(self):
        cookie = self.login()
        path = "/workbench/api/jobs/book"
        identity = AudioIdentity("fixture", "book", "c" * 64)
        manifest = SimpleNamespace(identity=identity, duration_ms=1000)
        background = self.server.background
        background.defer_until = time.monotonic() + 3600
        self.assertEqual(self.request("GET", path, cookie=cookie)[0], 404)
        self.assertEqual(self.request("GET", "/workbench/api/books", cookie=cookie)[0], 200)
        with patch.object(background.runner.source, "manifest", return_value=manifest) as source, \
                patch.object(background, "check_model", return_value=None):
            status, _, raw = self.request("GET", path, cookie=cookie)
            self.assertEqual(status, 200, raw)
            self.assertEqual([model["id"] for model in json.loads(raw)["models"]], ["tiny", "base", "small"])
            self.assertEqual(json.loads(raw)["window_ms"], 300000)
            body = {"action": "start", "model": "tiny", "audio_revision": identity.audio_revision}
            self.assertEqual(self.request("POST", path, body, cookie=cookie,
                                          headers={"Origin": "https://evil.example"})[0], 403)
            self.assertEqual(self.request("POST", path, {**body, "audio_revision": "d" * 64}, cookie=cookie)[0], 409)
            self.assertEqual(self.request("POST", path, {**body, "model": "large-v3"}, cookie=cookie)[0], 400)
            status, _, raw = self.request("POST", path, body, cookie=cookie)
            self.assertEqual(status, 200, raw)
            job_id = json.loads(raw)["job_id"]
            self.assertEqual(background.store.get(job_id).identity, identity)
            self.assertEqual(background.pending[job_id][:2], ("source-token", None))
            guard = background.guards[job_id]
            self.assertTrue(guard())
            self.assertEqual(self.request("POST", path, body, cookie=cookie)[0], 200)
            self.assertIs(background.guards[job_id], guard)
            action = {"action": "pause", "job_id": job_id, "audio_revision": identity.audio_revision}
            self.assertEqual(self.request("POST", path, action, cookie=cookie)[0], 200)
            self.assertEqual(background.store.get(job_id).state, "paused")
            self.assertEqual(self.request("POST", path, {**action, "action": "resume"}, cookie=cookie)[0], 200)
            current_guard = background.guards[job_id]
            self.assertEqual(self.request("POST", "/workbench/logout", {}, cookie=cookie)[0], 200)
            self.assertFalse(current_guard())
            self.assertFalse(background.status(background.store.get(job_id))["authorization_active"])
            self.assertEqual(self.request("POST", path, action, cookie=cookie)[0], 401)
            cookie = self.login()
            self.assertEqual(self.request("GET", "/workbench/api/books", cookie=cookie)[0], 200)
            self.assertEqual(self.request("POST", path, {**action, "action": "resume"}, cookie=cookie)[0], 200)
            self.assertTrue(background.guards[job_id]())
            self.assertIsNot(background.guards[job_id], current_guard)
            self.assertEqual(self.request("POST", path, {**action, "action": "cancel"}, cookie=cookie)[0], 200)
            self.assertEqual(background.store.get(job_id).state, "cancelled")
            self.assertNotIn(job_id, background.pending)
            source.assert_called_with("book", "source-token")
            self.assertNotIn(b"source-token", background.store.path.read_bytes())

    def test_superior_transcript_and_source_denial(self):
        cookie = self.login()
        self.assertEqual(self.request("GET", "/workbench/api/books", cookie=cookie)[0], 200)
        path = "/workbench/api/jobs/book"
        identity = AudioIdentity("fixture", "book", "c" * 64)
        manifest = SimpleNamespace(identity=identity, duration_ms=1000)
        background = self.server.background
        parent = background.store.submit(identity, HEAVY_MODEL, heavy_profile(background.config), 1000)
        parent = background.store.checkpoint(parent, TranscriptWindow(identity, 0, 1000, ()))
        body = {"action": "start", "model": "tiny", "audio_revision": identity.audio_revision}
        with patch.object(background.runner.source, "manifest", return_value=manifest), \
                patch.object(background, "check_model", return_value=None):
            status, _, raw = self.request("GET", path, cookie=cookie)
            self.assertEqual(status, 200, raw)
            data = json.loads(raw)
            self.assertEqual(data["superior_transcript"]["job_id"], parent.id)
            self.assertTrue(all(not model["available"] for model in data["models"]))
            self.assertEqual(self.request("POST", path, body, cookie=cookie)[0], 409)
            self.assertEqual(self.request("POST", path, {
                "action": "cancel", "job_id": parent.id, "audio_revision": identity.audio_revision
            }, cookie=cookie)[0], 409)
        with patch.object(background.runner.source, "manifest", side_effect=SourceError("forbidden")):
            self.assertEqual(self.request("GET", path, cookie=cookie)[0], 403)
            self.assertEqual(self.request("POST", path, body, cookie=cookie)[0], 403)


    def test_direct_publication_requires_explicit_enable_and_operator(self):
        path = "/workbench/api/publish/configuration"
        operator = {"Authorization": "Bearer " + API_TOKEN}
        self.assertEqual(self.request("GET", path, headers=operator)[0], 404)
        hosted = self.server.workbench
        hosted.config = replace(hosted.config, direct_publication=True)
        self.assertEqual(self.request("GET", path)[0], 401)
        self.assertEqual(self.request("GET", path, headers={"Authorization": "Bearer " + WORKBENCH_TOKEN})[0], 401)
        cookie = self.login()
        self.assertEqual(self.request("GET", path, cookie=cookie)[0], 401)
        self.assertEqual(self.request("GET", path, cookie=cookie, headers=operator)[0], 401)
        self.assertEqual(self.request("GET", path, headers={**operator, "Origin": ORIGIN})[0], 401)
        self.assertEqual(self.request("GET", path, headers={**operator, "Host": "wrong.example"})[0], 403)
        self.assertEqual(self.request("GET", path, headers=operator)[0], 200)
        self.assertEqual(self.request("POST", "/workbench/api/publish/transcript", {},
                                      headers=operator)[0], 401)

    def test_direct_publication_retries_and_conflicts_preserve_data(self):
        hosted = self.server.workbench
        origin = f"http://127.0.0.1:{self.server.server_port}"
        hosted.config = replace(hosted.config, direct_publication=True, secure=False,
                                origin=origin, host=origin.removeprefix("http://"))
        self.server.config = replace(self.server.config, source=SourceConfig("home", SOURCE))
        client = DirectTranscriberServer(origin, API_TOKEN)
        self.assertEqual(client.configuration()["source_id"], "home")
        with self.assertRaises(ValueError):
            DirectTranscriberServer("http://transcriber.example.test", API_TOKEN)
        for kind, fixture_class in (("visuals", test_visual_delivery.VisualDeliveryTests),
                                    ("notation", test_notation_delivery.NotationDeliveryTests)):
            fixture = fixture_class()
            fixture.setUp()
            self.addCleanup(fixture.doCleanups)
            bundle = fixture.fixture.bundle
            store = self.server.background.store
            with patch.object(self.server.source, "manifest", return_value=fixture.fixture.manifest), \
                    patch.object(self.server.source, "verify_epub", return_value=None):
                parent = client.publish("source-token", bundle)
                raw = canonical(fixture.value)
                digest = hashlib.sha256(raw).hexdigest()
                stage = client.stage_visuals if kind == "visuals" else client.stage_notation
                args = ("source-token", digest, raw, fixture.value["identity"], fixture.value["summary"]["candidate_count"])
                self.assertFalse(stage(*args)["reused"])
                self.assertEqual(client.publish("source-token", bundle), parent)
                self.assertTrue(stage(*args)["reused"])
                changed = json.loads(json.dumps(bundle))
                changed["windows"][0]["cues"][0]["text"] += " changed"
                with self.assertRaisesRegex(WorkbenchError, "conflict"):
                    client.publish("source-token", changed)
                altered = json.loads(raw)
                if kind == "visuals":
                    altered["source_artifact_id"] = "e" * 64
                else:
                    altered["policy"]["renderer"]["worker_sha256"] = "e" * 64
                with self.assertRaisesRegex(WorkbenchError, "conflict"):
                    client.request(kind, canonical(altered), "source-token")
                self.assertTrue(stage(*args)["reused"])
                with store.transaction() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM books").fetchone()[0], 1)
                    db.execute("DELETE FROM books WHERE id=?", (parent["job_id"],))

    def test_direct_narrator_source_requires_operator_and_valid_transfer(self):
        hosted = self.server.workbench
        origin = f"http://127.0.0.1:{self.server.server_port}"
        hosted.config = replace(hosted.config, direct_publication=True, secure=False,
                                origin=origin, host=origin.removeprefix("http://"))
        client = DirectTranscriberServer(origin, API_TOKEN)
        binding = {"binding_sha256": "a" * 64}
        payload = canonical({"binding": binding, "candidate": {}})
        response = {"state": "published", "binding_sha256": binding["binding_sha256"]}
        with patch("transcriber.narrator_source_publication.register", return_value=response) as register:
            self.assertEqual(client.register_narrator_source("source-token", payload, binding), response)
            register.assert_called_once_with(self.server.config.data_dir, self.server.source,
                                             "source-token", payload, binding["binding_sha256"])
            hosted.config = replace(hosted.config, direct_publication=False)
            with self.assertRaises(WorkbenchError):
                client.register_narrator_source("source-token", payload, binding)
            register.assert_called_once()

    def test_direct_publication_rejects_bad_transfer_before_import(self):
        hosted = self.server.workbench
        hosted.config = replace(hosted.config, direct_publication=True)
        path = "/workbench/api/publish/transcript"
        headers = {"Host": HOST, "Authorization": "Bearer " + API_TOKEN,
                   "Content-Type": "application/octet-stream", "X-Audiobookshelf-Token": "source-token",
                   "X-FitBaus-Payload-SHA256": "0" * 64}
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            with patch("transcriber.workbench.publication.import_heavy") as importer:
                connection.request("POST", path, b"{}", headers)
                response = connection.getresponse()
                self.assertEqual(response.status, 400)
                response.read()
                importer.assert_not_called()
        finally:
            connection.close()
