import base64
import hashlib
import sqlite3
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import Mock

from transcriber.contract import AudioIdentity, Cue, TranscriptWindow
from transcriber.jobs import Job, JobSpec
from transcriber.notation_cache import NotationCache, NotationCacheError
from transcriber.notation_window import SourceWindow, WindowEvidence, prepare_window
from transcriber.visual_delivery import canonical

IDENTITY = AudioIdentity("library", "book", "a" * 64)
RENDERER = {"policy": "explicit-notation-transparent-f5f5f5/v1",
            "lock_sha256": "b" * 64, "worker_sha256": "c" * 64}


def source(start=0, end=10000, cues=None, profile="tiny:test", identity=IDENTITY):
    if cues is None:
        cues = (Cue(start + 2000, start + 4000, "The square root of 5."),)
    return SourceWindow(JobSpec(identity, start, end, profile),
                        TranscriptWindow(identity, start, end, cues))


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def image():
    raw = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(b"\0\xf5\xf5\xf5\xff")) + chunk(b"IEND", b""))
    return {"png_sha256": hashlib.sha256(raw).hexdigest(), "width": 1, "height": 1,
            "size": len(raw), "payload_base64": base64.b64encode(raw).decode("ascii")}


class NotationWindowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.cache = NotationCache(self.directory)
        self.render = Mock(side_effect=lambda formulas: {tex: (image(), None) for tex in formulas})

    def prepare(self, evidence, **kwargs):
        return prepare_window(evidence, self.cache, render=self.render, identity=lambda: RENDERER, **kwargs)

    def test_ready_transcript_exact_source_and_persistent_cache(self):
        w = source()
        job = Job(w.spec, "ready", 0, None, canonical(w.window.to_json()).decode("ascii"))
        self.assertEqual(SourceWindow.from_job(job), w)
        e = WindowEvidence(w, 10000)
        result, reused = self.prepare(e)
        self.assertFalse(reused)
        self.assertEqual(result["annotations"][0]["latex"], r"\sqrt{5}")
        self.assertEqual(result["annotations"][0]["spans"][0]["source_text"], "square root of 5")
        self.cache = NotationCache(self.directory)
        self.assertEqual(self.prepare(e), (result, True))
        self.render.assert_called_once_with([r"\sqrt{5}"])

    def test_models_and_changed_text_cannot_reuse_annotation(self):
        for profile in ("tiny:test", "base:test", "small:test", "large-v3:test"):
            result, reused = self.prepare(WindowEvidence(source(profile=profile), 10000))
            self.assertFalse(reused)
            self.assertEqual(result["binding"]["profile"], profile)
        changed = source(cues=(Cue(2000, 4000, "The square root of 6."),))
        result, reused = self.prepare(WindowEvidence(changed, 10000))
        self.assertFalse(reused)
        self.assertEqual(result["annotations"][0]["latex"], r"\sqrt{6}")
        self.assertEqual(self.render.call_count, 5)

    def test_missing_neighbor_does_not_equal_known_empty_neighbor(self):
        current = source(0, 10000, (Cue(8000, 10000, "x squared"),))
        missing, _ = self.prepare(WindowEvidence(current, 20000))
        self.assertEqual(missing["annotations"], [])
        self.assertEqual(missing["summary"]["withheld_reasons"], {"missing_neighbor": 1})
        self.render.assert_not_called()
        ready, reused = self.prepare(WindowEvidence(current, 20000, following=source(10000, 20000, ())))
        self.assertFalse(reused)
        self.assertEqual(len(ready["annotations"]), 1)
        continuation = source(10000, 20000, (Cue(10000, 12000, "plus 2."),))
        withheld, reused = self.prepare(WindowEvidence(current, 20000, following=continuation))
        self.assertFalse(reused)
        self.assertEqual(withheld["annotations"], [])

    def test_invalid_neighbor_rejected(self):
        with self.assertRaises(ValueError):
            WindowEvidence(source(), 20000, following=source(10000, 20000, (), profile="base:test"))
        with self.assertRaises(ValueError):
            WindowEvidence(source(), 20000, following=source(11000, 20000, ()))

    def test_empty_window_persisted_without_rendering(self):
        e = WindowEvidence(source(cues=()), 10000)
        value, reused = self.prepare(e)
        self.assertFalse(reused)
        self.assertEqual(value["annotations"], [])
        self.assertEqual(self.prepare(e), (value, True))
        self.render.assert_not_called()

    def test_renderer_failure_not_cached_and_cancelled_work_not_committed(self):
        e = WindowEvidence(source(), 10000)
        self.render.side_effect = lambda formulas: {tex: (None, "tex_render_failed") for tex in formulas}
        self.assertFalse(self.prepare(e)[1])
        self.assertFalse(self.prepare(e)[1])
        self.render.side_effect = lambda formulas: {tex: (image(), None) for tex in formulas}
        def cancelled():
            return self.render.call_count >= 3
        with self.assertRaises(InterruptedError):
            self.prepare(e, cancelled=cancelled)
        self.assertFalse(self.prepare(e)[1])

    def test_cache_eviction_and_corruption(self):
        self.cache = NotationCache(self.directory, max_entries=1)
        e1 = WindowEvidence(source(), 10000)
        e2 = WindowEvidence(source(profile="base:test"), 10000)
        self.prepare(e1)
        self.prepare(e2)
        self.assertFalse(self.prepare(e1)[1])
        with sqlite3.connect(self.cache.path) as db:
            db.execute("UPDATE entries SET sha256='bad'")
        with self.assertRaises(NotationCacheError):
            self.prepare(e1)

    def test_renderer_identity_change_invalidates_cache(self):
        e = WindowEvidence(source(), 10000)
        self.prepare(e)
        updated = {**RENDERER, "lock_sha256": "d" * 64}
        value, reused = prepare_window(e, self.cache, render=self.render, identity=lambda: updated)
        self.assertFalse(reused)
        self.assertEqual(value["binding"]["policy"]["renderer"], updated)
        self.assertEqual(self.render.call_count, 2)

    def test_ambiguous_image_identity_not_cached(self):
        e = WindowEvidence(source(cues=(Cue(2000, 3000, "x squared."),
                                        Cue(4000, 5000, "y squared."))), 10000)
        value, reused = self.prepare(e)
        self.assertFalse(reused)
        self.assertEqual(value["annotations"], [])
        self.assertEqual(value["pngs"], [])
        self.assertEqual(value["summary"]["withheld_reasons"], {"ambiguous_png_identity": 2})
        self.assertFalse(self.prepare(e)[1])

    def test_missing_preceding_neighbor_is_not_a_book_boundary(self):
        e = WindowEvidence(source(10000, 20000, (Cue(10000, 12000, "x squared."),)), 20000)
        value, _ = self.prepare(e)
        self.assertEqual(value["summary"]["withheld_reasons"], {"missing_neighbor": 1})
        value, reused = self.prepare(WindowEvidence(e.current, 20000, preceding=source(0, 10000, ())))
        self.assertFalse(reused)
        self.assertEqual(len(value["annotations"]), 1)
