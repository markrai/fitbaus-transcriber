import copy
import io
import json
import sqlite3
import threading
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from transcriber.audiobookshelf import SourceConfig, SourceError, parse_manifest
from transcriber.narrator_synthesis import canonical, seal, sha
from transcriber.narrator_source_store import stage, preview, database_path, validate_bundle
from transcriber.workbench.narrator_timing import candidate_windows
from transcriber.narrator_source_publication import publish, withdraw, published_window, UNAVAILABLE, register
from transcriber.server import Handler
from transcriber.workbench.narrator_refined_candidate import make_candidate, provenance, GRANULARITY
from transcriber.workbench.narrator_pause_timing import settings
from transcriber.workbench import narrator_screen_candidate as screen
from transcriber.workbench.narrator_screen_chunks import (
    cuts_for, boundaries, estimates, WINDOW_FRAMES, LEGACY_POLICY, PUNCTUATION_POLICY, POLICY,
)


AUDIO = b"mastered audiobook"
EPUB = b"original source"
SOURCE = SourceConfig("home", "http://abs:13378")


class Remote:
    config = SOURCE

    def __init__(self):
        audio = {"ino": "audio", "metadata": {"size": len(AUDIO), "mtimeMs": 1, "ctimeMs": 1},
                 "startOffset": 0, "duration": 1, "contentUrl": "/api/items/book/file/audio"}
        self.item = {"id": "book", "libraryId": "library", "mediaType": "book",
                     "isInvalid": False, "isMissing": False,
                     "media": {"tracks": [audio], "audioFiles": [copy.deepcopy(audio)],
                               "ebookFile": {"ino": "epub", "metadata": {
                                   "filename": "source.epub", "ext": ".epub", "size": len(EPUB)}}}}
        self.files = {"audio": AUDIO, "epub": EPUB}
        self.reads = []
        self.allowed = True

    def manifest(self, item_id, token):
        if not self.allowed or token != "token":
            raise SourceError("forbidden")
        return parse_manifest(self.config, item_id, self.item)

    def _get(self, path, token):
        if not self.allowed or token != "token":
            raise SourceError("forbidden")
        self.reads.append(path)
        if path.endswith("?expanded=1"):
            raw = canonical(self.item)
        else:
            raw = self.files[path.rsplit("/", 1)[-1]]
        result = io.BytesIO(raw)
        result.headers = SimpleNamespace(get_content_type=lambda: "application/json",
                                         get=lambda key: str(len(raw)) if key == "Content-Length" else None)
        return result

    def _chunks(self, response, limit, deadline):
        yield response.read(limit + 1)


def bundle(remote):
    identity = {"job_id": "1" * 64, "book_id": "2" * 64, "plan_sha256": "3" * 64,
                "source_sha256": sha(EPUB), "m4b_sha256": sha(AUDIO), "m4b_bytes": len(AUDIO),
                "timeline_sha256": "4" * 64, "publication_authorized": False,
                "playback_qualified": False, "text_basis": "intended-source-text"}
    text = "Read this."
    timing = {"duration_frames": 24000, "sample_rate": 24000, "start_frame": 0,
              "basis": "aac-stream-metadata-and-first-packet", "priming_frames": 1024,
              "duration_delta_frames": 0}
    ranges = [{"segment_index": 0, "piece_index": 0, "source_text": text,
               "source_text_sha256": sha(text.encode()), "audio_sha256": "5" * 64,
               "source_start_char": 0, "source_end_char": len(text),
               "start_frame": 0, "end_frame": 24000,
               "untrimmed_start_frame": 0, "untrimmed_end_frame": 24000}]
    candidate = seal({**identity, "schema": "fitbaus.narrator-source-window-candidate/v3",
                      "timing_granularity": "accepted-piece", "timing": timing,
                      "piece_ranges": ranges,
                      "windows": candidate_windows({"segments": []}, timing, ranges=ranges)}, "candidate_sha256")
    proof = seal({**identity, "schema": "fitbaus.narrator-source-revision-binding/v1",
                  "project_id": "6" * 64, "candidate_sha256": candidate["candidate_sha256"],
                  "remote_audio_verified": True, "remote_primary_epub_verified": True,
                  "source_address_sha256": sha(canonical(SOURCE.base_url)),
                  "manifest": remote.manifest("book", "token").to_json(),
                  "library_id": "library", "candidate_duration_ms": 1000, "duration_delta_ms": 0},
                 "binding_sha256")
    return {"binding": proof, "candidate": candidate}


