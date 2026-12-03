import json
import hashlib
from pathlib import Path
import tempfile
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from contextlib import contextmanager

from heavy import PROFILE_PREFIX, TranscriberServer, process_book, require_ffmpeg, WorkbenchError, NotationReceiverError, decode
from transcriber.contract import AudioIdentity, Cue
from transcriber.audiobookshelf import Manifest, Track


class FakeSource:
    def __init__(self):
        self.identity = AudioIdentity("home", "book", "a" * 64)
        self.value = Manifest(self.identity, (Track("123", 0, 301000, 5, 0, 0),))
        self.downloads = 0

    def manifest(self, item, token):
        return self.value

    @contextmanager
    def materialize_track(self, identity, file_id, token, directory, target):
        self.downloads += 1
        target.write(b"audio")
        target.flush()
        yield target


class FakeServer:
    def __init__(self):
        self.bundles = []
        self.fail = True

    def publish(self, token, bundle):
        self.bundles.append(bundle)
        if self.fail:
            raise RuntimeError("Offline")
        return {"state": "completed", "job_id": "a" * 64}


class HeavyTest(unittest.TestCase):
    @patch("heavy.require_ffmpeg", return_value="ffmpeg")
    @patch("heavy.decode", return_value=b"audio")
    def test_checkpoints_survive_failed_publish_and_avoid_redownload(self, decode, ffmpeg):
        source = FakeSource()
        library = SimpleNamespace(source=source, authorized=lambda action: action("token"))
        server = FakeServer()
        calls = []
        engine = SimpleNamespace(transcribe=lambda pcm, start, end: (
            calls.append((start, end)) or (Cue(start, min(end, start + 1000), "text"),)))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(RuntimeError):
                process_book(library, server, engine, PROFILE_PREFIX + "auto", "book", root, lambda *args: None)
            self.assertEqual(source.downloads, 1)
            self.assertEqual(calls, [(0, 300000), (300000, 301000)])
            server.fail = False
            process_book(library, server, engine, PROFILE_PREFIX + "auto", "book", root, lambda *args: None)
            self.assertEqual(source.downloads, 1)
            self.assertEqual(len(calls), 2)
            self.assertEqual(server.bundles[0], server.bundles[1])
            self.assertEqual(server.bundles[1]["windows"][-1]["coverage"], {"start_ms": 300000, "end_ms": 301000})

    def test_publish_credential_is_stdin_only(self):
        server = TranscriberServer("server", "/srv/transcriber")
        bundle = {"audio_revision": "a" * 64, "windows": [{}]}
        with patch.object(server, "call", return_value={"state": "completed", "model": "large-v3",
                           "audio_revision": "a" * 64, "windows": 1}) as call:
            server.publish("secret", bundle)
            command, payload = call.call_args.args
            self.assertNotIn("secret", command)
            token, raw = payload.split(b"\n", 1)
            self.assertEqual(token, b"secret")
            self.assertEqual(json.loads(raw), bundle)

    def test_stage_visuals_preserves_bytes_and_validates_acknowledgement(self):
        server = TranscriberServer("server", "/srv/transcriber")
        raw = b'{"candidate":1}'
        key = hashlib.sha256(raw).hexdigest()
        identity = {"source_id": "home", "item_id": "book", "audio_revision": "a" * 64,
                    "profile": PROFILE_PREFIX + "auto", "duration_ms": 301000}
        parent = ["fitbaus-background-v1", "home", "book", "a" * 64, identity["profile"], 0, 301000]
        job_id = hashlib.sha256(json.dumps(parent, separators=(",", ":")).encode("ascii")).hexdigest()
        ack = {"state": "staged", "candidate_id": key, "job_id": job_id,
               "audio_revision": identity["audio_revision"], "candidate_count": 454,
               "reused": False, "playback_qualified": False}
        with patch.object(server, "call", return_value=ack) as call:
            self.assertEqual(server.stage_visuals("secret", key, raw, identity, 454), ack)
            call.assert_called_once_with("python -m transcriber stage-visuals --token-stdin --candidate-id " + key,
                                         b"secret\n" + raw, timeout=300)
            with self.assertRaises(WorkbenchError):
                server.stage_visuals("secret", key, raw + b" ", identity, 454)
            for field, invalid in (("candidate_id", "c" * 64), ("job_id", "b" * 64), ("candidate_count", 1),
                                   ("playback_qualified", True), ("reused", 0), ("audio_revision", "wrong")):
                call.return_value = {**ack, field: invalid}
                with self.assertRaisesRegex(WorkbenchError, "acknowledgement"):
                    server.stage_visuals("secret", key, raw, identity, 454)
            call.side_effect = RuntimeError("secret")
            with self.assertRaisesRegex(WorkbenchError, "Visual staging failed") as failure:
                server.stage_visuals("secret", key, raw, identity, 454)
            self.assertNotIn("secret", str(failure.exception))

    def test_notation_receiver_reports_only_allowlisted_reasons(self):
        server = TranscriberServer("server", "/srv/transcriber")
        raw = b'{"candidate":1}'
        key = hashlib.sha256(raw).hexdigest()
        identity = {"source_id": "home", "item_id": "book", "audio_revision": "a" * 64,
                    "profile": PROFILE_PREFIX + "auto", "duration_ms": 3000}
        for stderr, expected in (
                (b"private data\nTranscription failed: Complete matching Large-v3 transcript required\n",
                 "Complete matching Large-v3 transcript required"),
                (b"Transcription failed: secret credential\n", None)):
            with self.subTest(expected=expected), patch("heavy.subprocess.run", return_value=
                    subprocess.CompletedProcess([], 1, b"", stderr)):
                if expected:
                    with self.assertRaises(NotationReceiverError) as failure:
                        server.stage_notation("secret", key, raw, identity, 1)
                    self.assertEqual(failure.exception.reason, expected)
                else:
                    with self.assertRaises(WorkbenchError) as failure:
                        server.stage_notation("secret", key, raw, identity, 1)
                self.assertNotIn("secret", str(failure.exception))
                self.assertNotIn("private data", str(failure.exception))

    @patch("heavy.shutil.which", return_value=None)
    def test_missing_ffmpeg_fails_before_fetching_audio(self, which):
        with self.assertRaisesRegex(WorkbenchError, "FFmpeg executable not found on PATH"):
            require_ffmpeg()
        source = FakeSource()
        library = SimpleNamespace(source=source, authorized=lambda action: action("token"))
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(WorkbenchError, "FFmpeg executable not found on PATH"):
                process_book(library, FakeServer(), None, PROFILE_PREFIX + "auto", "book",
                             Path(directory), lambda *args: None)
        self.assertEqual(source.downloads, 0)

    @patch("heavy.require_ffmpeg", return_value="ffmpeg")
    @patch("heavy.subprocess.run", side_effect=FileNotFoundError)
    def test_decoder_launch_failure_is_actionable(self, run, ffmpeg):
        with self.assertRaisesRegex(WorkbenchError, "FFmpeg executable disappeared"):
            decode(Path("audio"), 0, 1000)
