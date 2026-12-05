from dataclasses import replace
import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from transcriber.audiobookshelf import SourceError
from transcriber.config import Config
from transcriber.server import Service
from transcriber.workbench.coordinator import Library
from transcriber.workbench.hosted import LOGIN_LIMIT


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
        self.assertEqual(self.request("GET", "/workbench/", cookie=cookie)[0], 200)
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
