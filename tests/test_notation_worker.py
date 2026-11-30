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

    def relevance_fixture(self):
        from transcriber.contract import MAX_WINDOW_MS
        from transcriber.stem_relevance_store import RelevanceStore
        evidence = WindowEvidence(source(end=MAX_WINDOW_MS), MAX_WINDOW_MS)
        store = RelevanceStore(Path(self.temp.name) / "relevance")
        return evidence, store

    def test_real_recognition_only_worker_preserves_prepared_parent(self):
        from transcriber.background import PreparedSpec
        from transcriber.notation_window import SourceWindow
        from transcriber.stem_relevance import observe_window
        evidence, _ = self.relevance_fixture()
        spec = evidence.current.spec
        current = SourceWindow(PreparedSpec(spec.identity, spec.start_ms, spec.end_ms,
                                            spec.profile, "d" * 64), evidence.current.window)
        evidence = WindowEvidence(current, evidence.duration_ms)
        seen = []
        self.assertIsNone(supervise(evidence, evidence.binding(RENDERER), lambda: False,
                                    self.lock.fileno(), on_observation=seen.append, recognition_only=True))
        self.assertEqual(seen, [observe_window(evidence)])
        self.assertEqual(seen[0].strong_count, 1)
        self.assertEqual(seen[0].scope.parent_id, "d" * 64)

    def test_renderer_failure_preserves_completed_recognition(self):
        from transcriber.stem_relevance import BookScope, observe_matches
        evidence, store = self.relevance_fixture()
        def execute(evidence, binding, cancelled, fd, *, on_observation):
            def fail(formulas):
                raise RuntimeError("renderer failed after recognition")
            return build_window(evidence, binding, render=fail,
                                on_recognized=lambda matches: on_observation(observe_matches(evidence, matches)))
        with self.assertRaisesRegex(RuntimeError, "renderer failed"):
            prepare_supervised(evidence, self.cache, RunControl(), self.lock.fileno(),
                               identity=lambda: RENDERER, execute=execute, relevance_store=store,
                               sampler=lambda: SimpleNamespace(available=REQUIRED_AVAILABLE_BYTES))
        rows = store.observations(BookScope.from_evidence(evidence))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].strong_count, 1)

    def test_cache_hit_backfills_without_rendering_then_reuses_observation(self):
        from transcriber.stem_relevance import BookScope
        from transcriber.notation_window import prepare_window
        from test_notation_window import image
        evidence, store = self.relevance_fixture()
        value, _ = prepare_window(evidence, self.cache, identity=lambda: RENDERER,
                                  render=lambda formulas: {tex: (image(), None) for tex in formulas})
        execute = Mock(wraps=supervise)
        kwargs = dict(identity=lambda: RENDERER, execute=execute, relevance_store=store,
                      sampler=lambda: SimpleNamespace(available=REQUIRED_AVAILABLE_BYTES))
        for _ in range(2):
            self.assertEqual(prepare_supervised(evidence, self.cache, RunControl(), self.lock.fileno(),
                                                **kwargs), (value, True))
        self.assertEqual(execute.call_count, 1)
        self.assertTrue(execute.call_args.kwargs["recognition_only"])
        self.assertEqual(store.get(BookScope.from_evidence(evidence), 0).strong_count, 1)

    def test_cancelled_revoked_or_changed_evidence_not_published(self):
        from transcriber.contract import Cue
        from transcriber.stem_relevance import BookScope, observe_window
        evidence, store = self.relevance_fixture()
        changed = WindowEvidence(source(end=evidence.duration_ms,
                                       cues=(Cue(2000, 4000, "Ordinary narration."),)), evidence.duration_ms)
        for mode in ("cancelled", "revoked", "changed"):
            control = RunControl()
            allowed = [True]
            def execute(evidence, binding, cancelled, fd, *, on_observation):
                if mode == "cancelled":
                    control.cancel()
                if mode == "revoked":
                    allowed[0] = False
                on_observation(observe_window(evidence))
                raise RuntimeError("render failed")
            with self.subTest(mode=mode), self.assertRaises((InterruptedError, RuntimeError)):
                prepare_supervised(evidence, self.cache, control, self.lock.fileno(),
                                   identity=lambda: RENDERER, execute=execute, relevance_store=store,
                                   current_evidence=lambda: changed if mode == "changed" else evidence,
                                   publish_allowed=lambda: allowed[0],
                                   sampler=lambda: SimpleNamespace(available=REQUIRED_AVAILABLE_BYTES))
            self.assertEqual(store.observations(BookScope.from_evidence(evidence)), ())

    def test_store_failure_does_not_break_existing_notation(self):
        from transcriber.notation_window import prepare_window
        from test_notation_window import image
        evidence, store = self.relevance_fixture()
        value, _ = prepare_window(evidence, self.cache, identity=lambda: RENDERER,
                                  render=lambda formulas: {tex: (image(), None) for tex in formulas})
        with patch.object(store, "get", side_effect=OSError("storage unavailable")):
            self.assertEqual(prepare_supervised(evidence, self.cache, RunControl(), self.lock.fileno(),
                                                identity=lambda: RENDERER, relevance_store=store), (value, True))
