import argparse
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from transcriber.audiobookshelf import SourceError
from transcriber.workbench.abs_auth import LocalAuthError, LocalLibrary, validated_credentials
from transcriber.workbench.remembered_auth import RememberedLogin, CredentialStorageError
from transcriber.workbench.server import Handler, LocalWorkbench, WorkbenchHTTPServer, load_static_assets


def args(**overrides):
    return argparse.Namespace(**({"abs_url": "http://example.test", "ssh_host": "server",
                                 "remote_dir": "/srv/compose", "server_url": None} | overrides))


def credentials(**overrides):
    return {"method": "password", "username": "reader", "password": "fixture-password",
            "allow_insecure": True} | overrides


class LocalAuthTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows DPAPI required")
    def test_real_windows_protection_round_trip_and_scope(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"LOCALAPPDATA": directory}):
            storage = RememberedLogin(args())
            self.assertIsNone(storage.load())
            storage.save(credentials())
            self.assertTrue(storage.exists())
            self.assertNotIn(b"fixture-password", storage.path.read_bytes())
            self.assertEqual(RememberedLogin(args()).load(), credentials())
            other = RememberedLogin(args(abs_url="http://other.test"))
            self.assertIsNone(other.load())
            other.path.write_bytes(storage.path.read_bytes())
            with self.assertRaises(CredentialStorageError):
                other.load()
            storage.forget()
            self.assertIsNone(storage.load())

    def test_remember_checkbox_is_rendered_and_not_prechecked(self):
        from html.parser import HTMLParser

        class Inputs(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if tag == "input":
                    attrs = dict(attrs)
                    if attrs.get("id") == "local-remember":
                        self.remember = attrs

        for route in ("/", "/narrator"):
            parser = Inputs()
            parser.feed(load_static_assets()[route][1].decode("utf-8"))
            self.assertEqual(parser.remember["type"], "checkbox")
            self.assertNotIn("checked", parser.remember)


    def test_source_transport_recovers_independently_of_local_cuda(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            local = LocalWorkbench(args(), Path(directory))
            library = LocalLibrary("http://example.test", "local", "fixture-token")
            transport = Mock()
            transport.configuration.side_effect = [OSError("offline"), {"source_id": "home"}]
            instance = SimpleNamespace(server=None, library=library, source_transport=transport,
                                       source_connect_after=0)
            self.assertIsNone(local.source_connection(instance, 100))
            self.assertIsNone(local.source_connection(instance, 101))
            connected, destination = local.source_connection(instance, 160)
            self.assertIs(destination, transport)
            self.assertEqual(connected.source.config.source_id, "home")
            self.assertEqual(library.source.config.source_id, "local")
            self.assertEqual(connected.authorized(lambda token: token), "fixture-token")
            self.assertEqual(transport.configuration.call_count, 2)

    def test_credentials_fail_closed(self):
        for value in (credentials(allow_insecure=False), credentials(allow_insecure=1),
                      credentials(source_url="http://other.test"), credentials(password=""),
                      credentials(operator_token="a" * 64), credentials(method="token")):
            with self.subTest(value=value), self.assertRaises(LocalAuthError):
                validated_credentials(value, False, True)
        self.assertEqual(validated_credentials(credentials(), False, True), credentials())

    def test_remember_login_requires_explicit_opt_in_and_forgets_on_logout(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch("transcriber.workbench.server.require_ffmpeg"), \
                patch("transcriber.workbench.server.TranscriberServer") as destination, \
                patch("transcriber.workbench.server.LocalLibrary.login") as login:
            destination.return_value.configuration.return_value = {"source_id": "home", "profile": "fixture:auto"}
            library = LocalLibrary("http://example.test", "home", "fixture-token", "fixture-refresh")
            login.return_value = library
            local = LocalWorkbench(args(), Path(directory))
            storage = Mock()
            storage.available = True
            local.remembered_login = storage
            with patch.object(library.source, "check_access"), patch.object(library.source, "logout_session"):
                with self.assertRaises(LocalAuthError):
                    local.login(credentials(remember="yes"))
                storage.save.assert_not_called()
                local.login(credentials(remember=True))
                storage.save.assert_called_once_with({"method":"session","token":"fixture-token",
                                                       "refresh":"fixture-refresh","allow_insecure":True})
                local.logout()
                storage.forget.assert_called_once()
                storage.reset_mock()
                storage.load.return_value = credentials()
                local.restore_login()
                self.assertEqual(local.status()["auth"]["state"], "connected")
                storage.save.assert_called_once_with({"method":"session","token":"fixture-token",
                                                       "refresh":"fixture-refresh","allow_insecure":True})
                local.logout()
                storage.reset_mock()
                local.login(credentials())
                storage.forget.assert_called_once()
                storage.save.assert_not_called()

    def test_restore_names_local_network_permission_only_for_no_route_failures(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch("transcriber.workbench.server.require_ffmpeg"), \
                patch("transcriber.workbench.server.TranscriberServer"), \
                patch("transcriber.workbench.server.LocalLibrary.login") as login:
            local = LocalWorkbench(args(), Path(directory))
            storage = Mock(available=True)
            storage.load.return_value = credentials()
            local.remembered_login = storage
            for no_route, expected in ((True, "Privacy & Security > Local Network"),
                                       (False, "Check its configured address")):
                failure = SourceError("login_unavailable")
                failure.local_network = no_route
                login.side_effect = failure
                local.restore_login()
                notice = local.status()["auth"]["remember_notice"]
                self.assertIn(expected, notice)
                self.assertEqual("Local Network" in notice, no_route)
                storage.forget.assert_not_called()

    def test_first_connection_saves_only_address_and_restores_scope(self):
        from transcriber.workbench import connection_settings
        with tempfile.TemporaryDirectory() as directory, \
                patch("transcriber.workbench.server.LocalLibrary.login") as login, \
                patch("transcriber.audiobookshelf.Audiobookshelf.check_access"), \
                patch("transcriber.workbench.server.RememberedLogin") as storage_type:
            root = Path(directory)
            storage = Mock(available=True)
            storage.exists.return_value = False
            storage_type.return_value = storage
            local = LocalWorkbench(args(abs_url=None, ssh_host=None, remote_dir=None), root)
            self.assertEqual(local.status()["auth"]["state"], "unconfigured")
            url = "http://example.test:13378"
            library = LocalLibrary(url, "local", "access", "refresh")
            login.return_value = library
            with self.assertRaises(LocalAuthError):
                local.login(credentials(abs_url=url, allow_insecure=False))
            login.assert_not_called()
            self.assertFalse((root / connection_settings.NAME).exists())
            local.login(credentials(abs_url=url, remember=True))
            self.assertEqual(local.status()["auth"]["abs_url"], url)
            self.assertEqual(json.loads((root / connection_settings.NAME).read_text()), {"abs_url": url})
            storage.save.assert_called_once_with({"method": "session", "token": "access", "refresh": "refresh", "allow_insecure": True})
            restored = LocalWorkbench(args(abs_url=None, ssh_host=None, remote_dir=None), root)
            self.assertEqual(restored.args.abs_url, url)
            self.assertEqual(storage_type.call_args.args[0].abs_url, url)
            pinned = LocalWorkbench(args(abs_url="https://explicit.test"), root)
            self.assertEqual(pinned.args.abs_url, "https://explicit.test")
            with self.assertRaises(LocalAuthError):
                pinned.login(credentials(abs_url="https://other.test"))

    def test_failed_connection_does_not_bind_new_url(self):
        from transcriber.workbench import connection_settings
        with tempfile.TemporaryDirectory() as directory, \
                patch("transcriber.workbench.server.LocalLibrary.login", side_effect=SourceError("login_rejected")):
            root = Path(directory)
            local = LocalWorkbench(args(abs_url=None), root)
            for url in ("http://user:secret@example.test", "file:///etc/passwd", "http://example.test:13378"):
                with self.assertRaises(LocalAuthError):
                    local.login(credentials(abs_url=url))
                self.assertIsNone(local.args.abs_url)
                self.assertFalse((root / connection_settings.NAME).exists())

    def test_terminal_authentication_failure_marks_local_session_expired(self):
        library = LocalLibrary("https://example.test", "home", "fixture-token")

        def unauthorized(token):
            raise SourceError("unauthorized")

        with self.assertRaises(SourceError):
            library.authorized(unauthorized)
        self.assertTrue(library.expired.is_set())

    def test_loopback_login_logout_and_narrator_independence(self):
        with tempfile.TemporaryDirectory() as directory, WorkbenchHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.host = f"127.0.0.1:{server.server_port}"
            with patch("transcriber.workbench.server.sys.platform", "linux"):
                server.workbench = local = LocalWorkbench(args(), Path(directory))
            local.remembered_login = Mock(available=False)
            local.remembered_login.exists.return_value = False
            server.static_assets = load_static_assets()
            origin = "http://" + server.host
            thread = threading.Thread(target=server.serve_forever)
            thread.start()

            def request(path, value=None, headers=None):
                supplied = {"Origin": origin, "Content-Type": "application/json"}
                supplied.update(headers or {})
                req = Request(origin + path, data=None if value is None else json.dumps(value).encode(),
                              headers=supplied)
                try:
                    with urlopen(req, timeout=5) as response:
                        return response.status, json.load(response)
                except HTTPError as error:
                    with error:
                        return error.code, json.load(error)

            try:
                with patch("transcriber.workbench.server.require_ffmpeg") as ffmpeg, \
                        patch("transcriber.workbench.server.TranscriberServer") as destination, \
                        patch("transcriber.workbench.server.LocalLibrary.login") as login:
                    destination.return_value.configuration.return_value = {"source_id": "home", "profile": "fixture:auto"}
                    library = LocalLibrary("http://example.test", "local", "fixture-token")
                    login.return_value = library
                    with patch.object(library.source, "check_access"), patch.object(library, "books", return_value=[]):
                        self.assertEqual(request("/api/status")[1]["auth"]["state"], "signed_out")
                        self.assertEqual(request("/api/books")[0], 401)
                        self.assertEqual(request("/api/start", {"ids": ["book"]})[0], 401)
                        self.assertEqual(request("/api/review/list", {})[0], 401)
                        self.assertEqual(request("/api/narrator/status")[0], 200)
                        self.assertEqual(request("/api/auth/login", credentials(), {"Origin": "http://other.test"})[0], 403)
                        self.assertEqual(request("/api/auth/login", credentials(allow_insecure=False))[0], 400)
                        ffmpeg.assert_not_called()
                        destination.assert_not_called()
                        login.assert_not_called()

                        self.assertEqual(request("/api/auth/login", credentials())[0], 200)
                        login.assert_called_once_with("http://example.test", "local", "reader", "fixture-password")
                        auth = request("/api/status")[1]["auth"]
                        self.assertEqual(auth["state"], "connected")
                        self.assertTrue(auth["transcription_ready"])
                        self.assertIsNone(auth["transcription_error"])
                        self.assertEqual(library.source.config.source_id, "home")
                        self.assertEqual(request("/api/books"), (200, []))
                        narrator = local.narrator
                        with local.transcriber():
                            self.assertEqual(request("/api/auth/logout", {})[0], 409)
                        with local.connected.lock:
                            local.connected.running = True
                        self.assertEqual(request("/api/auth/logout", {})[0], 409)
                        with local.connected.lock:
                            local.connected.running = False
                        library.expired.set()
                        self.assertEqual(request("/api/status")[1]["auth"]["state"], "expired")
                        self.assertEqual(request("/api/books")[0], 401)
                        self.assertEqual(request("/api/narrator/status")[0], 200)
                        self.assertEqual(request("/api/auth/logout", {})[0], 200)
                        self.assertIs(local.narrator, narrator)
                        self.assertIsNone(local.connected)
                        self.assertEqual(request("/api/status")[1]["auth"]["state"], "signed_out")
            finally:
                server.shutdown()
                thread.join()


    def test_rotated_session_is_saved_before_retried_request(self):
        library = LocalLibrary("https://example.test", "local", "old-access", "old-refresh")
        storage = Mock()
        library.remember(storage, credentials())
        storage.reset_mock()
        def action(token):
            if token == "old-access":
                raise SourceError("unauthorized")
            storage.save.assert_called_once_with({"method":"session","token":"new-access",
                                                   "refresh":"new-refresh","allow_insecure":True})
            return "ok"
        with patch.object(library.source, "refresh_session", return_value=("new-access","new-refresh")) as refresh:
            self.assertEqual(library.authorized(action), "ok")
        refresh.assert_called_once_with("old-refresh")
        library.stop_remembering()
        storage.reset_mock()
        with library._lock:
            library._set_session("later-access","later-refresh")
        storage.save.assert_not_called()

    def test_storage_failure_does_not_break_live_session(self):
        library = LocalLibrary("https://example.test","local","access","refresh")
        storage = Mock()
        storage.save.side_effect = CredentialStorageError("unavailable")
        library.remember(storage, credentials())
        self.assertTrue(library.storage_failed.is_set())
        self.assertEqual(library.authorized(lambda token: token), "access")
        storage.save.side_effect = None
        with library._lock:
            library._set_session("rotated","rotated-refresh")
        self.assertFalse(library.storage_failed.is_set())

    def test_restore_session_never_needs_password(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch("transcriber.workbench.server.LocalLibrary.login") as login, \
                patch("transcriber.audiobookshelf.Audiobookshelf.check_access"), \
                patch("transcriber.audiobookshelf.Audiobookshelf.logout_session"):
            local = LocalWorkbench(args(), Path(directory))
            storage = Mock(available=True)
            local.remembered_login = storage
            storage.load.return_value = {"method":"session","token":"saved-access",
                                         "refresh":"saved-refresh","allow_insecure":True}
            local.restore_login()
            self.assertEqual(local.status()["auth"]["state"], "connected")
            login.assert_not_called()
            storage.save.assert_called_once_with(storage.load.return_value)
            local.logout()
            with self.assertRaises(LocalAuthError):
                local.login(storage.load.return_value)

    def test_logout_revokes_only_current_rotated_session(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            local = LocalWorkbench(args(), Path(directory))
            library = LocalLibrary("http://example.test", "local", "access", "refresh")
            storage = local.remembered_login = Mock(available=True)
            library.remember(storage, credentials())
            with library._lock:
                library._set_session("new-access", "new-refresh")
            local.connected = SimpleNamespace(library=library, lock=threading.Lock(),
                                              running=False, inspecting_epub=False)
            with patch.object(library.source, "logout_session") as revoke:
                notice = local.logout()
                revoke.assert_called_once_with("new-refresh")
            storage.forget.assert_called_once()
            self.assertIsNone(local.connected)
            self.assertFalse(local.connecting)
            self.assertIn("acknowledged", notice)
            self.assertIsNone(library._remember)

    def test_offline_logout_forgets_locally_and_reports_uncertainty(self):
        with tempfile.TemporaryDirectory() as directory:
            local = LocalWorkbench(args(), Path(directory))
            storage = local.remembered_login = Mock(available=True)
            storage.load.return_value = {"method":"session","token":"access","refresh":"refresh","allow_insecure":True}
            with patch("transcriber.audiobookshelf.Audiobookshelf.logout_session",
                       side_effect=SourceError("logout_unconfirmed")) as revoke:
                notice = local.logout()
                revoke.assert_called_once_with("refresh")
            storage.forget.assert_called_once()
            self.assertIn("could not be confirmed",notice)
            self.assertEqual(local.status()["auth"]["state"],"signed_out")
            self.assertNotIn("refresh",notice)

    def test_failed_local_forget_does_not_claim_logout(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            local = LocalWorkbench(args(), Path(directory))
            library = LocalLibrary("http://example.test","local","access","refresh")
            storage = local.remembered_login = Mock(available=True)
            library.remember(storage,credentials())
            local.connected = SimpleNamespace(library=library,lock=threading.Lock(),
                                              running=False,inspecting_epub=False)
            storage.forget.side_effect = CredentialStorageError("unavailable")
            with patch.object(library.source,"logout_session") as revoke:
                with self.assertRaises(LocalAuthError):
                    local.logout()
                revoke.assert_not_called()
            self.assertIs(local.connected.library,library)
            self.assertIsNotNone(library._remember)

    def test_token_only_logout_does_not_attempt_remote_revocation(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            local=LocalWorkbench(args(),Path(directory))
            local.remembered_login=Mock(available=False)
            library=LocalLibrary("http://example.test","local","api-key")
            local.connected=SimpleNamespace(library=library,lock=threading.Lock(),
                                            running=False,inspecting_epub=False)
            with patch.object(library.source,"logout_session") as revoke:
                notice=local.logout()
                revoke.assert_not_called()
            self.assertIn("No renewable session",notice)
            self.assertIsNone(local.connected)

    def test_logout_http_contract_only_current_refresh_token(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from transcriber.audiobookshelf import Audiobookshelf, SourceConfig
        seen=[]
        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass
            def do_POST(self):
                seen.append((self.path,self.headers.get("x-refresh-token"),
                             self.headers.get("Authorization")))
                if self.path!="/logout":
                    self.send_response(404)
                    self.end_headers()
                    return
                body=b'{"redirect_url":null}'
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        with ThreadingHTTPServer(("127.0.0.1",0),Endpoint) as server:
            thread=threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                source=Audiobookshelf(SourceConfig("local",f"http://127.0.0.1:{server.server_port}"))
                source.logout_session("fixture-refresh")
                self.assertEqual(seen,[("/logout","fixture-refresh",None)])
                with self.assertRaises(SourceError):
                    source.logout_session("invalid token")
                self.assertEqual(len(seen),1)
            finally:
                server.shutdown()
                thread.join()

    def test_keychain_backend_scopes_and_round_trips(self):
        with patch("transcriber.workbench.remembered_auth.sys.platform","darwin"), \
                patch("transcriber.workbench.remembered_auth.Keychain") as keychain:
            store = RememberedLogin(args())
            other = RememberedLogin(args(abs_url="http://other.test"))
            self.assertNotEqual(keychain.call_args_list[0],keychain.call_args_list[1])
            self.assertTrue(store.available)
            saved = {"method":"session","token":"access","refresh":"refresh","allow_insecure":True}
            store.save(saved)
            raw = keychain.return_value.save.call_args.args[0]
            self.assertEqual(json.loads(raw),saved)
            self.assertIsNone(store.path)
            keychain.return_value.load.return_value = raw
            self.assertEqual(store.load(),saved)
            store.forget()
            keychain.return_value.forget.assert_called_once()

    @unittest.skipUnless(__import__("sys").platform == "darwin" and os.getenv("FITBAUS_TEST_KEYCHAIN") == "1",
                         "Opt-in physical macOS login Keychain test")
    def test_native_keychain_round_trip(self):
        from transcriber.workbench.keychain import Keychain
        import uuid
        keychain = Keychain("test-"+uuid.uuid4().hex)
        self.addCleanup(keychain.forget)
        self.assertFalse(keychain.exists())
        self.assertIsNone(keychain.load())
        keychain.save(b"test-session")
        self.assertTrue(keychain.exists())
        self.assertEqual(keychain.load(),b"test-session")
        keychain.save(b"rotated-session")
        self.assertEqual(keychain.load(),b"rotated-session")
        keychain.forget()
        self.assertFalse(keychain.exists())


if __name__ == "__main__":
    unittest.main()
