import contextlib
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from abs_auth import authenticate
from heavy import PROFILE_PREFIX, NotationReceiverError, SourceError
from stem.notation_publish import failure_message, main, publish_authenticated
from transcriber.contract import AudioIdentity


class NotationPublishAuthTests(unittest.TestCase):
    def setUp(self):
        self.root = Path("work")
        self.key = "a" * 64
        self.address = "https://books.example.test"
        self.identity = {"source_id": "home", "item_id": "book", "audio_revision": "b" * 64,
                         "profile": PROFILE_PREFIX + "auto", "duration_ms": 3000}
        self.server = Mock()
        self.server.configuration.return_value = {"source_id": "home", "profile": self.identity["profile"]}
        self.library = Mock()
        self.library.source.manifest.return_value = SimpleNamespace(
            identity=AudioIdentity("home", "book", "b" * 64), duration_ms=3000)
        self.library.authorized.side_effect = lambda action: action("session-token")
        self.read = self.enterContext(patch("stem.notation_publish.read_candidate",
                                            return_value=(b"candidate", {"identity": self.identity})))
        self.auth = self.enterContext(patch("stem.notation_publish.authenticate", return_value=self.library))
        self.publish = self.enterContext(patch("stem.notation_publish.publish", return_value={"state": "staged"}))
        self.enterContext(patch("stem.notation_publish.sys.stdin.isatty", return_value=True))

    def test_shared_prompt_defaults_to_username_password(self):
        with patch("builtins.input", side_effect=["", " reader "]), \
                patch("abs_auth.getpass.getpass", return_value="hidden-password"), \
                patch("abs_auth.Library.login", return_value=self.library) as login, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertIs(authenticate(self.address, "home"), self.library)
        login.assert_called_once_with(self.address, "home", "reader", "hidden-password")

    def test_authenticated_publication_reuses_session_token(self):
        result = publish_authenticated(self.root, self.key, self.server, self.address)
        self.assertEqual(result, {"state": "staged"})
        self.auth.assert_called_once_with(self.address, "home")
        self.library.source.manifest.assert_called_once_with("book", "session-token")
        self.publish.assert_called_once_with(self.root, self.key, self.server, "session-token")

    def test_wrong_source_and_stale_manifest_fail_closed(self):
        self.server.configuration.return_value["source_id"] = "other"
        with self.assertRaisesRegex(ValueError, "source or profile"):
            publish_authenticated(self.root, self.key, self.server, self.address)
        self.auth.assert_not_called()
        self.server.configuration.return_value["source_id"] = "home"
        self.library.source.manifest.return_value.duration_ms = 3001
        with self.assertRaisesRegex(ValueError, "revision changed"):
            publish_authenticated(self.root, self.key, self.server, self.address)
        self.publish.assert_not_called()

    def test_http_requires_explicit_confirmation(self):
        with patch("builtins.input", return_value=""), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "cancelled"):
                publish_authenticated(self.root, self.key, self.server, "http://books.example.test")
        self.auth.assert_not_called()
        self.publish.assert_not_called()

    def test_failure_diagnostics_are_specific_and_redacted(self):
        for error, expected in (
                (SourceError("login_rejected"), "Audiobookshelf rejected the login"),
                (SourceError("secret credential"), "Audiobookshelf request failed"),
                (NotationReceiverError("stale_revision"), "VEGA/transcriber rejected candidate: stale_revision"),
                (NotationReceiverError("secret credential"), "VEGA/transcriber rejected candidate: unclassified receiver failure"),
                (ValueError("Audio revision changed; prepare a new notation candidate"),
                 "Audio revision changed; prepare a new notation candidate"),
                (RuntimeError("secret credential"), "Unexpected failure (RuntimeError); see last completed step")):
            with self.subTest(expected=expected):
                self.assertEqual(failure_message(error), expected)

    def test_token_stdin_remains_available_without_abs_url(self):
        with patch.dict("os.environ", {"FITBAUS_ABS_URL": ""}), \
                patch("stem.notation_publish.TranscriberServer", return_value=self.server), \
                patch("stem.notation_publish.sys.stdin", io.StringIO("secret\n")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main([self.key, "--work-dir", str(self.root), "--ssh-host", "vega",
                                   "--remote-dir", "/srv/transcriber", "--token-stdin"]), 0)
        self.publish.assert_called_once_with(self.root, self.key, self.server, "secret")
        self.auth.assert_not_called()


if __name__ == "__main__":
    unittest.main()
