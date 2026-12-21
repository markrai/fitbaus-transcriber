import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import wave

from transcriber import narrator_cuda_execution as execution
from transcriber import narrator_cuda_generation as generation
from transcriber import narrator_cuda_job as research
from transcriber import narrator_cuda_verifier as verification
from transcriber.narrator_qualification import canonical, sha
from transcriber.narrator_source import manifest, section
from transcriber.narrator_synthesis import (
    PLANNER_V2, SynthesisError, atomic_bytes, audio_info, create_plan, read_object, review_template,
)


def fixture(count=9):
    rows = [section(i, {"page": i + 1}, "The quick brown fox jumps over the lazy dog.", {})
            for i in range(count)]
    source = manifest(b"CUDA execution fixture", "pdf", None, None, rows, extraction={"engine": "fixture"})
    review = review_template(source)
    for row in review["sections"]:
        row.update(decision="include", reason="Reviewed fixture.")
    plan = create_plan(source, review, PLANNER_V2)
    job = execution.identity(source, review, plan, "b" * 64, "c" * 64, "d" * 64,
                             {"generation": "e" * 64, "verification": "f" * 64}, "1" * 64)
    return source, review, plan, job


def audio():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as stream:
        stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        stream.writeframes(bytes([0, 16]) * (24000 * 4))
    return buf.getvalue()


class Workers:
    def __init__(self, job):
        self.job = job
        self.generations = 0
        self.verifications = 0
        self.interrupt = False

    def generate(self, output, spoken, route):
        self.generations += 1
        raw = audio()
        runtime = {"device": "test CUDA"}
        receipt = {"schema": generation.RECEIPT_SCHEMA, "research_only": True, "synthesis_qualified": False,
                   "adapter_sha256": generation.adapter_identity(
                       self.job["model_sha256"], self.job["reference_profile_sha256"], runtime, route),
                   "model_sha256": self.job["model_sha256"],
                   "reference_profile_sha256": self.job["reference_profile_sha256"],
                   "spoken_text_sha256": sha(spoken.encode("utf-8")), "settings": route,
                   "runtime": runtime, "generated_tokens": 100, **audio_info(raw)}
        output.mkdir()
        atomic_bytes(output / "passage.wav", raw)
        atomic_bytes(output / "receipt.json", canonical(receipt))

    def verify(self, directory, spoken, context, context_audio):
        self.verifications += 1
        if self.interrupt:
            raise KeyboardInterrupt
        receipt = read_object(directory / "receipt.json", 65536)
        verifier = Mock(identity={"engine": "faster-whisper-ctranslate2", "model": verification.MODEL,
                                  "model_sha256": self.job["verifier_sha256"], "options": verification.OPTIONS,
                                  "compute_type": "float16"})
        verifier.transcribe.side_effect = [spoken, context["context_text"] + " " + spoken]
        with tempfile.TemporaryDirectory() as scratch:
            return research.contextual_verdict(receipt, audio(), spoken, context, context_audio, verifier, scratch)


class CudaExecutionTests(unittest.TestCase):
    def test_full_plan_batched_execution_and_exact_replay(self):
        source, review, plan, job = fixture()
        self.assertEqual(plan["segment_count"], 9)
        self.assertFalse(job["workbench_admitted"])
        self.assertEqual(job["waveform_authority"], "retained-wav")
        self.assertNotEqual(execution.STORE, research.STORE)
        workers = Workers(job)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            directory = root / execution.STORE / plan["plan_sha256"]
            events = []
            for expected in (3, 6, 9):
                result = execution.run(root, source, review, plan, job, workers, max_new=3, progress=events.append)
                self.assertEqual(result["processed"], expected)
                self.assertEqual(result["new_segments"], 3)
                self.assertEqual(workers.generations, expected)
                self.assertEqual(workers.verifications, expected)
            self.assertEqual(result["state"], "all_accepted")
            self.assertFalse(result["synthesis_qualified"])
            self.assertTrue(any(row["replaying"] for row in events))
            before = {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}
            replay = execution.run(root, source, review, plan, job, workers)
            self.assertEqual(replay["new_segments"], 0)
            self.assertEqual(workers.generations, 9)
            self.assertEqual(workers.verifications, 9)
            self.assertEqual(before, {p.relative_to(directory): p.read_bytes()
                                     for p in directory.rglob("*") if p.is_file()})
            self.assertFalse((root / research.STORE).exists())

    def test_resume_interrupt_without_regeneration_and_cooperative_stop(self):
        source, review, plan, job = fixture(2)
        workers = Workers(job)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            workers.interrupt = True
            with self.assertRaises(KeyboardInterrupt):
                execution.run(root, source, review, plan, job, workers)
            self.assertEqual(workers.generations, 1)
            workers.interrupt = False
            paused = execution.run(root, source, review, plan, job, workers, stop=lambda: True)
            self.assertEqual(paused["state"], "paused")
            self.assertEqual(paused["processed"], 0)
            self.assertEqual(workers.generations, 1)
            result = execution.run(root, source, review, plan, job, workers)
            self.assertEqual(result["accepted"], 2)
            self.assertEqual(workers.generations, 2)
            self.assertEqual(workers.verifications, 3)

    def test_identity_change_corruption_and_missing_completed_marker_refused(self):
        source, review, plan, job = fixture(2)
        workers = Workers(job)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            execution.run(root, source, review, plan, job, workers)
            changed = execution.identity(source, review, plan, "b" * 64, "c" * 64, "d" * 64,
                                         job["worker_runtimes"], "2" * 64)
            with self.assertRaises(SynthesisError):
                execution.run(root, source, review, plan, changed, workers)
            directory = root / execution.STORE / plan["plan_sha256"]
            marker = directory / "000000.json"
            saved = marker.read_bytes()
            marker.unlink()
            with self.assertRaises(SynthesisError):
                execution.run(root, source, review, plan, job, workers)
            atomic_bytes(marker, saved)
            (directory / "000000.l0.p00.a00" / "verification.json").unlink()
            with self.assertRaises(SynthesisError):
                execution.run(root, source, review, plan, job, workers)
            self.assertEqual(workers.generations, 2)
            self.assertEqual(workers.verifications, 2)

    def test_storage_budget_refuses_work_before_gpu(self):
        source, review, plan, job = fixture(1)
        workers = Workers(job)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            with patch.object(execution, "MAX_JOB_AUDIO_BYTES", 1024 * 1024):
                with self.assertRaisesRegex(SynthesisError, "storage budget"):
                    execution.run(root, source, review, plan, job, workers)
            self.assertEqual(workers.generations, 0)
            self.assertEqual(workers.verifications, 0)

    def test_review_terminal_state_does_not_claim_completion(self):
        source, review, plan, job = fixture(2)
        def decide(directory, job, plan, segment, previous, workers, *, replay_only):
            outcome = "needs_review" if segment["index"] == 0 else "accepted"
            return {"outcome": outcome}, None
        with tempfile.TemporaryDirectory() as temp, patch.object(research, "run_segment", side_effect=decide):
            result = execution.run(Path(temp).resolve(), source, review, plan, job, Mock())
        self.assertEqual(result["state"], "needs_review")
        self.assertEqual(result["accepted"], 1)
        self.assertEqual(result["remaining"], 0)
        self.assertFalse(result["workbench_admitted"])


if __name__ == "__main__":
    unittest.main()
