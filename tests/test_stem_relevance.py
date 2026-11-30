from dataclasses import replace
import unittest
from unittest.mock import patch

from transcriber.background import PreparedSpec
from transcriber.contract import AudioIdentity, Cue, MAX_WINDOW_MS, TranscriptWindow
from transcriber.jobs import JobSpec
from transcriber.notation_window import SourceWindow, WindowEvidence
from transcriber.stem_relevance import (BookScope, MAX_OBSERVATIONS, Relevance, WindowObservation,
                                        classify, observe_window)

IDENTITY = AudioIdentity("library", "book", "a" * 64)
W = MAX_WINDOW_MS
PROFILE = "tiny:test:en"


class StemRelevanceTests(unittest.TestCase):
    def scope(self, count=10, **kwargs):
        return BookScope(IDENTITY, PROFILE, count * W, **kwargs)

    def row(self, scope, index, **kwargs):
        values = dict(scope=scope, start_ms=index * W, end_ms=min((index + 1) * W, scope.duration_ms),
                      window_sha256="a" * 64, context_sha256="b" * 64, boundary_complete=True,
                      strong_count=0, weak_count=0, withheld_count=0, spoken_words=500, spoken_ms=250000)
        values.update(kwargs)
        return WindowObservation(**values)

    def source(self, index, text=(), parent=None, profile=PROFILE):
        start = index * W
        cues = tuple(Cue(start + 2000 + 4000 * i, start + 4000 + 4000 * i, phrase)
                     for i, phrase in enumerate(text))
        spec = (JobSpec(IDENTITY, start, start + W, profile) if parent is None else
                PreparedSpec(IDENTITY, start, start + W, profile, parent))
        return SourceWindow(spec, TranscriptWindow(IDENTITY, start, start + W, cues))

    def test_real_recognition_evidence_without_renderer(self):
        phrases = ("The square root of 5.", "The value of pi is important.",
                   "Einstein's equation E=mc² is famous.", "We walked one hundred miles.")
        evidence = WindowEvidence(self.source(0, phrases), W)
        with patch("transcriber.notation_window.render_batch", side_effect=AssertionError("unexpected render")):
            row = observe_window(evidence)
        self.assertEqual((row.strong_count, row.weak_count, row.withheld_count), (2, 1, 0))
        self.assertTrue(row.boundary_complete)
        self.assertGreater(row.spoken_words, 10)
        self.assertEqual(row.spoken_ms, 8000)
        self.assertEqual(row.window_sha256, evidence.current.sha256)

    def test_prose_numbers_and_silence_are_not_math(self):
        phrases = ("We walk two times a day.", "Beta testing.", "We walked one hundred miles.",
                   "The temperature is 90 degrees.", "One half of the audience left.",
                   "An ordinary story about infinity.")
        row = observe_window(WindowEvidence(self.source(0, phrases), W))
        self.assertEqual((row.strong_count, row.weak_count), (0, 0))
        silent = observe_window(WindowEvidence(self.source(0), W))
        self.assertFalse(silent.negative_eligible)
        self.assertEqual(silent.spoken_words, 0)

    def test_high_requires_repeated_distributed_strong_evidence(self):
        scope = self.scope()
        rows = [self.row(scope, 0, strong_count=4), self.row(scope, 4, strong_count=3),
                self.row(scope, 8, weak_count=1)]
        self.assertEqual(classify(scope, rows).classification, Relevance.HIGH)
        for incomplete in (rows[:2], [*rows[:2], self.row(scope, 8)],
                           [self.row(scope, i, weak_count=8) for i in range(3)],
                           [self.row(scope, 0, strong_count=8)]):
            self.assertEqual(classify(scope, incomplete).classification, Relevance.UNCERTAIN)
        self.assertEqual(classify(scope, rows + rows).observed_windows, 3)
        self.assertEqual(classify(scope, rows + rows).strong_count, 7)

    def test_low_requires_coverage_language_and_speech(self):
        scope = self.scope()
        rows = [self.row(scope, i) for i in range(10)]
        self.assertEqual(classify(scope, rows, english_confirmed=True).classification, Relevance.VERY_LOW)
        self.assertEqual(classify(scope, rows).classification, Relevance.UNCERTAIN)
        self.assertEqual(classify(scope, rows[:2], english_confirmed=True).classification, Relevance.UNCERTAIN)
        self.assertEqual(classify(scope, rows[:7], english_confirmed=True).classification, Relevance.UNCERTAIN)
        self.assertEqual(classify(scope, [replace(r, spoken_ms=0, spoken_words=0) for r in rows],
                                  english_confirmed=True).classification, Relevance.UNCERTAIN)
        self.assertEqual(classify(scope, [replace(r, spoken_words=10) for r in rows],
                                  english_confirmed=True).classification, Relevance.UNCERTAIN)

    def test_low_requires_distribution_and_negligible_weak_evidence(self):
        scope = self.scope()
        rows = [self.row(scope, i) for i in range(10)]
        self.assertEqual(classify(scope, rows[:8], english_confirmed=True).classification, Relevance.UNCERTAIN)
        distributed = [r for i, r in enumerate(rows) if i not in (1, 8)]
        self.assertEqual(classify(scope, distributed, english_confirmed=True).classification, Relevance.VERY_LOW)
        weak = [replace(rows[0], weak_count=2), *rows[1:]]
        self.assertEqual(classify(scope, weak, english_confirmed=True).classification, Relevance.VERY_LOW)
        self.assertEqual(classify(scope, [replace(rows[0], weak_count=3), *rows[1:]],
                                  english_confirmed=True).classification, Relevance.UNCERTAIN)
        self.assertEqual(classify(scope, [replace(rows[0], strong_count=1), *rows[1:]],
                                  english_confirmed=True).classification, Relevance.UNCERTAIN)

    def test_conflicting_observations_do_not_inflate_coverage_or_counts(self):
        scope = self.scope()
        rows = [self.row(scope, i) for i in range(10)]
        changed = replace(rows[0], window_sha256="c" * 64, strong_count=8)
        for ordering in (rows + [changed], [changed] + rows):
            result = classify(scope, ordering, english_confirmed=True)
            self.assertEqual(result.classification, Relevance.UNCERTAIN)
            self.assertEqual(result.conflicting_windows, 1)
            self.assertEqual(result.observed_ms, 9 * W)
            self.assertEqual(result.strong_count, 0)

    def test_missing_neighbor_not_negative_evidence_and_uncertain_match_withheld(self):
        first = self.source(0)
        current = SourceWindow(first.spec, TranscriptWindow(IDENTITY, 0, W,
                               (Cue(W - 2000, W, "x squared"),)))
        missing = observe_window(WindowEvidence(current, 2 * W))
        self.assertFalse(missing.boundary_complete)
        self.assertEqual((missing.strong_count, missing.withheld_count), (0, 1))
        known = observe_window(WindowEvidence(current, 2 * W, following=self.source(1)))
        self.assertTrue(known.boundary_complete)
        self.assertEqual((known.strong_count, known.withheld_count), (1, 0))
        self.assertNotEqual(missing.context_sha256, known.context_sha256)

    def test_mixed_profiles_revisions_and_parents_rejected(self):
        scope = self.scope()
        for other in (replace(scope, profile="base:test:en"),
                      replace(scope, identity=AudioIdentity("library", "book", "b" * 64)),
                      replace(scope, parent_id="d" * 64)):
            with self.assertRaisesRegex(ValueError, "Mixed relevance scope"):
                classify(scope, [self.row(other, 0)])
        with self.assertRaisesRegex(ValueError, "different transcript cohort"):
            observe_window(WindowEvidence(self.source(0, parent="c" * 64), 2 * W,
                                          following=self.source(1, parent="d" * 64)))

    def test_short_and_partial_windows_and_budget(self):
        scope = BookScope(IDENTITY, PROFILE, W + 5000)
        row = self.row(scope, 1, spoken_ms=4000, spoken_words=40)
        self.assertEqual(row.end_ms, W + 5000)
        self.assertEqual(classify(scope, [row], english_confirmed=True).classification, Relevance.UNCERTAIN)
        with self.assertRaises(ValueError):
            replace(row, start_ms=W + 1)
        with self.assertRaises(ValueError):
            replace(row, spoken_ms=5001)
        with self.assertRaises(ValueError):
            replace(row, strong_count=True)
        with self.assertRaises(ValueError):
            replace(scope, policy="obsolete")
        with self.assertRaisesRegex(ValueError, "budget"):
            classify(scope, (row for _ in range(MAX_OBSERVATIONS + 1)))
