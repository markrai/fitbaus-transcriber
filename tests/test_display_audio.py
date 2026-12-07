import io
from email.message import Message
import unittest
from types import SimpleNamespace

from transcriber.audiobookshelf import Manifest, SourceConfig, Track
from transcriber.contract import AudioIdentity
from transcriber.display_audio import byte_range, copy_audio, open_audio
from transcriber.display_relay import DisplayError, DisplayRelay, FRAME_TTL


class Response(io.BytesIO):
    def __init__(self, data, status, headers):
        super().__init__(data)
        self.status = status
        self.headers = Message()
        for key, value in headers.items():
            self.headers[key] = value


class AudioTransportTests(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.owners = {"owner"}
        self.relay = DisplayRelay(self.owners.__contains__, lambda: self.now)
        self.reader = "tv_" + "a" * 32
        self.session = self.relay.start("owner", self.reader)["session"]
        self.frame = dict(title="Book", author="", clock="", narration="", summary="",
                          status="PLAYING", progress=0)
        self.manifest = Manifest(AudioIdentity("source", "book", "a" * 64),
                                 (Track("track", 0, 1000, 8, 0, 0),))

    def publish(self, sequence, control=True):
        return self.relay.publish("owner", self.session, sequence, self.frame, control=control)

    def attach(self):
        return self.relay.attach_audio("owner", self.session, self.manifest, "source-secret")

    def test_audio_grant_requires_explicit_fresh_control_and_selected_receiver(self):
        with self.assertRaises(DisplayError):
            self.attach()
        self.publish(0, control=False)
        with self.assertRaises(DisplayError):
            self.attach()
        self.publish(1)
        self.attach()
        grant, manifest, token = self.relay.audio_snapshot(self.reader, self.session)
        self.assertEqual(manifest, self.manifest)
        self.assertEqual(token, "source-secret")
        self.assertNotIn(token, repr(grant))
        self.assertNotIn(token, str(self.relay.read(self.reader)))
        with self.assertRaises(DisplayError):
            self.relay.audio_snapshot("tv_" + "b" * 32, self.session)
        self.relay.attach_audio("owner", self.session, self.manifest, "new-secret")
        self.assertTrue(self.relay.audio_active(self.reader, self.session, grant))
        self.publish(2, control=False)
        self.publish(3)
        self.assertFalse(self.relay.audio_active(self.reader, self.session, grant))

    def test_audio_grant_revocation_and_expiry(self):
        self.publish(0)
        self.attach()
        grant, _, _ = self.relay.audio_snapshot(self.reader, self.session)
        self.now += FRAME_TTL
        self.assertFalse(self.relay.audio_active(self.reader, self.session, grant))
        self.publish(1)
        self.attach()
        grant, _, _ = self.relay.audio_snapshot(self.reader, self.session)
        self.owners.clear()
        self.assertFalse(self.relay.audio_active(self.reader, self.session, grant))

    def test_grant_lifetime_is_independent_of_frame_refresh(self):
        self.publish(0)
        self.attach()
        grant, _, _ = self.relay.audio_snapshot(self.reader, self.session)
        for sequence in range(1, 13):
            self.now += 5
            self.publish(sequence)
        self.assertFalse(self.relay.audio_active(self.reader, self.session, grant))

    def test_byte_ranges(self):
        for value, expected in ((None, (0, 7, False)), ("bytes=2-4", (2, 4, True)),
                                ("bytes=6-", (6, 7, True)), ("bytes=-3", (5, 7, True)),
                                ("bytes=0-99", (0, 7, True)), ("bytes=-99", (0, 7, True))):
            self.assertEqual(byte_range(value, 8), expected)
        for invalid in ("bytes=8-", "bytes=-0", "bytes=5-3", "bytes=0-1,4-5", "bytes=-", "other=0-1"):
            with self.assertRaises(DisplayError):
                byte_range(invalid, 8)

    def test_source_range_and_stream_copy(self):
        requests = []
        def request(req, timeout):
            requests.append(req)
            return Response(b"cde", 206, {
                "Content-Type": "audio/mpeg", "Content-Length": "3", "Content-Range": "bytes 2-4/8",
            })
        source = SimpleNamespace(config=SourceConfig("source", "http://192.168.1.1"),
                                 timeout=1, manifest=lambda item, token: self.manifest,
                                 opener=SimpleNamespace(open=request))
        with open_audio(source, self.manifest, "source-secret", 0, "bytes=2-4") as audio:
            response, kind, start, end, size, partial = audio
            self.assertEqual((kind, start, end, size, partial), ("audio/mpeg", 2, 4, 8, True))
            target = io.BytesIO()
            copy_audio(response, target, 3, lambda: True)
            self.assertEqual(target.getvalue(), b"cde")
        self.assertEqual(requests[0].full_url, "http://192.168.1.1/api/items/book/file/track")
        self.assertEqual(requests[0].get_header("Range"), "bytes=2-4")
        self.assertEqual(requests[0].get_header("Authorization"), "Bearer source-secret")
        source.opener.open = lambda *args, **kwargs: Response(b"abc", 200, {
            "Content-Type": "audio/mpeg", "Content-Length": "3",
        })
        with self.assertRaises(DisplayError):
            with open_audio(source, self.manifest, "source-secret", 0, "bytes=2-4"):
                self.fail("Upstream ignored range")

    def test_stream_revocation_and_short_read(self):
        target = io.BytesIO()
        checks = iter([True, False])
        with self.assertRaises(DisplayError):
            copy_audio(io.BytesIO(b"abc"), target, 3, lambda: next(checks))
        self.assertEqual(target.getvalue(), b"")
        with self.assertRaises(DisplayError):
            copy_audio(io.BytesIO(b"a"), target, 3, lambda: True)


if __name__ == "__main__":
    unittest.main()
