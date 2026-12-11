import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from transcriber import narrator_lab as lab
from transcriber import narrator_lab_text as text_policy
from transcriber.narrator_qualification import canonical, sha
from transcriber.narrator_segmentation import join_wavs
from transcriber.narrator_synthesis import PLAN_SCHEMA, seal


CATALOGUE = "Finley Peter Dunne\n\n321\n\n" + "\n\n".join(
    f"An interesting tale number {i}\n\nA distinguished author\n\n{100 + i}" for i in range(10))
PROSE = " ".join(f"Sentence number {i} ends here." for i in range(20)) + "\n\nA new paragraph begins. It ends."


def wav(frames=240):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(24000)
        writer.writeframes(b"\x01\x00" * frames)
    return stream.getvalue()


def sealed_plan(*texts):
    return seal({"schema": PLAN_SCHEMA, "segment_count": len(texts), "segments": [
        {"index": i, "text": t, "text_sha256": sha(t.encode())} for i, t in enumerate(texts)]}, "plan_sha256")


class SegmentationPolicyTests(unittest.TestCase):
    def assert_lossless(self, text, rows):
        self.assertEqual("".join(text[r["start"]:r["end"]] for r in rows), text)
        for r in rows:
            self.assertEqual(sha(text[r["start"]:r["end"]].encode()), r["text_sha256"])

    def test_balanced_respects_limit_and_avoids_tiny_tail(self):
        for limit in (100, 150, 200):
            rows = text_policy.segment(PROSE, {"kind": "balanced", "limit": limit})
            self.assert_lossless(PROSE, rows)
            lengths = [r["end"] - r["start"] for r in rows]
            self.assertLessEqual(max(lengths), limit)
            self.assertGreater(min(lengths), limit // 3)

    def test_entry_boundaries_keep_entries_whole(self):
        rows = text_policy.segment(CATALOGUE, {"kind": "balanced", "limit": 150, "boundary": "entries"})
        self.assert_lossless(CATALOGUE, rows)
        for r in rows:
            self.assertTrue(CATALOGUE[r["start"]:r["end"]].strip()[-1].isdigit())

    def test_grouped_entries_are_even(self):
        rows = text_policy.segment(CATALOGUE, {"kind": "entries", "group": 3})
        self.assert_lossless(CATALOGUE, rows)
        self.assertEqual(len(rows), 4)

    def test_auto_policy_groups_catalogues_only(self):
        self.assertEqual(len(text_policy.segment(CATALOGUE, {"kind": "auto", "group": 3})), 4)
        self.assertEqual(len(text_policy.segment(PROSE, {"kind": "auto", "group": 3})), 1)

    def test_unfittable_and_unknown_policies(self):
        with self.assertRaises(ValueError):
            text_policy.segment("x" * 300, {"kind": "balanced", "limit": 100})
        with self.assertRaises(ValueError):
            text_policy.segment(PROSE, {"kind": "mystery"})


class PresentationTests(unittest.TestCase):
    def test_raw_is_existing_strip(self):
        self.assertEqual(text_policy.present("  Title\n\n12\n\n", "raw"), ("Title\n\n12", []))

    def test_pause_changes_only_separators(self):
        source = "Recruit, The\n\nRobert W. Chambers\n\n230\n\n"
        spoken, edits = text_policy.present(source, "pause-v1")
        self.assertEqual(spoken, "Recruit, The. Robert W. Chambers. 230.")
        self.assertEqual([e["spoken"] for e in edits], [". ", ". ", "."])
        for e in edits[:-1]:
            self.assertEqual(source[e["source_start"]:e["source_end"]], e["source"])
            self.assertFalse(e["source"].strip())

    def test_pause_keeps_existing_punctuation(self):
        self.assertEqual(text_policy.present("It ended.\n\nThen more.", "pause-v1")[0], "It ended. Then more.")


class EquivalenceTests(unittest.TestCase):
    def test_page_readings(self):
        cases = {"3.16": ["316"], "2-30": ["230"], "3-6-1": ["361"], "three twenty-one": ["321"],
                 "two hundred and eighty": ["280"], "200-30": ["230"], "Phœbe": ["phoebe"], "Thee": ["the"]}
        for spoken, expected in cases.items():
            self.assertEqual(text_policy.equivalence_words(spoken), expected)

    def test_genuine_errors_remain(self):
        result = text_policy.equivalence_score("Finley Peter Dunne 321", "Finley Peter Dunn 341")
        self.assertEqual(result["substitution"], 2)
        runaway = text_policy.equivalence_score("Walk William Devere 300",
                                                "Walk William Devere 300 and as soon this way")
        self.assertEqual(runaway["longest_insertion_run"], 5)

    def test_name_equivalence_is_explicit(self):
        for a, b in (("dunne", "dunn"), ("carryl", "carroll"), ("gelett", "gillette"), ("seffy", "cephe")):
            self.assertTrue(text_policy.name_equivalent(a, b))
        for a, b in (("cat", "dog"), ("dunne", "time"), ("the", "they"), ("john", "than"),
                     ("suitors", "shooters"), ("phoebe", "fabie"), ("321", "341")):
            self.assertFalse(text_policy.name_equivalent(a, b))
        self.assertFalse(text_policy.homophone("dunne", "time"))
        self.assertFalse(text_policy.homophone("rival", "label"))
        names = text_policy.equivalence_score("Gelett Burgess 280", "Gillette Burgess 280")
        self.assertTrue(text_policy.piece_verdict(names)["passed"])
        wrong = text_policy.equivalence_score("Gelett Burgess 280", "Gillette Burgess 208")
        self.assertEqual(text_policy.piece_verdict(wrong)["material_edits"], 1)
        unlisted = text_policy.equivalence_score("John Tabb", "Than Tabb")
        self.assertFalse(text_policy.piece_verdict(unlisted)["passed"])

    def test_duration_ratio_flags_runaway(self):
        piece = "Strike at Hinman's, The\n\nRobert J. Burdette\n\n342"
        self.assertLess(text_policy.duration_ratio(piece, 5.0), 2.5)
        self.assertGreater(text_policy.duration_ratio(piece, 47.4), 10)


class LabSpecTests(unittest.TestCase):
    def spec(self, **variant):
        return {"schema": lab.SPEC_SCHEMA, "precision": "bf16", "indices": [0],
                "variants": [{"name": "v", **variant}]}

    def test_valid_spec_and_defaults(self):
        spec, layouts = lab.checked_spec(self.spec(), sealed_plan(CATALOGUE))
        self.assertEqual(spec["variants"][0]["seed"], 7)
        self.assertEqual(spec["variants"][0]["generation"], {})
        self.assertEqual(len(layouts["v/0"]), 1)
        guarded = lab.checked_spec(self.spec(guard={"max_duration_ratio": 2.5, "min_duration_ratio": 0.9,
                                                    "retry_seeds": [8, 9]}), sealed_plan(CATALOGUE))
        self.assertEqual(guarded[0]["variants"][0]["guard"]["min_duration_ratio"], 0.9)

    def test_rejects_unsafe_variants(self):
        plan = sealed_plan(CATALOGUE)
        for variant in ({"generation": {"cfg_scale": 2.0}}, {"seed": -1}, {"name": "../x"},
                        {"guard": {"max_duration_ratio": 2.5, "retry_seeds": [7]}},
                        {"presentation": "rewrite"},
                        {"guard": {"max_duration_ratio": 2.5, "min_duration_ratio": 2.0, "retry_seeds": [8]}}):
            with self.assertRaises(ValueError):
                lab.checked_spec({**self.spec(), "variants": [{"name": "v", **variant}]}, plan)
        with self.assertRaises(ValueError):
            lab.checked_spec({**self.spec(), "replay_controls": {"missing/0": "0" * 64}}, plan)

    def test_verification_detects_tampering(self):
        plan = sealed_plan(CATALOGUE)
        raw_spec = self.spec(segmentation={"kind": "entries", "group": 4})
        _, layouts = lab.checked_spec(raw_spec, plan)
        raw = wav()
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / "v").mkdir()
            pieces = []
            for i in range(len(layouts["v/0"])):
                name = f"v/00-{i:02d}.wav"
                (directory / name).write_bytes(raw)
                pieces.append({"piece": i, "chosen": 0, "attempts": [
                    {"file": name, "audio_sha256": sha(raw), "frames": 240}]})
            joined, _ = join_wavs([raw] * len(pieces))
            (directory / "v/00.wav").write_bytes(joined)
            report = {"schema": lab.SCHEMA, "status": "listening_review_required",
                      "plan_sha256": plan["plan_sha256"], "spec": raw_spec,
                      "spec_sha256": sha(canonical(raw_spec)), "layouts": layouts,
                      "results": [{"variant": "v", "index": 0, "file": "v/00.wav",
                                   "pieces": pieces, "audio_sha256": sha(joined)}]}
            self.assertEqual(len(lab.verified_results(plan, report, directory)), 1)
            (directory / "plan.json").write_bytes(canonical(plan))
            (directory / "report.json").write_bytes(canonical(report))
            first = layouts["v/0"][0]
            spoken = iter([CATALOGUE[first["start"]:first["end"]].replace("Dunne", "Dunn")] + ["nothing"] * 10)
            with patch.object(lab, "recognizer", return_value=lambda path: next(spoken)), \
                    tempfile.TemporaryDirectory() as out:
                lab.verify(directory / "plan.json", directory, Path(out) / "verify", "faster-whisper-cpu", "m")
                verdicts = json.loads((Path(out) / "verify" / "report.json").read_text())
            self.assertEqual(verdicts["status"], "complete")
            self.assertEqual([p["passed"] for p in verdicts["pieces"]], [True] + [False] * (len(pieces) - 1))
            (directory / "v/00-00.wav").write_bytes(wav(480))
            with self.assertRaises(ValueError):
                lab.verified_results(plan, report, directory)

    def test_guard_retries_until_duration_is_plausible(self):
        class FakeMx:
            def synchronize(self): pass
            def reset_peak_memory(self): pass
            def get_peak_memory(self): return 1

        class FakeRenderer:
            def __init__(self, seconds):
                self.seconds, self.seeds = seconds, []

            def attempt(self, text, seed, generation):
                self.seeds.append(seed)
                return wav(int(self.seconds[len(self.seeds) - 1] * 24000)), 10, 1.0, False

        piece = "Strike at Hinman's, The\n\nRobert J. Burdette\n\n342"
        variant = {"seed": 7, "generation": {}, "guard": {"max_duration_ratio": 2.5, "min_duration_ratio": 0.9,
                                                          "retry_seeds": [8, 9]}}
        with tempfile.TemporaryDirectory() as temp:
            renderer = FakeRenderer([47.0, 1.0, 5.0])
            attempts, chosen, passed = lab.render_piece(renderer, FakeMx(), piece, piece, variant, "p", Path(temp))
            self.assertEqual((renderer.seeds, chosen, passed), ([7, 8, 9], 2, True))
            self.assertEqual([a["file"] for a in attempts], ["p.wav", "p-retry1.wav", "p-retry2.wav"])
            renderer = FakeRenderer([5.0])
            self.assertEqual(lab.render_piece(renderer, FakeMx(), piece, piece, variant, "q", Path(temp))[1:],
                             (0, True))
            renderer = FakeRenderer([47.0, 40.0, 30.0])
            self.assertEqual(lab.render_piece(renderer, FakeMx(), piece, piece, variant, "r", Path(temp))[1:],
                             (2, False))

    def test_external_plan_must_match_review(self):
        with tempfile.TemporaryDirectory() as temp, patch("transcriber.narrator_synthesis.verify_plan",
                                                          side_effect=ValueError("mismatch")):
            directory = Path(temp)
            for name in ("plan.json", "source.json", "review.json"):
                (directory / name).write_text("{}")
            with self.assertRaises(ValueError):
                lab.external_plan(directory)

    def test_supervisor_roles(self):
        for args, role in ((["render", "--job", "job", "--spec", "spec.json"], "narrator"),
                           (["score", "--plan", "plan", "--experiment", "experiment", "--pieces"], "heavy"),
                           (["verify", "--plan", "plan", "--experiment", "experiment", "--engine",
                             "faster-whisper-cpu", "--model", "base.en"], "narrator")):
            with patch.object(lab.gpu_ownership, "supervise", return_value=0) as supervisor:
                self.assertEqual(lab.main([*args, "--output", "output"]), 0)
                self.assertEqual(supervisor.call_args.args[0], role)
                self.assertIn("--worker", supervisor.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
