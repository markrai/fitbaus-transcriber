import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from tests.test_narrator_contract import PACKAGE, build
from tests.test_narrator_n5 import FakeRenderer, book, fixture_context
from tests.test_narrator_risk_v3 import ProbeVerifier
from transcriber import narrator_contract as contracts, narrator_jobs as jobs, narrator_n5
from transcriber import narrator_policy as policies, narrator_preview as preview
from transcriber.narrator_qualification import sha
from transcriber.narrator_source import manifest, section
from transcriber.narrator_synthesis import PLANNER_V2, SynthesisError
from transcriber.workbench import audiobook_library, narrator


TEXTS = ("The keeper climbed the old stair and trimmed the lamp before the storm arrived.",
         "The miller counted seven sacks of barley and locked the heavy door behind him.",
         "Then the farmers claimed the northern field and burned the stubble in October.")


def source_of(texts):
    return manifest(b"private source", "epub", "Fixture", "Author", [
        section(i, {"spine_index": i, "member": f"{i}.xhtml", "linear": True}, text, {})
        for i, text in enumerate(texts)], extraction={"engine": "fixture"})


def heard(spoken, attempt):
    """The second passage always loses words, least in its second attempt. The third differs in a word ending."""
    if "miller" in spoken:
        return spoken.replace("heavy ", "") if attempt == 1 else spoken.replace("heavy ", "").replace("seven ", "")
    return spoken.replace("claimed", "claim")


class PreviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root, self.out = Path(temporary.name) / "work", Path(temporary.name) / "preview"
        self.root.mkdir()
        self.source, self.plan = source_of(TEXTS), book(TEXTS, PLANNER_V2)

    def narrate(self, max_new=8, policy="mlx-bf16-spoken-v3-r1"):
        renderer = FakeRenderer()
        original = renderer.attempt

        def attempt(spoken, route):
            raw, render = original(spoken, route)
            renderer.transcripts[sha(raw)] = heard(spoken, route["attempt"])
            return raw, render
        renderer.attempt = attempt
        contract = build(PACKAGE, schema=contracts.CONTENT_SCHEMA)
        identity = contracts.identity(contract)
        return narrator_n5.run_policy_job(
            self.root, self.plan, "c" * 64, identity, policies.registered(policy), renderer, ProbeVerifier(renderer),
            max_new=max_new, context=fixture_context(adapter=identity), contract=contract)

    def files(self):
        return {str(p.relative_to(self.root)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.root.rglob("*") if p.is_file()}

    def test_a_job_awaiting_review_can_be_heard_without_accepting_anything(self):
        result = self.narrate()
        self.assertEqual((result["state"], result["completed_segments"]), ("needs_review", 1))
        before = self.files()
        value = preview.build(self.root, self.source, self.plan, self.out)
        self.assertEqual(self.files(), before)
        self.assertEqual((value["accepted"], value["synthesis_qualified"], value["verifier_qualified"], value["experimental"]),
                         (False, False, False, True))
        self.assertEqual(value["counts"], {"verifier-rejected": 1, "uncertain": 1})
        self.assertTrue(value["title"].startswith("EXPERIMENTAL PREVIEW"))
        self.assertEqual({p.name for p in self.out.iterdir()},
                         {"EXPERIMENTAL-PREVIEW.wav", "preview.json", "LISTENING-NOTES.md"})
        directory = self.root / jobs.STORE / result["job_id"]
        state = jobs.job_state(directory, jobs.plan_jobs(self.root, self.plan["plan_sha256"])[0], self.plan)
        self.assertEqual((state["needs_review"], state["complete"]), ([1, 2], False))

    def test_verifier_rejections_and_uncertain_differences_are_listed_apart(self):
        self.narrate()
        rows = preview.build(self.root, self.source, self.plan, self.out)["unresolved"]
        self.assertEqual([(row["segment"], row["status"], row["reasons"]) for row in rows],
                         [(1, "verifier-rejected", ["words-missing"]), (2, "uncertain", ["word-ending"])])
        self.assertEqual((rows[0]["attempt"], rows[0]["attempts_saved"]), (1, 3))
        notes = (self.out / "LISTENING-NOTES.md").read_text(encoding="utf-8")
        defects, uncertain = notes.split("## Uncertain discrepancies (1)")
        self.assertIn("## Verifier-rejected passages (1)", defects)
        self.assertIn("This is not proof of a synthesis defect.", defects)
        self.assertNotIn("Confirmed defects", notes)
        self.assertEqual(rows[0]["verification"]["disposition"], "reject")
        self.assertEqual(rows[1]["verification"]["disposition"], "review")
        self.assertIn("not heard: “heavy”", defects)
        self.assertIn("expected “claimed”, heard “claim”", uncertain)
        self.assertNotIn("heavy", uncertain)

    def test_times_point_at_the_passage_in_the_file(self):
        result = self.narrate()
        row = preview.build(self.root, self.source, self.plan, self.out)["unresolved"][0]
        with wave.open(str(self.out / "EXPERIMENTAL-PREVIEW.wav"), "rb") as audio:
            # The chapter pause ends where the passage starts, and the passage is as long as its saved attempt.
            at, length = round(row["start_s"] * 24000), round((row["end_s"] - row["start_s"]) * 24000)
            audio.setpos(at - 48)
            self.assertEqual(audio.readframes(24), b"\0" * 48)
            audio.setpos(at + 24)
            self.assertNotIn(0, set(memoryview(audio.readframes(24)).cast("h")))
        saved = self.root / jobs.STORE / result["job_id"] / "000001.l0.p00.a01.wav"
        self.assertEqual(sha(saved.read_bytes()), row["audio_sha256"])
        with wave.open(str(saved), "rb") as audio:
            self.assertAlmostEqual(audio.getnframes(), length, delta=48)

    def test_unfinished_tampered_or_unsupported_jobs_are_refused(self):
        self.narrate(max_new=2)
        with self.assertRaisesRegex(SynthesisError, "not been narrated"):
            preview.build(self.root, self.source, self.plan, self.out)
        self.assertFalse((self.out / "preview.json").exists())
        result = self.narrate()
        path = self.root / jobs.STORE / result["job_id"] / "000001.l0.p00.a01.wav"
        path.write_bytes(path.read_bytes()[:-2] + b"\x01\x01")
        with self.assertRaises(SynthesisError):
            preview.build(self.root, self.source, self.plan, self.out.with_name("second"))

    def test_failed_or_interrupted_assembly_never_publishes_a_preview(self):
        self.narrate()
        before = self.files()
        for failure in (OSError("write failed"), KeyboardInterrupt()):
            with self.subTest(failure=type(failure).__name__):
                write = preview.atomic_bytes

                def interrupted(path, raw):
                    self.assertFalse(self.out.exists())
                    if path.name == "preview.json":
                        self.assertTrue((path.parent / "LISTENING-NOTES.md").is_file())
                        self.assertTrue((path.parent / "EXPERIMENTAL-PREVIEW.wav").is_file())
                        raise failure
                    write(path, raw)

                with patch.object(preview, "atomic_bytes", side_effect=interrupted):
                    with self.assertRaises(type(failure)):
                        preview.build(self.root, self.source, self.plan, self.out)
                self.assertFalse(self.out.exists())
                self.assertEqual(list(self.out.parent.glob(".experimental-preview-*")), [])
                self.assertEqual(self.files(), before)
        preview.build(self.root, self.source, self.plan, self.out)
        self.assertTrue((self.out / "preview.json").is_file())

    def test_mastering_failure_leaves_no_published_preview(self):
        self.narrate()
        before = self.files()

        def fail(*args, **kwargs):
            args[6].write_bytes(b"partial")
            raise OSError("mastering failed")

        with patch.object(preview.audiobook, "master_m4b", side_effect=fail):
            with self.assertRaisesRegex(OSError, "mastering failed"):
                preview.build(self.root, self.source, self.plan, self.out, ffmpeg="ffmpeg")
        self.assertFalse(self.out.exists())
        self.assertEqual(list(self.out.parent.glob(".experimental-preview-*")), [])
        self.assertEqual(self.files(), before)

    def test_destination_created_during_assembly_is_not_replaced(self):
        self.narrate()
        write = preview.atomic_bytes

        def competing_destination(path, raw):
            write(path, raw)
            if path.name == "preview.json":
                self.out.mkdir()
                (self.out / "keep").write_text("existing", encoding="utf-8")

        with patch.object(preview, "atomic_bytes", side_effect=competing_destination):
            with self.assertRaisesRegex(SynthesisError, "Choose a new folder"):
                preview.build(self.root, self.source, self.plan, self.out)
        self.assertEqual({p.name for p in self.out.iterdir()}, {"keep"})
        self.assertEqual(list(self.out.parent.glob(".experimental-preview-*")), [])

    def test_the_destination_must_be_new_and_outside_the_workspace(self):
        self.narrate()
        self.out.mkdir()
        for target in (self.out, self.root / "preview", self.root / "audiobooks", preview.ROOT / "preview"):
            with self.assertRaises(SynthesisError):
                preview.build(self.root, self.source, self.plan, target)
        with self.assertRaisesRegex(SynthesisError, "do not belong together"):
            preview.build(self.root, source_of(TEXTS[:2]), self.plan, self.out.with_name("other"))

    def test_the_normal_route_still_refuses_the_book_and_the_preview(self):
        result = self.narrate()
        value = preview.build(self.root, self.source, self.plan, self.out)
        with self.assertRaisesRegex(SynthesisError, "every planned segment"):
            narrator.assemble_audiobook({"work_dir": str(self.root)}, self.source, self.plan, result, b"")
        self.assertFalse((self.root / "audiobooks").exists())
        self.assertNotIn(value["schema"], (audiobook_library.BOOK_SCHEMA, audiobook_library.MASTERED_BOOK_SCHEMA))
        self.assertNotIn("book_id", value)


class FindingTests(unittest.TestCase):
    def record(self, reasons, attempt=0, outcome="rejected", differences=(), second=True, disposition=None):
        disposition = disposition or ("accept" if outcome == "passed" else "reject")
        return ({"outcome": outcome, "attempt": attempt, "verification": {"reasons": reasons, "disposition": disposition,
                 "checks": {"content": {"differences": list(differences),
                                        "second": {"differences": []} if second else None}}}}, b"")

    def row(self, reason, words=1):
        return {"reason": reason, "expected": "lamp", "heard": "", "words": words}

    def test_audio_faults_unknown_reasons_and_long_runs_are_rejection_findings(self):
        for found in (self.record(["silence"]), self.record(["a-new-reason"]),
                      self.record(["words-missing"], differences=[{"expected": "a b c", "heard": "", "words": 3}], second=False)):
            self.assertEqual({row["kind"] for row in preview.flagged(found[0])}, {preview.REJECTED})

    def test_review_and_rejection_reason_labels(self):
        from transcriber import narrator_content
        self.assertEqual({preview.reason_kind(r) for r in narrator_content.REVIEWS}, {preview.UNCERTAIN})
        self.assertEqual({preview.reason_kind(r) for r in narrator_content.REJECTIONS}, {preview.REJECTED})

    def test_disposition_is_authoritative_and_invalid_records_are_refused(self):
        rejected = self.record(["word-ending"], disposition="reject")
        uncertain = self.record(["a-new-reason"], disposition="review")
        self.assertEqual(preview.attempt_status(rejected[0]), preview.REJECTED)
        self.assertEqual(preview.attempt_status(uncertain[0]), preview.UNCERTAIN)
        self.assertIs(preview.best_attempt([rejected, uncertain]), uncertain)
        with self.assertRaisesRegex(SynthesisError, "invalid verifier disposition"):
            preview.attempt_status(self.record([], outcome="passed", disposition="reject")[0])

    def test_the_least_damaged_attempt_is_used(self):
        worse = self.record(["words-missing"], 0, differences=[self.row("words-missing", 4)])
        better = self.record(["words-missing"], 1, differences=[self.row("words-missing", 1)])
        unsure = self.record(["word-ending"], 2, differences=[self.row("word-ending"), self.row("word-ending")],
                             disposition="review")
        passed = self.record([], 3, "passed")
        self.assertIs(preview.best_attempt([worse, better]), better)
        self.assertIs(preview.best_attempt([worse, better, unsure]), unsure)
        self.assertIs(preview.best_attempt([worse, better, unsure, passed]), passed)
        self.assertIs(preview.best_attempt([worse, worse]), worse)


if __name__ == "__main__":
    unittest.main()
