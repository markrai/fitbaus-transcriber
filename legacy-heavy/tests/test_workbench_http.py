import json
import contextlib
import io
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
import threading
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from app import Handler, WorkbenchHTTPServer, WorkbenchBusyError, LocalWorkbench, load_static_assets, main
from epub_inventory import EpubError


class WorkbenchHTTPTests(unittest.TestCase):
    def test_launch_environment_defaults_and_cli_override(self):
        environment = {"FITBAUS_ABS_URL": "https://example.test",
                       "FITBAUS_SSH_HOST": "server", "FITBAUS_REMOTE_DIR": "/srv/transcriber"}
        for arguments, expected in (([], ("https://example.test", "server", "/srv/transcriber")),
                                    (["--abs-url", "https://other.test", "--ssh-host", "other",
                                      "--remote-dir", "/srv/other"], ("https://other.test", "other", "/srv/other"))):
            with self.subTest(arguments=arguments), patch.dict("os.environ", environment, clear=True), \
                    patch("app.require_ffmpeg") as ffmpeg, patch("app.TranscriberServer") as destination, \
                    patch("app.LocalLibrary") as library, patch("app.WorkbenchHTTPServer") as listener, \
                    patch("app.webbrowser.open"):
                main(arguments)
                instance = listener.return_value.__enter__.return_value.workbench
                self.assertEqual((instance.args.abs_url, instance.args.ssh_host, instance.args.remote_dir), expected)
                self.assertEqual(instance.status()["auth"]["state"], "signed_out")
                ffmpeg.assert_not_called()
                destination.assert_not_called()
                library.assert_not_called()

    def test_missing_transcriber_configuration_does_not_prevent_startup(self):
        for arguments in ([], ["--abs-url", "https://example.test"]):
            with self.subTest(arguments=arguments), patch.dict("os.environ", {}, clear=True), \
                    patch("app.WorkbenchHTTPServer") as listener, patch("app.webbrowser.open"):
                main(arguments)
                instance = listener.return_value.__enter__.return_value.workbench
                self.assertEqual(instance.status()["auth"]["state"], "unconfigured")
                self.assertIsNotNone(instance.narrator)

    def test_direct_destination_is_deferred(self):
        with patch.dict("os.environ", {}, clear=True), patch("app.WorkbenchHTTPServer") as listener, \
                patch("app.webbrowser.open"), patch("transcriber.workbench.direct.DirectTranscriberServer") as direct:
            main(["--abs-url", "https://library.example.test", "--server-url", "https://transcriber.example.test"])
            instance = listener.return_value.__enter__.return_value.workbench
            self.assertTrue(instance.status()["auth"]["operator_token"])
            direct.assert_not_called()

    def test_listener_cannot_be_shared(self):
        with WorkbenchHTTPServer(("127.0.0.1", 0), Handler) as server:
            with self.assertRaises(OSError):
                WorkbenchHTTPServer(("127.0.0.1", server.server_port), Handler)

    def test_epub_errors_reach_actual_http_client(self):
        with WorkbenchHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.host = "127.0.0.1:" + str(server.server_port)
            instance = SimpleNamespace()
            server.workbench = SimpleNamespace(transcriber=lambda: contextlib.nullcontext(instance))
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                for error, status, message in (
                        (EpubError("Invalid EPUB mimetype"), 422, "Invalid EPUB mimetype"),
                        (WorkbenchBusyError("Workbench is busy"), 409, "Workbench is busy"),
                        (ValueError("private path"), 400, "Invalid EPUB operation parameters"),
                        (OSError("private path"), 500, "Local file or storage operation failed")):
                    with patch.object(instance, "epub_inventory", create=True, side_effect=error), \
                            patch.object(instance, "epub_alignment", create=True), \
                            patch.object(instance, "epub_assets", create=True), \
                            patch.object(instance, "epub_timing", create=True), \
                            patch.object(instance, "epub_enrichment", create=True):
                        request = Request("http://" + server.host + "/api/epub-inventory",
                                          data=b'{"item_id":"book","file_id":"42"}',
                                          headers={"Origin": "http://" + server.host,
                                                   "Content-Type": "application/json"})
                        with self.assertRaises(HTTPError) as failure:
                            urlopen(request, timeout=5)
                        with failure.exception as response:
                            self.assertEqual(response.code, status)
                            self.assertEqual(json.load(response), {"error": message})
            finally:
                server.shutdown()
                thread.join()

    def test_actual_companion_route_and_static_snapshot(self):
        book = "book-123"
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.host = "127.0.0.1:" + str(server.server_port)
            server.static_assets = load_static_assets()
            instance = SimpleNamespace(companions=lambda item: {
                "item_id": item, "files": [{"file_id": "42", "format": "epub"}]})
            server.workbench = SimpleNamespace(transcriber=lambda: contextlib.nullcontext(instance))
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                with urlopen("http://" + server.host + "/api/companions/" + book, timeout=5) as response:
                    self.assertEqual(json.load(response), {"item_id": book,
                                                           "files": [{"file_id": "42", "format": "epub"}]})
                with urlopen("http://" + server.host + "/app.js", timeout=5) as response:
                    self.assertEqual(response.read(), server.static_assets["/app.js"][1])
                self.assertNotIn(b"VEGA", server.static_assets["/"][1])
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
