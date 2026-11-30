import base64
import hashlib
import json
import subprocess
import unittest
from unittest.mock import patch

from transcriber.stem import notation_render as renderer
from transcriber.stem.svg_validation import VectorRejected, svg


class StemRendererTests(unittest.TestCase):
    def test_empty_invalid_and_over_budget_batches_never_start_worker(self):
        with patch.object(renderer, "batch") as worker:
            worker.return_value = {}
            self.assertEqual(renderer.render_batch([]), {})
            worker.reset_mock()
            for formulas in ([r"\href{x}{y}"], ["é"], ["x", "x"], ["x"] * 17, [None], "x"):
                with self.subTest(formulas=formulas), self.assertRaises(ValueError):
                    renderer.render_batch(formulas)
            worker.assert_not_called()

    def test_single_flight_and_release_on_failure(self):
        with renderer._RENDER_LOCK:
            with self.assertRaisesRegex(RuntimeError, "busy"):
                renderer.render_batch(["x"])
        with patch.object(renderer, "batch", side_effect=RuntimeError("worker failed")):
            with self.assertRaisesRegex(RuntimeError, "worker failed"):
                renderer.render_batch(["x"])
        self.assertEqual(renderer.render_batch([]), {})

    def test_worker_timeout_is_bounded_and_malformed_reply_fails_closed(self):
        key = hashlib.sha256(b"x").hexdigest()
        requests = [{"id": key, "value": "x"}]
        with patch.object(renderer.subprocess, "run", side_effect=subprocess.TimeoutExpired("node", 60)):
            self.assertEqual(renderer.batch("tex", requests), {key: {"error": "renderer_timeout"}})
        for raw in (b"not json", b"{}", json.dumps({"id": "wrong", "value": "x"}).encode()):
            with patch.object(renderer.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, raw)):
                with self.assertRaises(RuntimeError):
                    renderer.batch("tex", requests)

    def test_svg_rejects_active_markup(self):
        for child in ('<script>bad()</script>', '<image href="https://example.invalid/x"/>',
                      '<path d="M0 0L1 1" onclick="bad()"/>', '<use href="#x"/>'):
            raw = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
                   + child + '</svg>').encode()
            with self.subTest(child=child), self.assertRaises(VectorRejected):
                svg(raw, generated=True)

    def test_transparent_svg_validates_and_recolors(self):
        raw = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000"><path fill="currentColor" d="M0 0L10 10"/></svg>'
        output = renderer.transparent_svg(raw)
        self.assertIn("#f5f5f5", output)
        self.assertIn('width="32"', output)

    def test_render_failure_returns_plain_text_fallback_reason(self):
        key = hashlib.sha256(b"x").hexdigest()
        def batch(mode, requests):
            if mode == "tex":
                return {key: {"error": "renderer_timeout"}}
            self.assertEqual(requests, [])
            return {}
        with patch.object(renderer, "batch", side_effect=batch):
            self.assertEqual(renderer.render_batch(["x"]), {"x": (None, "tex_render_failed")})