class NarratorSourceStoreTests(unittest.TestCase):
    def setUp(self):
        self.remote = Remote()
        self.value = bundle(self.remote)
        self.ident = self.value["binding"]["binding_sha256"]
        self.revision = self.value["binding"]["manifest"]["audio_revision"]
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def stage(self):
        return stage(self.root, self.remote, "token", canonical(self.value), self.ident)

    def preview(self):
        return preview(self.root, self.remote, "token", "book", self.revision, 0, 1000)

    def test_register_publishes_exact_revision_and_reuses_same_bundle(self):
        raw = canonical(self.value)
        value = register(self.root, self.remote, "token", raw, self.ident)
        self.assertTrue(value["publication_authorized"])
        self.assertEqual(value["audio_revision"], self.revision)
        self.assertTrue(register(self.root, self.remote, "token", raw, self.ident)["reused"])
        result = published_window(self.root, self.remote, "token", "book", self.revision, 0, 1000)
        self.assertEqual(result["window"]["cues"], [{"start_ms": 0, "end_ms": 1000, "text": "Read this."}])
        self.remote.allowed = False
        with self.assertRaises(SourceError):
            published_window(self.root, self.remote, "token", "book", self.revision, 0, 1000)

    def crossing_fixture(self, crossing=True):
        for key in ("tracks", "audioFiles"):
            self.remote.item["media"][key][0]["duration"] = 330
        value = bundle(self.remote)
        base = value["candidate"]
        edges = [0, 55, 110, 165, 220, 275, 310, 330] if crossing else [0, 55, 110, 165, 220, 275, 300, 330]
        text = "Repeated passage."
        ranges = []
        for index, (start, end) in enumerate(zip(edges, edges[1:])):
            ranges.append({"segment_index": index, "piece_index": 0,
                           "source_text": text, "source_text_sha256": sha(text.encode()),
                           "audio_sha256": "5" * 64, "source_start_char": index * len(text),
                           "source_end_char": (index + 1) * len(text),
                           "start_frame": start * 24000, "end_frame": end * 24000,
                           "untrimmed_start_frame": start * 24000, "untrimmed_end_frame": end * 24000})
        base["timing"]["duration_frames"] = 330 * 24000
        base["piece_ranges"] = ranges
        base["windows"] = candidate_windows({}, base["timing"], ranges=ranges)
        base = seal({k: v for k, v in base.items() if k != "candidate_sha256"}, "candidate_sha256")
        proof = seal({**{k: v for k, v in value["binding"].items() if k != "binding_sha256"},
                      "candidate_sha256": base["candidate_sha256"],
                      "candidate_duration_ms": 330000}, "binding_sha256")
        self.value = {"binding": proof, "candidate": base}
        self.ident = proof["binding_sha256"]
        self.revision = proof["manifest"]["audio_revision"]

    def crossing_window(self, start):
        return published_window(self.root, self.remote, "token", "book", self.revision,
                                start, min(start + 300000, 330000))

    def test_crossing_passage_keeps_original_bounds_without_changing_window_contract(self):
        self.crossing_fixture()
        raw = canonical(self.value)
        register(self.root, self.remote, "token", raw, self.ident)
        left, right = self.crossing_window(0), self.crossing_window(300000)
        self.assertEqual(left["passage_bounds"], [{"cue_index": 5, "start_ms": 275000, "end_ms": 310000}])
        self.assertEqual(right["passage_bounds"], [{"cue_index": 0, "start_ms": 275000, "end_ms": 310000}])
        self.assertEqual(left["window"]["cues"][-1]["end_ms"], 300000)
        self.assertEqual(right["window"]["cues"][0]["start_ms"], 300000)
        self.assertEqual(right["window"]["cues"][0]["text"], left["window"]["cues"][-1]["text"])
        self.assertTrue(register(self.root, self.remote, "token", raw, self.ident)["reused"])

    def test_repeated_text_at_exact_window_boundary_is_not_a_crossing(self):
        self.crossing_fixture(crossing=False)
        register(self.root, self.remote, "token", canonical(self.value), self.ident)
        self.assertNotIn("passage_bounds", self.crossing_window(0))
        self.assertNotIn("passage_bounds", self.crossing_window(300000))

    def test_legacy_publication_reads_and_verified_restage_backfills_without_changing_windows(self):
        self.crossing_fixture()
        raw = canonical(self.value)
        register(self.root, self.remote, "token", raw, self.ident)
        with sqlite3.connect(database_path(self.root)) as db:
            before = db.execute("SELECT * FROM publications").fetchall()
            db.execute("DROP TABLE source_passages")
        old = self.crossing_window(0)
        self.assertNotIn("passage_bounds", old)
        self.assertTrue(register(self.root, self.remote, "token", raw, self.ident)["reused"])
        new = self.crossing_window(0)
        self.assertEqual(old["window"], new["window"])
        self.assertEqual(old["binding_sha256"], new["binding_sha256"])
        self.assertIn("passage_bounds", new)
        with sqlite3.connect(database_path(self.root)) as db:
            self.assertEqual(before, db.execute("SELECT * FROM publications").fetchall())

    def test_corrupt_passage_metadata_fails_closed(self):
        self.crossing_fixture()
        register(self.root, self.remote, "token", canonical(self.value), self.ident)
        with sqlite3.connect(database_path(self.root)) as db:
            db.execute("UPDATE source_passages SET digest=?", ("0" * 64,))
        with self.assertRaisesRegex(ValueError, "Corrupt source passage"):
            self.crossing_window(0)
        wrong = canonical([[275000, 310000, "0" * 64]])
        with sqlite3.connect(database_path(self.root)) as db:
            db.execute("UPDATE source_passages SET result=?,digest=?", (wrong, sha(wrong)))
        with self.assertRaisesRegex(ValueError, "does not match verified window"):
            self.crossing_window(0)

    def test_crossing_bounds_follow_replacement_and_rollback(self):
        from transcriber.narrator_source_upgrade import replace, rollback
        self.crossing_fixture()
        register(self.root, self.remote, "token", canonical(self.value), self.ident)
        base = self.value["candidate"]
        evidence = [{"segment_index": row["segment_index"], "piece_index": row["piece_index"],
                     "source_text_sha256": row["source_text_sha256"], "audio_sha256": row["audio_sha256"],
                     "pauses": [], "cuts": []} for row in base["piece_ranges"]]
        candidate = screen.make_candidate(base, evidence)
        proof = seal({**{k: v for k, v in self.value["binding"].items() if k != "binding_sha256"},
                      "candidate_sha256": candidate["candidate_sha256"],
                      "timing_granularity": screen.GRANULARITY,
                      "refinement_provenance": screen.provenance(candidate)}, "binding_sha256")
        new = {"binding": proof, "candidate": candidate}
        target = proof["binding_sha256"]
        old = self.crossing_window(0)
        replace(self.root, self.remote, "token", canonical(new), target, expected_current=self.ident)
        upgraded = self.crossing_window(0)
        self.assertEqual(upgraded["binding_sha256"], target)
        self.assertEqual(upgraded["passage_bounds"], old["passage_bounds"])
        rollback(self.root, self.remote, "token", "book", self.revision, self.ident, expected_current=target)
        self.assertEqual(self.crossing_window(0), old)
        with sqlite3.connect(database_path(self.root)) as db:
            db.execute("UPDATE source_passages SET digest=? WHERE binding_id=?", ("0" * 64, target))
        with self.assertRaises(ValueError):
            rollback(self.root, self.remote, "token", "book", self.revision, target, expected_current=self.ident)
        self.assertEqual(self.crossing_window(0), old)

    def test_register_refuses_wrong_remote_bytes_before_publication(self):
        self.remote.files["audio"] = b"x" * len(AUDIO)
        with self.assertRaises(SourceError):
            register(self.root, self.remote, "token", canonical(self.value), self.ident)
        self.assertFalse(database_path(self.root).exists())

    def test_screen_candidate_round_trip_and_resealed_cut_rejection(self):
        for key in ("tracks", "audioFiles"):
            self.remote.item["media"][key][0]["duration"] = 8
        value = bundle(self.remote)
        base = value["candidate"]
        row = base["piece_ranges"][0]
        text = "The sun rose. The sun rose."
        row.update(source_text=text, source_text_sha256=sha(text.encode()),
                   source_end_char=len(text), end_frame=192000, untrimmed_end_frame=192000)
        base["timing"]["duration_frames"] = 192000
        base["windows"] = candidate_windows({}, base["timing"], ranges=[row])
        base = seal({k: v for k, v in base.items() if k != "candidate_sha256"}, "candidate_sha256")
        pauses = [[91200, 100800]]
        evidence = [{"segment_index": 0, "piece_index": 0, "source_text_sha256": row["source_text_sha256"],
                     "audio_sha256": row["audio_sha256"], "pauses": pauses, "cuts": cuts_for(row, pauses)}]
        candidate = screen.make_candidate(base, evidence)
        self.assertEqual(len(screen.validate(candidate)), 2)

        def bound(candidate):
            return seal({**{k: v for k, v in value["binding"].items() if k != "binding_sha256"},
                         "candidate_sha256": candidate["candidate_sha256"],
                         "candidate_duration_ms": 8000, "timing_granularity": screen.GRANULARITY,
                         "refinement_provenance": screen.provenance(candidate)}, "binding_sha256")

        proof = bound(candidate)
        receipt = stage(self.root, self.remote, "token",
                        canonical({"binding": proof, "candidate": candidate}), proof["binding_sha256"])
        self.assertEqual(receipt["state"], "staged")
        result = preview(self.root, self.remote, "token", "book", proof["manifest"]["audio_revision"], 0, 8000)
        self.assertEqual("".join(c["text"] for c in result["window"]["cues"]), text)
        candidate["screen_chunk_refinement"]["pieces"][0]["cuts"][0]["cut_frame"] += 1
        candidate = seal({k: v for k, v in candidate.items() if k != "candidate_sha256"}, "candidate_sha256")
        proof = bound(candidate)
        with self.assertRaises(ValueError):
            validate_bundle(canonical({"binding": proof, "candidate": candidate}), proof["binding_sha256"], SOURCE)

    def test_legacy_and_current_acoustic_and_anchored_candidates_remain_valid(self):
        from transcriber import narrator_cached_anchor_candidate as anchored
        for key in ("tracks", "audioFiles"):
            self.remote.item["media"][key][0]["duration"] = 8
        value = bundle(self.remote)
        base = value["candidate"]
        row = base["piece_ranges"][0]
        text = "The " + "quiet forest " * 14 + "waited."
        row.update(source_text=text, source_text_sha256=sha(text.encode()),
                   source_end_char=len(text), end_frame=192000, untrimmed_end_frame=192000)
        base["timing"]["duration_frames"] = 192000
        base["windows"] = candidate_windows({}, base["timing"], ranges=[row])
        base = seal({k: v for k, v in base.items() if k != "candidate_sha256"}, "candidate_sha256")
        center = estimates(row, boundaries(text, policy=LEGACY_POLICY))[0] // WINDOW_FRAMES
        pauses = [[(center - 5) * WINDOW_FRAMES, (center + 5) * WINDOW_FRAMES]]
        evidence = [{"segment_index": 0, "piece_index": 0, "source_text_sha256": row["source_text_sha256"],
                     "audio_sha256": row["audio_sha256"], "pauses": pauses,
                     "cuts": cuts_for(row, pauses, policy=LEGACY_POLICY)}]
        legacy = screen.make_candidate(base, evidence, policy=LEGACY_POLICY)
        current_evidence = [{**evidence[0], "pauses": [], "cuts": []}]
        previous = screen.make_candidate(base, current_evidence, policy=PUNCTUATION_POLICY)
        current = screen.make_candidate(base, current_evidence)
        self.assertEqual(screen.candidate_policy(previous), PUNCTUATION_POLICY)
        self.assertEqual(screen.candidate_policy(legacy), LEGACY_POLICY)
        self.assertEqual(screen.candidate_policy(current), POLICY)
        self.assertEqual(legacy["base_candidate_sha256"], current["base_candidate_sha256"])
        self.assertEqual(len(legacy["windows"][0]["cues"]), 2)
        self.assertEqual(len(current["windows"][0]["cues"]), 1)
        manifest = value["binding"]["manifest"]
        speech = {"manifest": manifest, "profile": "retained-tiny", "windows": []}
        for acoustic in (legacy, previous, current):
            policy = screen.candidate_policy(acoustic)
            refined = anchored.make_candidate(acoustic, speech, manifest)
            self.assertEqual(refined["windows"], acoustic["windows"])
            self.assertEqual(refined["speech_refinement"]["policy"]["acoustic_policy"],
                             screen.settings(policy))
            self.assertEqual(anchored.acoustic_base(refined), acoustic)
            for candidate, module in ((acoustic, screen), (refined, anchored)):
                proof = seal({**{k: v for k, v in value["binding"].items() if k != "binding_sha256"},
                              "candidate_sha256": candidate["candidate_sha256"],
                              "candidate_duration_ms": 8000, "timing_granularity": module.GRANULARITY,
                              "refinement_provenance": module.provenance(candidate)}, "binding_sha256")
                validate_bundle(canonical({"binding": proof, "candidate": candidate}),
                                proof["binding_sha256"], SOURCE)
        forged = copy.deepcopy(legacy)
        forged["screen_chunk_refinement"]["policy"] = screen.settings(POLICY)
        forged = seal({k: v for k, v in forged.items() if k != "candidate_sha256"}, "candidate_sha256")
        with self.assertRaises(ValueError):
            screen.validate(forged)

    def upgrade_fixture(self):
        for key in ("tracks", "audioFiles"):
            self.remote.item["media"][key][0]["duration"] = 8
        original = bundle(self.remote)
        base = original["candidate"]
        row = base["piece_ranges"][0]
        text = "The sun rose. The sun rose."
        row.update(source_text=text, source_text_sha256=sha(text.encode()),
                   source_end_char=len(text), end_frame=192000, untrimmed_end_frame=192000)
        base["timing"]["duration_frames"] = 192000
        base["windows"] = candidate_windows({}, base["timing"], ranges=[row])
        base = seal({k: v for k, v in base.items() if k != "candidate_sha256"}, "candidate_sha256")

        def binding(candidate, **extra):
            return seal({**{k: v for k, v in original["binding"].items() if k != "binding_sha256"},
                         "candidate_sha256": candidate["candidate_sha256"],
                         "candidate_duration_ms": 8000, **extra}, "binding_sha256")

        old = {"binding": binding(base), "candidate": base}
        pauses = [[91200, 100800]]
        evidence = [{"segment_index": 0, "piece_index": 0, "source_text_sha256": row["source_text_sha256"],
                     "audio_sha256": row["audio_sha256"], "pauses": pauses, "cuts": cuts_for(row, pauses)}]
        candidate = screen.make_candidate(base, evidence)
        new = {"binding": binding(candidate, timing_granularity=screen.GRANULARITY,
                                  refinement_provenance=screen.provenance(candidate)), "candidate": candidate}
        self.ident = old["binding"]["binding_sha256"]
        self.revision = old["binding"]["manifest"]["audio_revision"]
        register(self.root, self.remote, "token", canonical(old), self.ident)
        return old, new

    def upgrade(self, new, expected=None):
        from transcriber.narrator_source_upgrade import replace
        return replace(self.root, self.remote, "token", canonical(new), new["binding"]["binding_sha256"],
                       expected_current=expected or self.ident)

    def visible_upgrade(self):
        return published_window(self.root, self.remote, "token", "book", self.revision, 0, 8000)

    def test_upgrade_and_rollback_retain_both_generations(self):
        from transcriber.narrator_source_upgrade import rollback
        old, new = self.upgrade_fixture()
        previous = self.visible_upgrade()
        target = new["binding"]["binding_sha256"]
        receipt = self.upgrade(new)
        self.assertEqual(receipt["previous_binding_sha256"], self.ident)
        current = self.visible_upgrade()
        self.assertEqual(current["binding_sha256"], target)
        self.assertEqual(len(current["window"]["cues"]), 2)
        self.assertTrue(self.upgrade(new)["reused"])
        def revert():
            return rollback(self.root, self.remote, "token", "book", self.revision, self.ident,
                            expected_current=target)
        self.assertFalse(revert()["reused"])
        self.assertEqual(self.visible_upgrade(), previous)
        self.assertTrue(revert()["reused"])
        rollback(self.root, self.remote, "token", "book", self.revision, target, expected_current=self.ident)
        self.assertEqual(self.visible_upgrade(), current)

    def test_upgrade_stale_expected_and_wrong_remote_preserve_current(self):
        old, new = self.upgrade_fixture()
        before = self.visible_upgrade()
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.upgrade(new, "9" * 64)
        self.remote.files["audio"] = b"x" * len(AUDIO)
        with self.assertRaises(SourceError):
            self.upgrade(new)
        self.remote.files["audio"] = AUDIO
        self.assertEqual(self.visible_upgrade(), before)

    def test_upgrade_transaction_failure_preserves_current_and_quota(self):
        from transcriber import narrator_source_upgrade as upgrade
        old, new = self.upgrade_fixture()
        before = self.visible_upgrade()
        with patch.object(upgrade, "MAX_BOOKS", 1):
            with self.assertRaisesRegex(ValueError, "quota"):
                self.upgrade(new)
        original = upgrade.activate
        def fail(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("injected transaction failure")
        with patch.object(upgrade, "activate", side_effect=fail):
            with self.assertRaises(RuntimeError):
                self.upgrade(new)
        self.assertEqual(self.visible_upgrade(), before)
        self.assertFalse(self.upgrade(new)["reused"])

    def test_rollback_refuses_corrupt_archive(self):
        from transcriber.narrator_source_upgrade import rollback
        old, new = self.upgrade_fixture()
        target = self.upgrade(new)["binding_sha256"]
        before = self.visible_upgrade()
        with sqlite3.connect(database_path(self.root)) as db:
            db.execute("DELETE FROM source_history_windows")
        with self.assertRaises(ValueError):
            rollback(self.root, self.remote, "token", "book", self.revision, self.ident,
                     expected_current=target)
        self.assertEqual(self.visible_upgrade(), before)

    def test_concurrent_upgrade_does_not_report_source_absent(self):
        from transcriber import narrator_source_publication as publication
        old, new = self.upgrade_fixture()
        original = publication.preview
        def changed(*args, **kwargs):
            result = original(*args, **kwargs)
            self.upgrade(new)
            return result
        with patch.object(publication, "preview", side_effect=changed):
            with self.assertRaisesRegex(ValueError, "generation changed"):
                self.visible_upgrade()
        self.assertEqual(self.visible_upgrade()["binding_sha256"], new["binding"]["binding_sha256"])

    def test_stage_and_read_only_preview(self):
        receipt = self.stage()
        self.assertEqual(receipt["state"], "staged")
        self.assertFalse(receipt["publication_authorized"])
        self.assertFalse(receipt["reused"])
        self.assertTrue(self.stage()["reused"])
        self.assertEqual(self.preview()["window"]["cues"],
                         [{"start_ms": 0, "end_ms": 1000, "text": "Read this."}])
        self.assertIn("/api/items/book/file/audio", self.remote.reads)
        self.assertIn("/api/items/book/file/epub", self.remote.reads)

    def test_refined_candidate_stages_with_separate_provenance(self):
        self.remote.item["media"]["tracks"][0]["duration"] = 20
        self.remote.item["media"]["audioFiles"][0]["duration"] = 20
        value = bundle(self.remote)
        base = value["candidate"]
        row = base["piece_ranges"][0]
        text = "Some people walked home. Then they made dinner."
        row.update(source_text=text, source_text_sha256=sha(text.encode()),
                   source_end_char=len(text), end_frame=480000, untrimmed_end_frame=480000)
        base["timing"]["duration_frames"] = 480000
        base["windows"] = candidate_windows({}, base["timing"], ranges=[row])
        base = seal({k: v for k, v in base.items() if k != "candidate_sha256"}, "candidate_sha256")
        candidate = make_candidate(base, {
            "policy": settings(), "model_sha256": "9" * 64,
            "versions": {"faster-whisper": "1.2.1"},
            "pieces": [{"segment_index": 0, "piece_index": 0,
                        "source_text_sha256": row["source_text_sha256"], "probe_audio_sha256": "8" * 64,
                        "cuts": [{"source_offset": text.index("Then"), "cut_frame": 240000,
                                  "pause_start_frame": 235200, "pause_end_frame": 244800,
                                  "anchor_end_frame": 235200, "anchor_start_frame": 244800,
                                  "observed_word_index": 4}]}]})
        proof = value["binding"]
        proof.update(candidate_sha256=candidate["candidate_sha256"], candidate_duration_ms=20000,
                     timing_granularity=GRANULARITY, refinement_provenance=provenance(candidate))
        proof = seal({k: v for k, v in proof.items() if k != "binding_sha256"}, "binding_sha256")
        self.value = {"binding": proof, "candidate": candidate}
        self.ident = proof["binding_sha256"]
        self.revision = proof["manifest"]["audio_revision"]
        self.stage()
        result = preview(self.root, self.remote, "token", "book", self.revision, 0, 20000)
        self.assertEqual(result["timing_granularity"], GRANULARITY)
        self.assertEqual(result["refinement_provenance"], provenance(candidate))
        self.assertEqual(len(result["window"]["cues"]), 2)
        self.assertFalse(result["publication_authorized"])

    def test_auth_required_before_staging_and_preview(self):
        self.remote.allowed = False
        with self.assertRaises(SourceError):
            self.stage()
        self.assertFalse(database_path(self.root).exists())
        self.remote.allowed = True
        self.stage()
        self.remote.allowed = False
        with self.assertRaises(SourceError):
            self.preview()

    def test_same_size_wrong_remote_bytes_refused(self):
        for file_id in ("audio", "epub"):
            with self.subTest(file_id=file_id):
                original = self.remote.files[file_id]
                self.remote.files[file_id] = b"x" * len(original)
                with self.assertRaises(SourceError):
                    self.stage()
                self.assertFalse(database_path(self.root).exists())
                self.remote.files[file_id] = original

    def test_stale_revision_or_primary_epub_blocks_preview(self):
        self.stage()
        self.remote.item["media"]["tracks"][0]["metadata"]["mtimeMs"] = 2
        with self.assertRaises(SourceError):
            self.preview()
        self.remote.item["media"]["tracks"][0]["metadata"]["mtimeMs"] = 1
        self.remote.item["media"]["ebookFile"]["ino"] = "different"
        with self.assertRaises(SourceError):
            self.preview()

    def test_conflicting_binding_preserves_existing(self):
        self.stage()
        proof = self.value["binding"]
        self.value["binding"] = seal({**{k: v for k, v in proof.items() if k != "binding_sha256"},
                                       "checked_at": 123}, "binding_sha256")
        self.ident = self.value["binding"]["binding_sha256"]
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.stage()
        self.assertEqual(self.preview()["binding_sha256"], proof["binding_sha256"])

    def test_tampered_windows_rejected_even_if_resealed(self):
        candidate = self.value["candidate"]
        candidate["windows"][0]["cues"][0]["text"] = "Wrong text."
        self.value["candidate"] = seal({k: v for k, v in candidate.items() if k != "candidate_sha256"},
                                       "candidate_sha256")
        proof = self.value["binding"]
        proof["candidate_sha256"] = self.value["candidate"]["candidate_sha256"]
        self.value["binding"] = seal({k: v for k, v in proof.items() if k != "binding_sha256"}, "binding_sha256")
        self.ident = self.value["binding"]["binding_sha256"]
        with self.assertRaisesRegex(ValueError, "do not reproduce"):
            self.stage()
        self.assertEqual(self.remote.reads, [])

    def publish(self):
        return publish(self.root, self.remote, "token", "book", self.revision, self.ident)

    def published(self):
        return published_window(self.root, self.remote, "token", "book", self.revision, 0, 1000)

    def withdraw(self):
        return withdraw(self.root, SOURCE, "book", self.revision, self.ident)

    def test_staging_is_private_until_explicit_publication(self):
        self.stage()
        with self.assertRaisesRegex(SourceError, UNAVAILABLE):
            self.published()
        result = self.publish()
        self.assertTrue(result["publication_authorized"])
        self.assertFalse(result["playback_qualified"])
        self.assertTrue(self.publish()["reused"])
        visible = self.published()
        self.assertEqual(visible["window"], self.preview()["window"])
        self.assertTrue(visible["publication_authorized"])
        self.assertFalse(self.preview()["publication_authorized"])
        self.withdraw()
        with self.assertRaisesRegex(SourceError, UNAVAILABLE):
            self.published()
        self.assertEqual(self.preview()["state"], "staged")
        self.assertTrue(self.withdraw()["state"] == "withdrawn")
        self.assertFalse(self.publish()["reused"])

    def test_publication_requires_current_remote_bytes_and_permission(self):
        self.stage()
        self.remote.allowed = False
        with self.assertRaises(SourceError):
            self.publish()
        self.remote.allowed = True
        self.remote.files["audio"] = b"x" * len(AUDIO)
        with self.assertRaises(SourceError):
            self.publish()
        self.remote.files["audio"] = AUDIO
        self.publish()
        self.remote.allowed = False
        with self.assertRaises(SourceError):
            self.published()
        self.withdraw()

    def test_missing_staged_window_blocks_publication(self):
        self.stage()
        with sqlite3.connect(database_path(self.root)) as db:
            db.execute("DELETE FROM windows")
        with self.assertRaisesRegex(ValueError, "Incomplete staged book"):
            self.publish()
        with self.assertRaisesRegex(SourceError, UNAVAILABLE):
            self.published()

    def test_published_inventory_rejects_resealed_window_changes(self):
        self.stage()
        self.publish()
        with sqlite3.connect(database_path(self.root)) as db:
            row = db.execute("SELECT result FROM windows").fetchone()
            value = json.loads(row[0])
            value["cues"][0]["text"] = "Changed text."
            raw = canonical(value)
            db.execute("UPDATE windows SET result=?,digest=?", (raw, sha(raw)))
        with self.assertRaisesRegex(ValueError, "Published source window changed"):
            self.published()

    def test_withdrawal_during_window_read_blocks_result(self):
        self.stage()
        self.publish()
        from transcriber import narrator_source_publication as publication
        original = publication.preview

        def revoked(*args, **kwargs):
            result = original(*args, **kwargs)
            self.withdraw()
            return result

        with patch.object(publication, "preview", side_effect=revoked):
            with self.assertRaisesRegex(SourceError, UNAVAILABLE):
                self.published()

    def test_http_handler_checks_source_credential_and_pairing_guard(self):
        self.stage()
        self.publish()
        handler = Handler.__new__(Handler)
        handler.server = SimpleNamespace(config=SimpleNamespace(data_dir=self.root), source=self.remote,
                                         narrator_source_slot=threading.BoundedSemaphore(2))
        handler._json = Mock()
        handler._source_token = Mock(return_value=None)
        handler._device_guard = Mock(return_value=lambda: True)
        handler._narrator_source_request("book", self.revision, 0, 1000)
        handler._json.assert_not_called()
        handler._source_token.return_value = "token"
        handler._device_guard.return_value = lambda: False
        handler._narrator_source_request("book", self.revision, 0, 1000)
        handler._json.assert_called_with(401, {"error": "unauthorized"})
        handler._device_guard.return_value = lambda: True
        handler._narrator_source_request("book", self.revision, 0, 1000)
        status, result = handler._json.call_args.args
        self.assertEqual(status, 200)
        self.assertTrue(result["publication_authorized"])
        self.withdraw()
        handler._narrator_source_request("book", self.revision, 0, 1000)
        handler._json.assert_called_with(404, {"error": UNAVAILABLE})



class CachedSpeechAnchorTests(unittest.TestCase):
    def setUp(self):
        from transcriber.contract import Cue, TranscriptWindow
        from transcriber.jobs import JobSpec, JobStore
        from transcriber import narrator_cached_anchor_candidate as anchored
        self.anchored = anchored
        self.remote = Remote()
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for key in ("tracks", "audioFiles"):
            self.remote.item["media"][key][0]["duration"] = 8
        value = bundle(self.remote)
        base = value["candidate"]
        row = base["piece_ranges"][0]
        text = "The morning sun rose. The evening stars shone."
        row.update(source_text=text, source_text_sha256=sha(text.encode()),
                   source_end_char=len(text), end_frame=192000, untrimmed_end_frame=192000)
        base["timing"]["duration_frames"] = 192000
        base["windows"] = candidate_windows({}, base["timing"], ranges=[row])
        base = seal({k: v for k, v in base.items() if k != "candidate_sha256"}, "candidate_sha256")
        pauses = [[86400, 96000], [124800, 129600]]
        evidence = [{"segment_index": 0, "piece_index": 0, "source_text_sha256": row["source_text_sha256"],
                     "audio_sha256": row["audio_sha256"], "pauses": pauses, "cuts": cuts_for(row, pauses)}]
        self.acoustic = screen.make_candidate(base, evidence)
        self.binding = seal({**{k: v for k, v in value["binding"].items() if k != "binding_sha256"},
                             "candidate_sha256": self.acoustic["candidate_sha256"],
                             "candidate_duration_ms": 8000, "timing_granularity": screen.GRANULARITY,
                             "refinement_provenance": screen.provenance(self.acoustic)}, "binding_sha256")
        self.manifest = self.binding["manifest"]
        identity = self.remote.manifest("book", "token").identity
        self.profile = "retained-tiny"
        self.jobs = JobStore(self.root / "queue")
        self.spec = JobSpec(identity, 0, 8000, self.profile)
        self.jobs.submit(self.spec)
        self.jobs.claim(self.spec.id)
        self.window = TranscriptWindow(identity, 0, 8000, (
            Cue(0, 5200, "The morning sun rose."),
            Cue(5400, 8000, "The evening stars shone.")))
        self.jobs.complete(self.spec.id, self.window)

    def evidence(self, profile=None):
        from transcriber.narrator_cached_anchors import cached_evidence
        return cached_evidence(self.jobs.path, self.manifest, profile or self.profile)

    def test_cached_anchors_select_nearby_measured_pause_and_preserve_source(self):
        evidence = self.evidence()
        self.assertEqual(len(evidence["windows"]), 1)
        self.assertEqual(self.acoustic["windows"][0]["cues"][0]["end_ms"], 3800)
        candidate = self.anchored.make_candidate(self.acoustic, evidence, self.manifest)
        self.assertEqual(candidate["windows"][0]["cues"][0]["end_ms"], 5300)
        ranges = self.anchored.validate(candidate, self.manifest)
        self.assertEqual("".join(r["source_text"] for r in ranges),
                         self.acoustic["piece_ranges"][0]["source_text"])

    def test_adapter_does_not_mutate_jobs_and_no_matching_profile_preserves_candidate(self):
        from transcriber.narrator_cached_anchors import refine
        before = self.jobs.path.read_bytes()
        raw = canonical({"binding": self.binding, "candidate": self.acoustic})
        result = refine(self.root, self.remote, "token", raw, self.binding["binding_sha256"], self.profile)
        self.assertEqual(result["candidate"]["schema"], self.anchored.SCHEMA)
        self.assertEqual(self.jobs.path.read_bytes(), before)
        original = refine(self.root, self.remote, "token", raw, self.binding["binding_sha256"], "other")
        self.assertEqual(original, {"binding": self.binding, "candidate": self.acoustic})
        self.assertFalse(database_path(self.root).exists())

    def test_revision_mismatch_and_resealed_changed_window_are_rejected(self):
        evidence = self.evidence()
        changed = copy.deepcopy(evidence)
        changed["manifest"]["audio_revision"] = "f" * 64
        with self.assertRaises(ValueError):
            self.anchored.make_candidate(self.acoustic, changed, self.manifest)
        candidate = self.anchored.make_candidate(self.acoustic, evidence, self.manifest)
        candidate["windows"][0]["cues"][0]["end_ms"] += 1
        candidate = seal({k: v for k, v in candidate.items() if k != "candidate_sha256"}, "candidate_sha256")
        with self.assertRaises(ValueError):
            self.anchored.validate(candidate, self.manifest)

    def test_repeated_or_unmatched_segment_does_not_supply_an_anchor(self):
        self.assertIsNone(self.anchored.unique_span(
            ["the", "sun", "rose", "the", "sun", "rose"], ["the", "sun", "rose"]))
        self.assertIsNone(self.anchored.unique_span(["the", "sun", "rose"], ["sun", "rose"]))
        row = self.acoustic["piece_ranges"][0]
        measured = self.acoustic["screen_chunk_refinement"]["pieces"][0]
        self.assertEqual(self.anchored.anchored_cuts(row, measured, [(0, 124800, "unrelated speech here")]),
                         measured["cuts"])


if __name__ == "__main__":
    unittest.main()
