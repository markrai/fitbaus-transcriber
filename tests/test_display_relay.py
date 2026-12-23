import io
import json
import unittest
from email.message import Message
from types import SimpleNamespace
from transcriber.server import Handler

from transcriber.display_relay import (DisplayError, DisplayRelay, FRAME_TTL, SESSION_TTL, MAX_SESSIONS,
                                       MAX_PASSAGE_CHARS, MAX_PASSAGE_FRAME_JSON, MAX_PASSAGE_REQUEST_BYTES,
                                       MAX_LEGACY_FRAME_JSON, PRESENCE_TTL)


class DisplayRelayTests(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.owners = {"owner-a", "owner-b"}
        self.relay = DisplayRelay(self.owners.__contains__, lambda: self.now)
        self.reader = "tv_" + "a" * 32
        self.frame = dict(title="Book", author="Author", clock="00:01 / 01:00",
                          narration="A mathematical expression.", summary="", status="PLAYING", progress=10)
        self.session = self.relay.start("owner-a", self.reader)["session"]

    def assert_status(self, status, action, *args):
        with self.assertRaises(DisplayError) as caught:
            action(*args)
        self.assertEqual(caught.exception.status, status)

    def test_empty_publish_and_read(self):
        self.assert_status(404, self.relay.read, self.reader)
        self.relay.publish("owner-a", self.session, 0, self.frame)
        self.frame["title"] = "changed"
        result = self.relay.read(self.reader)
        self.assertEqual(result["title"], "Book")
        self.assertEqual(result["schema"], "fitbaus.display/v1")
        self.assertNotIn("session", result)

    def test_scope_and_ownership(self):
        self.assert_status(401, self.relay.read, "owner-a")
        self.assert_status(401, self.relay.start, self.reader, self.reader)
        self.assert_status(409, self.relay.start, "owner-b", self.reader)
        self.assert_status(404, self.relay.publish, "owner-b", self.session, 0, self.frame)
        self.assert_status(404, self.relay.stop, "owner-b", self.session)

    def test_stale_sequence_stop_and_replacement(self):
        self.relay.publish("owner-a", self.session, 2, self.frame)
        self.assert_status(409, self.relay.publish, "owner-a", self.session, 1, self.frame)
        new = self.relay.start("owner-a", self.reader)["session"]
        self.assertNotEqual(new, self.session)
        self.assert_status(404, self.relay.read, self.reader)
        self.assert_status(404, self.relay.publish, "owner-a", self.session, 3, self.frame)
        self.relay.publish("owner-a", new, 0, self.frame)
        self.relay.stop("owner-a", new)
        self.assert_status(404, self.relay.read, self.reader)

    def test_expiry_and_revocation(self):
        self.relay.publish("owner-a", self.session, 0, self.frame)
        self.now += FRAME_TTL
        self.assert_status(404, self.relay.read, self.reader)
        self.relay.publish("owner-a", self.session, 1, self.frame)
        self.owners.remove("owner-a")
        self.assert_status(404, self.relay.read, self.reader)
        self.assert_status(401, self.relay.publish, "owner-a", self.session, 2, self.frame)
        self.owners.add("owner-a")
        self.session = self.relay.start("owner-a", self.reader)["session"]
        self.now += SESSION_TTL
        self.assert_status(404, self.relay.publish, "owner-a", self.session, 0, self.frame)

    def test_malformed_frames(self):
        for frame in ({**self.frame, "progress": True}, {**self.frame, "progress": -1},
                      {**self.frame, "narration": "x" * 481},
                      {**self.frame, "summary": "\x00"},
                      {**self.frame, "summary": "\ud800"},
                      {**self.frame, "token": "secret"}):
            self.assert_status(400, self.relay.publish, "owner-a", self.session, 0, frame)
        self.assert_status(400, self.relay.publish, "owner-a", self.session, True, self.frame)
        self.assert_status(404, self.relay.read, self.reader)

    def test_timed_cues_are_optional_ordered_bounded_and_session_scoped(self):
        packet = {"track": 0, "seek": 2, "rows": [
            {"start_ms": 1000, "end_ms": 2000, "text": "First"},
            {"start_ms": 2000, "end_ms": 3000, "text": "Second"},
        ]}
        self.relay.publish("owner-a", self.session, 0, {**self.frame, "timed_cues": packet})
        packet["rows"][0]["text"] = "mutated"
        self.assertEqual(self.relay.read(self.reader)["timed_cues"]["rows"][0]["text"], "First")
        self.assert_status(404, self.relay.read, "tv_" + "b" * 32)
        self.relay.publish("owner-a", self.session, 1, self.frame)
        self.assertNotIn("timed_cues", self.relay.read(self.reader))
        self.relay.publish("owner-a", self.session, 2, {**self.frame, "timed_cues": {**packet, "rows": []}})
        self.assertEqual(self.relay.read(self.reader)["timed_cues"]["rows"], [])
        self.relay.stop("owner-a", self.session)
        self.assert_status(404, self.relay.read, self.reader)

    def test_invalid_timed_cues_do_not_replace_frame(self):
        valid = {"track": 0, "seek": 0, "rows": [
            {"start_ms": 10, "end_ms": 20, "text": "First"},
            {"start_ms": 20, "end_ms": 30, "text": "Second"},
        ]}
        self.relay.publish("owner-a", self.session, 0, {**self.frame, "timed_cues": valid})
        for packet in (
            {**valid, "track": True}, {**valid, "seek": -1}, {**valid, "track": 1000},
            {**valid, "rows": valid["rows"] * 7}, {**valid, "rows": list(reversed(valid["rows"]))},
            {**valid, "rows": [{"start_ms": 10, "end_ms": 10, "text": "x"}]},
            {**valid, "rows": [{"start_ms": 0, "end_ms": 10, "text": " "} ]},
            {**valid, "rows": [{"start_ms": 0, "end_ms": 10, "text": "x" * 481}]},
            {**valid, "rows": [{"start_ms": 0, "end_ms": 10, "text": "\x00"}]},
            {**valid, "rows": [{"start_ms": i, "end_ms": i + 1, "text": "é" * 480}
                                for i in range(12)]},
        ):
            self.assert_status(400, self.relay.publish, "owner-a", self.session, 1,
                               {**self.frame, "timed_cues": packet})
        self.assertEqual(self.relay.read(self.reader)["timed_cues"], valid)

    def test_long_passages_preserve_text_and_timing_only_for_opted_in_readers(self):
        text = "The quiet forest. " * 35
        packet = {"track": 2, "seek": 7, "rows": [
            {"start_ms": 1000, "end_ms": 46700, "text": text},
            {"start_ms": 46700, "end_ms": 52000, "text": "Next passage."}]}
        frame = {**self.frame, "narration": text, "timed_cues": packet}
        self.assert_status(400, self.relay.publish, "owner-a", self.session, 0, frame)
        self.relay.publish("owner-a", self.session, 0, frame, control=True, long_passages=True)
        full = self.relay.read(self.reader, True, audio_receiver=True, long_passages=True)
        self.assertEqual(full["narration"], text)
        self.assertEqual(full["timed_cues"], packet)
        self.assertTrue(self.relay.available("owner-a")["displays"][0]["long_passages"])
        old = self.relay.read(self.reader, True, audio_receiver=True)
        self.assertEqual(old["narration"], text[:480])
        self.assertEqual(old["timed_cues"]["rows"][0], {**packet["rows"][0], "text": text[:480]})
        self.assertEqual(old["control"], full["control"])
        self.assertNotIn("long_passages", self.relay.available("owner-a")["displays"][0])
        self.assertEqual(self.relay.read(self.reader, long_passages=True)["timed_cues"], packet)

    def test_long_passage_limits_reject_bad_frames_without_replacing_current(self):
        self.relay.publish("owner-a", self.session, 0, self.frame)
        for text in ("x" * (MAX_PASSAGE_CHARS + 1), "text\x00", "text\ud800"):
            with self.assertRaises(DisplayError):
                self.relay.publish("owner-a", self.session, 1,
                                   {**self.frame, "narration": text}, long_passages=True)
        packet = {"track": 0, "seek": 0, "rows": [
            {"start_ms": i, "end_ms": i + 1, "text": "界" * MAX_PASSAGE_CHARS}
            for i in range(12)]}
        with self.assertRaises(DisplayError):
            self.relay.publish("owner-a", self.session, 1,
                               {**self.frame, "timed_cues": packet}, long_passages=True)
        self.assertEqual(self.relay.read(self.reader)["narration"], self.frame["narration"])

    def test_legacy_projection_bounded_even_for_multibyte_text(self):
        text = "𐐷" * MAX_PASSAGE_CHARS
        packet = {"track": 0, "seek": 0, "rows": [
            {"start_ms": 1000, "end_ms": 57000, "text": text}]}
        frame = {**self.frame, "narration": "界" * 480, "timed_cues": packet}
        self.relay.publish("owner-a", self.session, 0, frame, control=True, long_passages=True)
        full = self.relay.read(self.reader, long_passages=True)
        self.assertEqual(full["timed_cues"], packet)
        self.assertLessEqual(len(json.dumps(full)), MAX_PASSAGE_FRAME_JSON + 2000)
        old = self.relay.read(self.reader)
        self.assertLessEqual(len(json.dumps(old)), MAX_LEGACY_FRAME_JSON + 200)
        self.assertEqual(old["timed_cues"]["seek"], packet["seek"])
        self.assertEqual(self.relay.read(self.reader, long_passages=True)["timed_cues"], packet)

    def test_long_passage_discovery_expires_and_clears(self):
        self.assertEqual(self.relay.available("owner-a")["displays"], [])
        self.assert_status(404, self.relay.read, "tv_" + "b" * 32)
        self.relay.publish("owner-a", self.session, 0, self.frame)
        self.relay.read(self.reader, True, long_passages=True)
        self.assertTrue(self.relay.available("owner-a")["displays"][0]["long_passages"])
        self.now += PRESENCE_TTL
        self.assertEqual(self.relay.available("owner-a")["displays"], [])
        self.relay.clear()
        self.assertFalse(self.relay.passage_receivers)

    def display_request(self, action, body=None, headers=(), reader=False):
        message = Message()
        message["Authorization"] = "Bearer " + (self.reader if reader else "a" * 43)
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else b""
        message["Content-Type"] = "application/json"
        message["Content-Length"] = str(len(raw))
        for key, value in headers:
            message[key] = value
        handler = SimpleNamespace(
            headers=message, rfile=io.BytesIO(raw), _operator_authorized=lambda: False,
            _json=lambda status, value: (status, value),
            server=SimpleNamespace(display_relay=self.relay, pairing=SimpleNamespace(
                digest=lambda token: "owner-a", authorized_digest=self.owners.__contains__)))
        handler._body = lambda **kwargs: Handler._body(handler, **kwargs)
        return Handler._display_request(handler, action)

    def test_http_extended_publish_is_explicit_and_bounded(self):
        text = "界" * MAX_PASSAGE_CHARS
        body = {"session": self.session, "sequence": 0, "frame": {
            **self.frame, "narration": text,
            "timed_cues": {"track": 0, "seek": 0, "rows": [
                {"start_ms": 0, "end_ms": 50000, "text": text}]}}}
        self.assertGreater(len(json.dumps(body, ensure_ascii=False).encode("utf-8")), 4096)
        self.assertEqual(self.display_request("publish", body)[0], 400)
        header = [("X-Fitbaus-Long-Passages", "v1")]
        self.assertEqual(self.display_request("publish", body, header)[0], 200)
        self.assertEqual(self.display_request("read", headers=header, reader=True)[0], 400)
        status, value = self.display_request("read", headers=header + [("X-Fitbaus-Receiver", "roku-v1")],
                                             reader=True)
        self.assertEqual(status, 200)
        self.assertEqual(value["timed_cues"]["rows"][0]["text"], text)
        self.assertEqual(self.display_request("publish", {**body, "sequence": 1},
                                              header + header)[0], 400)
        self.assertEqual(self.display_request("stop", {"session": self.session}, header)[0], 400)
        oversized = {**body, "frame": {**body["frame"], "narration": "x" * MAX_PASSAGE_REQUEST_BYTES}}
        self.assertEqual(self.display_request("publish", oversized, header)[0], 400)

    def test_discovery_does_not_share_reader_secret(self):
        from transcriber.display_relay import reader_digest, PRESENCE_TTL
        other = "tv_" + "b" * 32
        display_id = reader_digest(other)
        self.assert_status(404, self.relay.read, other, True)
        rows = self.relay.available("owner-b")["displays"]
        self.assertEqual([row["id"] for row in rows], [display_id])
        self.assertNotIn(other, str(rows))
        self.assert_status(401, self.relay.available, other)
        self.assert_status(401, self.relay.read, display_id)
        session = self.relay.start_discovered("owner-b", display_id)["session"]
        self.relay.publish("owner-b", session, 0, self.frame)
        self.assertEqual(self.relay.read(other, True)["title"], "Book")
        self.assertEqual(self.relay.available("owner-a")["displays"], [])
        self.now += PRESENCE_TTL
        self.assertEqual(self.relay.available("owner-b")["displays"], [])
        self.assert_status(404, self.relay.start_discovered, "owner-b", display_id)

    def test_control_is_opt_in_scoped_and_consumed_once(self):
        self.relay.publish("owner-a", self.session, 0, self.frame)
        self.assertNotIn("control", self.relay.read(self.reader))
        self.assert_status(409, self.relay.command, self.reader, self.session, 0, False)
        self.relay.publish("owner-a", self.session, 1, self.frame, control=True)
        epoch = self.relay.read(self.reader)["control"]["epoch"]
        self.assert_status(404, self.relay.command, "tv_" + "b" * 32, self.session, epoch, False)
        self.assert_status(401, self.relay.command, "owner-a", self.session, epoch, False)
        self.assert_status(400, self.relay.command, self.reader, self.session, True, False)
        self.assert_status(409, self.relay.command, self.reader, self.session, epoch, True)
        self.relay.command(self.reader, self.session, epoch, False)
        self.assert_status(409, self.relay.command, self.reader, self.session, epoch, False)
        response = self.relay.publish("owner-a", self.session, 2, self.frame, control=True)
        self.assertEqual(response["playback_control"], {"playing": False})
        self.assertNotIn("playback_control", self.relay.publish("owner-a", self.session, 3, self.frame, control=True))
        paused = {**self.frame, "status": "PAUSED"}
        self.relay.publish("owner-a", self.session, 4, paused, control=True)
        self.assert_status(409, self.relay.command, self.reader, self.session, epoch, False)
        epoch = self.relay.read(self.reader)["control"]["epoch"]
        self.relay.command(self.reader, self.session, epoch, True)
        self.assertEqual(self.relay.publish("owner-a", self.session, 5, paused, control=True)["playback_control"],
                         {"playing": True})

    def test_control_expires_and_local_intent_changes_discard_pending(self):
        self.relay.publish("owner-a", self.session, 0, self.frame, control=True)
        epoch = self.relay.read(self.reader)["control"]["epoch"]
        self.relay.command(self.reader, self.session, epoch, False)
        self.now += 3
        self.assertNotIn("playback_control", self.relay.publish("owner-a", self.session, 1, self.frame, control=True))
        self.relay.command(self.reader, self.session, epoch, False)
        self.assertNotIn("playback_control", self.relay.publish(
            "owner-a", self.session, 2, {**self.frame, "status": "PAUSED"}, control=True))
        epoch = self.relay.read(self.reader)["control"]["epoch"]
        self.relay.command(self.reader, self.session, epoch, True)
        self.relay.stop("owner-a", self.session)
        self.assert_status(404, self.relay.command, self.reader, self.session, epoch, True)

    def test_control_revocation_and_frame_expiry(self):
        self.relay.publish("owner-a", self.session, 0, self.frame, control=True)
        epoch = self.relay.read(self.reader)["control"]["epoch"]
        self.relay.command(self.reader, self.session, epoch, False)
        self.now += FRAME_TTL
        self.assert_status(409, self.relay.command, self.reader, self.session, epoch, False)
        self.assertNotIn("playback_control", self.relay.publish("owner-a", self.session, 1, self.frame, control=True))
        epoch = self.relay.read(self.reader)["control"]["epoch"]
        self.owners.remove("owner-a")
        self.assert_status(404, self.relay.command, self.reader, self.session, epoch, False)

    def test_bounded_capacity(self):
        for i in range(MAX_SESSIONS - 1):
            owner = "other-" + str(i)
            self.owners.add(owner)
            self.relay.start(owner, "tv_" + f"{i:032x}")
        self.assert_status(429, self.relay.start, "owner-b", "tv_" + "b" * 32)
        self.relay.clear()
        self.relay.start("owner-b", "tv_" + "b" * 32)


if __name__ == "__main__":
    unittest.main()
