import os
from pathlib import Path
import tempfile
import time
import unittest

from transcriber.contract import Cue
from transcriber.gpu_ownership import GpuOwnershipError, acquire, release, status
from transcriber.workbench.gpu_batch import (
    BatchGpuEngine, GpuBatchError, decode_cues, encode_cues, serve, validate_request,
)


class FakeEngine:
    def __init__(self):
        self.calls = 0

    def transcribe(self, pcm, start, end):
        self.calls += 1
        return (Cue(start, end, str(self.calls)),)


def fake_worker(connection, language, token):
    try:
        serve(connection, FakeEngine())
    finally:
        connection.close()


def crashed_worker(connection, language, token):
    connection.close()
    raise SystemExit(7)


def stalled_worker(connection, language, token):
    try:
        time.sleep(60)
    finally:
        connection.close()


class GpuBatchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "gpu"

    def engine(self, target=fake_worker, timeout=10):
        engine = BatchGpuEngine("auto", root=self.root, target=target, timeout=timeout)
        self.addCleanup(engine.close)
        return engine

    def test_idle_unreserved_and_worker_resident_only_during_batch(self):
        engine = self.engine()
        self.assertFalse(status(self.root)["reserved"])
        narrator = acquire("narrator", self.root)
        with self.assertRaises(GpuOwnershipError):
            engine.start()
        release(*narrator)
        engine.start()
        self.assertEqual(status(self.root)["owner"]["role"], "heavy")
        with self.assertRaises(GpuOwnershipError):
            acquire("narrator", self.root)
        self.assertEqual(engine.transcribe(b"\x01\x00" * 16, 0, 1), (Cue(0, 1, "1"),))
        self.assertEqual(engine.transcribe(b"\x01\x00" * 16, 1, 2), (Cue(1, 2, "2"),))
        engine.close()
        self.assertFalse(status(self.root)["reserved"])
        narrator = acquire("narrator", self.root)
        release(*narrator)
        engine.start()
        self.assertEqual(engine.transcribe(b"\x01\x00" * 16, 0, 1), (Cue(0, 1, "1"),))
        engine.close()

    def test_worker_failure_reaps_before_releasing(self):
        engine = self.engine(crashed_worker)
        engine.start()
        with self.assertRaises(GpuBatchError):
            engine.transcribe(b"\x01\x00" * 16, 0, 1)
        self.assertIsNone(engine.process)
        self.assertFalse(status(self.root)["reserved"])
        with self.assertRaises(GpuBatchError):
            engine.transcribe(b"\x01\x00" * 16, 0, 1)

    def test_timeout_including_blocked_send_reaps_worker(self):
        engine = self.engine(stalled_worker, timeout=0.2)
        engine.start()
        with self.assertRaisesRegex(GpuBatchError, "timed out"):
            engine.transcribe(b"\x01\x00" * (16 * 100000), 0, 100000)
        self.assertIsNone(engine.process)
        self.assertFalse(status(self.root)["reserved"])

    def test_response_contract_preserves_cues_and_rejects_invalid_order(self):
        cues = (Cue(1, 2, "First."), Cue(3, 4, "Second."))
        self.assertEqual(decode_cues(encode_cues(cues), 0, 4), cues)
        for raw in (b"{}", b"not JSON", encode_cues(cues[::-1]),
                    encode_cues((Cue(1, 5, "Outside."),))):
            with self.subTest(raw=raw), self.assertRaises(GpuBatchError):
                decode_cues(raw, 0, 4)

    def test_request_bounds(self):
        for pcm, start, end in ((b"", 0, 1), (b"x", 0, 1), (b"x" * 34, 0, 1),
                                (b"xx", True, 1), (b"xx", 0, 300001)):
            with self.subTest(pcm=pcm, start=start, end=end), self.assertRaises(GpuBatchError):
                validate_request(pcm, start, end)


if __name__ == "__main__":
    unittest.main()
