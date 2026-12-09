import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from transcriber.narrator_source import manifest, section
from transcriber.narrator_reference import reference_profile
from transcriber.narrator_synthesis import (
    SynthesisError, audio_info, canonical, create_plan, job_lock, review_template,
    run_research_job, verify_plan,
)


def audio(frames=24000, rate=24000, sample=b"\x01\x00"):
    result = io.BytesIO()
    with wave.open(result, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(sample * frames)
    return result.getvalue()


def fixture():
    texts = ["First sentence. " * 100 + "Last.", "", "Second section."]
    source = manifest(b"private source", "pdf", None, None,
                      [section(i, {"page": i + 1}, text, {"reading_order_review": 1})
                       for i, text in enumerate(texts)], extraction={"engine": "test"})
    review = review_template(source)
    for row in review["sections"]:
        row["decision"] = "omit" if row["index"] == 1 else "include"
        row["reason"] = "Reviewed source and findings."
    return source, review, create_plan(source, review)


class PlanTests(unittest.TestCase):
    def test_exact_order_and_complete_source_coverage(self):
        source, review, plan = fixture()
        self.assertEqual(plan["omitted_sections"], [1])
        self.assertFalse(plan["synthesis_qualified"])
        for row in (source["sections"][0], source["sections"][2]):
            parts = [s for s in plan["segments"] if s["section_index"] == row["index"]]
            self.assertEqual("".join(p["text"] for p in parts), row["text"])
            last = 0
            for part in parts:
                self.assertEqual(part["start_char"], last)
                self.assertEqual(row["text"][part["start_char"]:part["end_char"]], part["text"])
                self.assertLessEqual(len(part["text"]), 800)
                last = part["end_char"]
        self.assertEqual(verify_plan(source, review, plan), plan)

    def test_unreviewed_or_changed_source_fails(self):
        source, review, plan = fixture()
        with self.assertRaises(SynthesisError):
            create_plan(source, review_template(source))
        for mutate in (lambda r: r["sections"].pop(),
                       lambda r: r["sections"][0].update(reason=""),
                       lambda r: r["sections"][0].update(findings={}),
                       lambda r: r["sections"][1].update(decision="include")):
            value = copy.deepcopy(review)
            mutate(value)
            with self.assertRaises(SynthesisError):
                create_plan(source, value)
        plan["segments"][0]["text"] = "Changed."
        with self.assertRaises(SynthesisError):
            verify_plan(source, review, plan)

    def test_explicit_nonempty_omission_is_retained(self):
        source, review, _ = fixture()
        review["sections"][0].update(decision="omit", reason="Reviewed front matter.")
        result = create_plan(source, review)
        self.assertEqual(result["omitted_sections"], [0, 1])
        self.assertEqual(result["segment_count"], 1)


class ResearchJobTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source, self.review, self.plan = fixture()
        self.reference = self.root / "b1.wav"
        self.text = self.root / "b1.txt"
        self.profile = self.root / "profile.json"
        self.reference.write_bytes(audio())
        self.text.write_text("Reference text.", encoding="utf-8")
        self.profile.write_bytes(canonical(reference_profile(self.reference, self.text)))
        self.calls = []

    def render(self, text, index):
        self.calls.append((text, index))
        return audio(frames=100 + index)

    def run_job(self, **kwargs):
        options = {"profile_path": self.profile, "audio_path": self.reference,
                   "text_path": self.text, "adapter_id": "a" * 64, "render": self.render}
        options.update(kwargs)
        return run_research_job(self.root, self.source, self.review, self.plan, **options)

    def directory(self, result):
        return self.root / "narrator-research" / result["job_id"]

    def test_resume_only_missing_segments_and_reuse_complete(self):
        first = self.run_job(max_new=1)
        self.assertEqual(first["state"], "paused")
        self.assertEqual(first["completed_segments"], 1)
        path = self.directory(first) / "000000.wav"
        before = path.read_bytes()
        self.calls.clear()
        final = self.run_job()
        self.assertEqual(final["job_id"], first["job_id"])
        self.assertEqual(final["reused_segments"], 1)
        self.assertEqual(final["state"], "research_complete")
        self.assertEqual([i for _, i in self.calls], list(range(1, self.plan["segment_count"])))
        self.assertEqual(path.read_bytes(), before)
        self.calls.clear()
        again = self.run_job()
        self.assertEqual(again["generated_segments"], 0)
        self.assertEqual(again["audio_frames"], final["audio_frames"])
        self.assertEqual(self.calls, [])
        self.assertFalse(again["synthesis_qualified"])

    def test_progress_follows_durable_checkpoints_and_reuse(self):
        first = self.run_job(max_new=1)
        events = []
        directory = self.directory(first)

        def observe(event):
            self.assertEqual(event["job_id"], first["job_id"])
            self.assertEqual(event["plan_sha256"], self.plan["plan_sha256"])
            for index in range(event["completed_segments"]):
                self.assertTrue((directory / ("%06d.wav" % index)).is_file())
                self.assertTrue((directory / ("%06d.json" % index)).is_file())
            events.append(dict(event))

        final = self.run_job(progress=observe)
        self.assertEqual(events[0]["completed_segments"], 1)
        self.assertEqual(events[0]["generated_segments"], 0)
        self.assertEqual([row["completed_segments"] for row in events],
                         list(range(1, self.plan["segment_count"] + 1)))
        self.assertEqual(events[-1]["audio_frames"], final["audio_frames"])
        self.assertEqual(final["job_id"], first["job_id"])

    def test_stop_request_ends_run_at_next_segment_boundary(self):
        self.assertGreaterEqual(self.plan["segment_count"], 3)
        stop = self.root / "stop-request"

        def render_then_stop(text, index):
            stop.touch()  # operator pauses while segment 0 is being synthesized
            return self.render(text, index)

        with patch.dict("os.environ", {"FITBAUS_NARRATOR_STOP_FILE": str(stop)}):
            first = self.run_job(render=render_then_stop)
            self.assertEqual((first["generated_segments"], first["completed_segments"]), (1, 1))
            self.assertEqual(first["state"], "paused")
            self.assertTrue((self.directory(first) / "000000.json").is_file())
            self.calls.clear()
            idle = self.run_job()  # request still present: nothing new is synthesized
            self.assertEqual((idle["generated_segments"], idle["completed_segments"]), (0, 1))
            self.assertEqual(self.calls, [])
            stop.unlink()
            final = self.run_job()
        self.assertEqual(final["job_id"], first["job_id"])
        self.assertEqual(final["reused_segments"], 1)
        self.assertEqual(final["state"], "research_complete")
        for invalid in ("relative/stop", ""):
            with patch.dict("os.environ", {"FITBAUS_NARRATOR_STOP_FILE": invalid}):
                with self.assertRaises(SynthesisError):
                    self.run_job()

    def test_progress_does_not_report_failed_marker(self):
        from transcriber.narrator_synthesis import atomic_bytes
        events = []

        def fail_marker(path, raw):
            if path.name == "000000.json":
                raise OSError("simulated crash")
            return atomic_bytes(path, raw)

        with patch("transcriber.narrator_synthesis.atomic_bytes", side_effect=fail_marker):
            with self.assertRaises(OSError):
                self.run_job(progress=events.append)
        self.assertEqual([event["completed_segments"] for event in events], [0])

    def test_expected_job_refuses_new_identity(self):
        first = self.run_job(max_new=1)
        self.calls.clear()
        with patch.dict("os.environ", {"FITBAUS_NARRATOR_EXPECTED_JOB": first["job_id"]}):
            with self.assertRaisesRegex(SynthesisError, "resume refused"):
                self.run_job(adapter_id="b" * 64)
            self.assertEqual(self.calls, [])
            result = self.run_job()
        self.assertEqual(result["reused_segments"], 1)

    def test_interruption_preserves_committed_prefix(self):
        def interrupt(text, index):
            if index == 1:
                raise KeyboardInterrupt()
            return self.render(text, index)
        with self.assertRaises(KeyboardInterrupt):
            self.run_job(render=interrupt)
        self.calls.clear()
        final = self.run_job()
        self.assertEqual(final["reused_segments"], 1)
        self.assertEqual(self.calls[0][1], 1)

    def test_orphan_audio_is_regenerated_but_corrupt_committed_audio_fails(self):
        first = self.run_job(max_new=1)
        directory = self.directory(first)
        (directory / "000001.wav").write_bytes(b"uncommitted partial")
        final = self.run_job()
        self.assertEqual(final["reused_segments"], 1)
        path = directory / "000000.wav"
        path.write_bytes(audio(frames=200))
        self.calls.clear()
        with self.assertRaises(SynthesisError):
            self.run_job()
        self.assertEqual(self.calls, [])
        self.assertEqual(path.read_bytes(), audio(frames=200))

    def test_checkpoint_marker_failure_is_resumable(self):
        from transcriber.narrator_synthesis import atomic_bytes
        def fail_marker(path, raw):
            if path.name == "000000.json":
                raise OSError("simulated crash")
            return atomic_bytes(path, raw)
        with patch("transcriber.narrator_synthesis.atomic_bytes", side_effect=fail_marker):
            with self.assertRaises(OSError):
                self.run_job()
        self.calls.clear()
        result = self.run_job()
        self.assertEqual(result["reused_segments"], 0)
        self.assertEqual(self.calls[0][1], 0)

    def test_reference_adapter_and_lock_are_bound(self):
        first = self.run_job(max_new=0)
        second = self.run_job(max_new=0, adapter_id="b" * 64)
        self.assertNotEqual(first["job_id"], second["job_id"])
        with job_lock(self.directory(first)):
            with self.assertRaises(SynthesisError):
                self.run_job()
        self.text.write_text("Substituted.", encoding="utf-8")
        with self.assertRaises(SynthesisError):
            self.run_job()

    def test_invalid_wave_is_never_committed(self):
        for raw in (b"not wave", audio(rate=16000), audio(sample=b"\0\0"), audio()[:-2]):
            with self.subTest(length=len(raw)), self.assertRaises(SynthesisError):
                audio_info(raw)
        with self.assertRaises(SynthesisError):
            self.run_job(render=lambda text, index: b"broken")
        result = self.run_job()
        self.assertEqual(result["reused_segments"], 0)


if __name__ == "__main__":
    unittest.main()
