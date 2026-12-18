"""Explicit offline full-book refinement, never part of automatic narration."""

from pathlib import Path
import sys
import time

from transcriber.narrator_synthesis import SynthesisError, sha
from .audiobook_library import open_verified, record_for
from .narrator_alignment import checkpoint_reader, reconstruct_timeline
from .narrator_piece_timing import collect_ranges
from .narrator_timing import checked_plan, checked_timeline
from .narrator_sentence_timing import OfflineWords, model_identity, piece_audio
from .narrator_pause_timing import measure_boundaries, settings
from .narrator_refined_candidate import eligible, make_candidate, split_piece


def checked_inputs(config, job, candidate):
    record, path = record_for(config, job)
    with open_verified(config, job, record)[0]:
        plan = checked_plan(config, record, path.parent)
        retained, load = checkpoint_reader(config, record, plan)
        timeline = reconstruct_timeline(plan, record, load)
        checked_timeline(path.parent, record, plan, timeline, reconstruct=True)
        ranges = collect_ranges(config, retained, plan, timeline)
        if (record["book_id"] != candidate["book_id"]
                or record["m4b_sha256"] != candidate["m4b_sha256"]
                or timeline["timeline_sha256"] != candidate["timeline_sha256"]
                or ranges != candidate["piece_ranges"]):
            raise SynthesisError("Refinement inputs differ from verified candidate")
    return record, plan, retained, timeline, ranges, load


def refine_candidate(config, job, candidate, model_path):
    record, plan, retained, timeline, ranges, load = checked_inputs(config, job, candidate)
    reader = OfflineWords(Path(model_path).resolve(strict=True))
    selected = [row for row in ranges if eligible(row)]
    results = []
    started = time.monotonic()
    for index, row in enumerate(selected):
        segment = row["segment_index"]
        raw = piece_audio(load(plan["segments"][segment]), timeline["segments"][segment], row)
        words = reader(raw)
        cues, _, evidence = measure_boundaries(row, words, raw)
        cuts = [{key: entry[key] for key in
                 ("source_offset", "cut_frame", "pause_start_frame", "pause_end_frame",
                  "anchor_end_frame", "anchor_start_frame", "observed_word_index")}
                for entry in evidence if entry["state"] == "accepted"]
        if cues is not None:
            expected = [(cue["text"], cue["start_frame"], cue["end_frame"]) for cue in cues]
            actual = [(cue["source_text"], cue["start_frame"], cue["end_frame"])
                      for cue in split_piece(row, cuts)]
            if actual != expected:
                raise SynthesisError("Refinement reconstruction disagrees with measured cues")
        elif cuts:
            raise SynthesisError("Unexpected cuts in fallback piece")
        results.append({"segment_index": segment, "piece_index": row["piece_index"],
                        "source_text_sha256": row["source_text_sha256"],
                        "probe_audio_sha256": sha(raw), "cuts": cuts})
        print(f"Sentence refinement {index + 1}/{len(selected)} pieces; "
              f"{len(cuts)} accepted cuts; {time.monotonic() - started:.0f}s elapsed",
              file=sys.stderr, flush=True)
    if checked_inputs(config, job, candidate)[:5] != (record, plan, retained, timeline, ranges):
        raise SynthesisError("Refinement inputs changed")
    if model_identity(reader.path) != reader.digest:
        raise SynthesisError("Refinement model changed")
    return make_candidate(candidate, {"policy": settings(), "model_sha256": reader.digest,
                                      "versions": reader.versions, "pieces": results})
