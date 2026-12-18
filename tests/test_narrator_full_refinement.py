import copy
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from transcriber.narrator_synthesis import SynthesisError, seal, sha
from transcriber.workbench.narrator_timing import PIECE_SCHEMA, candidate_windows
from transcriber.workbench.narrator_refined_candidate import make_candidate, validate_refined, eligible
from transcriber.workbench.narrator_pause_timing import settings
from transcriber.workbench import narrator_full_refinement as full


def fixture():
    text = "Some people walked home. Then they made dinner."
    row = {"segment_index": 0, "piece_index": 0, "source_text": text,
           "source_text_sha256": sha(text.encode()), "audio_sha256": "a" * 64,
           "source_start_char": 0, "source_end_char": len(text),
           "start_frame": 0, "end_frame": 480000,
           "untrimmed_start_frame": 0, "untrimmed_end_frame": 480000}
    other = {**row, "segment_index": 1, "start_frame": 480000, "end_frame": 960000,
             "untrimmed_start_frame": 480000, "untrimmed_end_frame": 960000}
    timing = {"duration_frames": 960000}
    base = seal({"schema": PIECE_SCHEMA, "timing_granularity": "accepted-piece",
                 "piece_ranges": [row, other], "timing": timing,
                 "windows": candidate_windows({}, timing, ranges=[row, other]),
                 "publication_authorized": False, "playback_qualified": False}, "candidate_sha256")
    cut = {"source_offset": text.index("Then"), "cut_frame": 240000,
           "pause_start_frame": 235200, "pause_end_frame": 244800,
           "anchor_end_frame": 235200, "anchor_start_frame": 244800, "observed_word_index": 4}
    pieces = [{"segment_index": i, "piece_index": 0, "source_text_sha256": row["source_text_sha256"],
               "probe_audio_sha256": "b" * 64, "cuts": [cut] if i == 0 else []} for i in range(2)]
    refinement = {"policy": settings(), "model_sha256": "c" * 64,
                  "versions": {"faster-whisper": "1.2.1"}, "pieces": pieces}
    return base, refinement


class FullRefinementTests(unittest.TestCase):
    def test_preserves_text_and_piece_fallback(self):
        base, refinement = fixture()
        candidate = make_candidate(base, refinement)
        ranges = validate_refined(candidate)
        self.assertEqual(len(ranges), 3)
        self.assertEqual("".join(r["source_text"] for r in ranges[:2]), base["piece_ranges"][0]["source_text"])
        self.assertEqual(ranges[0]["end_frame"], ranges[1]["start_frame"])
        self.assertEqual(ranges[2]["start_frame"], 480000)
        self.assertEqual(ranges[2]["end_frame"], 960000)
        self.assertFalse(candidate["publication_authorized"])
        self.assertFalse(candidate["playback_qualified"])
        self.assertEqual(candidate["base_candidate_sha256"], base["candidate_sha256"])

    def test_changed_cut_or_incomplete_inventory_rejected(self):
        base, refinement = fixture()
        for key, value in (("source_offset", 1), ("cut_frame", 240001),
                           ("pause_end_frame", 235680), ("observed_word_index", True)):
            altered = copy.deepcopy(refinement)
            altered["pieces"][0]["cuts"][0][key] = value
            with self.subTest(key=key), self.assertRaises(SynthesisError):
                make_candidate(base, altered)
        refinement["pieces"].pop()
        with self.assertRaises(SynthesisError):
            make_candidate(base, refinement)

    def test_resealed_window_tampering_rejected(self):
        base, refinement = fixture()
        candidate = make_candidate(base, refinement)
        candidate["windows"][0]["cues"][0]["text"] = "Different text."
        candidate = seal({k: v for k, v in candidate.items() if k != "candidate_sha256"}, "candidate_sha256")
        with self.assertRaises(SynthesisError):
            validate_refined(candidate)

    def test_short_or_single_sentence_piece_not_selected(self):
        base, _ = fixture()
        row = base["piece_ranges"][0]
        self.assertFalse(eligible({**row, "end_frame": 360000}))
        self.assertFalse(eligible({**row, "source_text": "One sentence."}))

    def test_full_run_attempts_every_eligible_piece_and_rechecks_inputs(self):
        base, refinement = fixture()
        rows = base["piece_ranges"]
        state = ({}, {"segments": [{}, {}]}, {}, {"segments": [{}, {}]}, rows, lambda _: b"raw")
        reader = Mock(return_value=[])
        reader.digest = refinement["model_sha256"]
        reader.versions = refinement["versions"]
        reader.path = Path(".")
        with patch.object(full, "checked_inputs", return_value=state) as checked, \
                patch.object(full, "OfflineWords", return_value=reader), \
                patch.object(full, "piece_audio", return_value=b"raw"), \
                patch.object(full, "measure_boundaries", return_value=(None, "no_qualified_boundary", [])), \
                patch.object(full, "model_identity", return_value=reader.digest):
            value = full.refine_candidate({}, "job", base, Path("."))
        self.assertEqual(reader.call_count, 2)
        self.assertEqual(checked.call_count, 2)
        self.assertEqual(value["windows"], base["windows"])
        self.assertEqual(len(value["sentence_refinement"]["pieces"]), 2)


if __name__ == "__main__":
    unittest.main()
