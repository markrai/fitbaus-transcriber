import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from transcriber.notation_cache import NotationCache
from transcriber.notation_window import WindowEvidence, build_window
from transcriber.notation_worker import (NotationWorkerError, REQUIRED_AVAILABLE_BYTES,
                                        decode_request, encode_request, prepare_supervised, supervise,
                                        worker_environment)
from transcriber.runner import RunControl
from test_notation_window import RENDERER, source


class NotationWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cache = NotationCache(Path(self.temp.name))
        self.lock = tempfile.TemporaryFile()
        self.addCleanup(self.lock.close)
        self.evidence = WindowEvidence(source(cues=()), 10000)
        self.binding = self.evidence.binding(RENDERER)

    def test_request_preserves_exact_neighbor_evidence(self):
        e = WindowEvidence(source(10000, 20000), 30000, preceding=source(0, 10000, ()),
                           following=source(20000, 30000, ()))
        binding = e.binding(RENDERER)
        self.assertEqual(decode_request(encode_request(e, binding)), (e, binding))
        with self.assertRaises(ValueError):
            decode_request(encode_request(e, {**binding, "profile": "base:wrong"}))

    def test_real_empty_window_worker_needs_no_model_or_renderer(self):
        result = supervise(self.evidence, self.binding, lambda: False, self.lock.fileno())
        self.assertEqual(result, build_window(self.evidence, self.binding))

    def test_worker_environment_excludes_credentials(self):
        with patch.dict(os.environ, {"TRANSCRIBER_TOKEN": "secret", "HF_TOKEN": "secret",
                                     "TRANSCRIBER_SUMMARY_API_KEY": "secret", "NODE_OPTIONS": "secret"}):
            env = worker_environment()
        self.assertFalse(set(env) & {"TRANSCRIBER_TOKEN", "HF_TOKEN",
                                     "TRANSCRIBER_SUMMARY_API_KEY", "NODE_OPTIONS"})

    def test_deadline_and_invalid_output_fail_closed(self):
        for code, message, timeout in (
            ("import time; time.sleep(30)", "notation_worker_timeout", 0.2),
            ("print('not json')", "notation_worker_invalid_output", 5),
            ("raise SystemExit(1)", "notation_worker_failed", 5),
            ("import sys; sys.stdout.write('x' * (4 * 1024 * 1024 + 1))",
             "notation_worker_output_limit", 5),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(NotationWorkerError, message):
                supervise(self.evidence, self.binding, lambda: False, self.lock.fileno(),
                          timeout=timeout, command=[sys.executable, "-c", code])

    def test_cancellation_interrupts_running_process(self):
        started = time.monotonic()
        with self.assertRaises(InterruptedError):
            supervise(self.evidence, self.binding, lambda: time.monotonic() - started > 0.2,
                      self.lock.fileno(), command=[sys.executable, "-c", "import time; time.sleep(30)"])
        self.assertLess(time.monotonic() - started, 5)

    def test_spawn_failure_is_distinct_from_cancellation(self):
        with patch("transcriber.notation_worker.subprocess.Popen", side_effect=OSError("spawn failed")):
            with self.assertRaisesRegex(NotationWorkerError, "notation_worker_unavailable"):
                supervise(self.evidence, self.binding, lambda: False, self.lock.fileno())

    def test_already_cancelled_does_not_spawn(self):
        with patch("transcriber.notation_worker.subprocess.Popen") as spawn:
            with self.assertRaises(InterruptedError):
                supervise(self.evidence, self.binding, lambda: True, self.lock.fileno())
            spawn.assert_not_called()

    def test_resources_fail_closed_and_cache_hit_does_not_spawn(self):
        execute = Mock(return_value=build_window(self.evidence, self.binding))
        for available in (None, REQUIRED_AVAILABLE_BYTES - 1):
            with self.assertRaisesRegex(NotationWorkerError, "notation_resources_unavailable"):
                prepare_supervised(self.evidence, self.cache, RunControl(), self.lock.fileno(),
                                   identity=lambda: RENDERER,
                                   sampler=lambda: SimpleNamespace(available=available), execute=execute)
        execute.assert_not_called()
        kwargs = {"identity": lambda: RENDERER, "execute": execute,
                  "sampler": lambda: SimpleNamespace(available=REQUIRED_AVAILABLE_BYTES)}
        result, reused = prepare_supervised(self.evidence, self.cache, RunControl(), self.lock.fileno(), **kwargs)
        self.assertFalse(reused)
        kwargs["sampler"] = lambda: SimpleNamespace(available=0)
        self.assertEqual(prepare_supervised(self.evidence, self.cache, RunControl(), self.lock.fileno(), **kwargs),
                         (result, True))
        self.assertEqual(execute.call_count, 1)

    def test_cancelled_output_is_not_published(self):
        control = RunControl()
        def execute(*args):
            control.cancel()
            return build_window(self.evidence, self.binding)
        with self.assertRaises(InterruptedError):
            prepare_supervised(self.evidence, self.cache, control, self.lock.fileno(),
                               identity=lambda: RENDERER, execute=execute,
                               sampler=lambda: SimpleNamespace(available=REQUIRED_AVAILABLE_BYTES))
        from transcriber.notation_window import digest
        from transcriber.visual_delivery import canonical
        self.assertIsNone(self.cache.get(digest(canonical(self.binding))))

    def test_publication_rechecks_revoked_guard(self):
        allowed = [True]
        def execute(*args):
            allowed[0] = False
            return build_window(self.evidence, self.binding)
        with self.assertRaises(InterruptedError):
            prepare_supervised(self.evidence, self.cache, RunControl(), self.lock.fileno(),
                               identity=lambda: RENDERER, execute=execute,
                               sampler=lambda: SimpleNamespace(available=REQUIRED_AVAILABLE_BYTES),
                               publish_allowed=lambda: allowed[0])
        from transcriber.notation_window import digest
        from transcriber.visual_delivery import canonical
        self.assertIsNone(self.cache.get(digest(canonical(self.binding))))
