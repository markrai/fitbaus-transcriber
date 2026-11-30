from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
import unittest

from transcriber.contract import AudioIdentity, MAX_WINDOW_MS
from transcriber.stem_relevance import BookScope, WindowObservation, Relevance, classify
from transcriber.stem_relevance_store import RelevanceStore, RelevanceStoreError

W = MAX_WINDOW_MS
SCOPE = BookScope(AudioIdentity("home", "book", "a" * 64), "tiny:test:en", 4 * W)


def row(scope=SCOPE, start=0, **changes):
    return replace(WindowObservation(scope, start, start + W, "b" * 64, "c" * 64,
                                     True, 0, 0, 0, 500, 240000), **changes)


class RelevanceStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.store = RelevanceStore(self.path)

    def test_restart_and_idempotent_authoritative_replacement(self):
        initial = row(strong_count=4)
        self.store.put(initial)
        self.store.put(initial)
        self.assertEqual(RelevanceStore(self.path).observations(SCOPE), (initial,))
        changed = replace(initial, window_sha256="d" * 64, context_sha256="e" * 64, strong_count=1)
        self.store.put(changed)
        self.assertEqual(self.store.get(SCOPE, 0), changed)
        self.assertEqual(classify(SCOPE, self.store.observations(SCOPE)).strong_count, 1)

    def test_exact_profile_revision_parent_and_book_scope(self):
        scopes = (SCOPE, replace(SCOPE, profile="base:test:en"),
                  replace(SCOPE, parent_id="f" * 64),
                  replace(SCOPE, identity=AudioIdentity("home", "book", "d" * 64)),
                  replace(SCOPE, identity=AudioIdentity("other", "book", "a" * 64)))
        for index, scope in enumerate(scopes):
            self.store.put(row(scope, strong_count=index))
        for index, scope in enumerate(scopes):
            self.assertEqual(self.store.get(scope, 0).strong_count, index)
            self.assertEqual(len(self.store.observations(scope)), 1)

    def test_eviction_removes_whole_old_scope(self):
        store = RelevanceStore(self.path, max_scopes=2, max_rows=3)
        second = replace(SCOPE, profile="base:test:en")
        third = replace(SCOPE, profile="small:test:en")
        store.put(row())
        store.put(row(start=W))
        store.put(row(second))
        store.put(row(third))
        self.assertEqual(store.observations(SCOPE), ())
        self.assertEqual(store.observations(second), (row(second),))
        self.assertEqual(store.observations(third), (row(third),))

    def test_quota_failure_rolls_back_current_scope(self):
        store = RelevanceStore(self.path, max_rows=1)
        store.put(row())
        with self.assertRaisesRegex(RelevanceStoreError, "relevance_storage_limit"):
            store.put(row(start=W))
        self.assertEqual(store.observations(SCOPE), (row(),))

    def test_corrupt_payload_fails_closed(self):
        self.store.put(row())
        with sqlite3.connect(self.store.path) as db:
            db.execute("UPDATE observations SET checksum='bad'")
        with self.assertRaisesRegex(RelevanceStoreError, "relevance_storage_corrupt"):
            self.store.get(SCOPE, 0)
        with self.assertRaisesRegex(RelevanceStoreError, "relevance_storage_corrupt"):
            self.store.observations(SCOPE)
