import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import wave

from transcriber import narrator_cuda_generation as generation
from transcriber import narrator_cuda_job as cuda
from transcriber import narrator_cuda_verifier as verification
from transcriber import narrator_presentation
from transcriber.narrator_qualification import canonical, sha
from transcriber.narrator_synthesis import PLANNER_V2, SynthesisError, atomic_bytes, audio_info, read_object


def fixture():
    texts = ["The quick brown fox jumps over the lazy dog.",
             "The little brown dog runs across the green field."]
    segments = [{"index": i, "section_index": 0, "text": text,
                 "text_sha256": sha(text.encode("utf-8")),
                 "start_boundary": "section" if i == 0 else "sentence"} for i, text in enumerate(texts)]
    plan = {"policy": PLANNER_V2, "plan_sha256": "a" * 64,
            "segment_count": len(segments), "segments": segments}
    job = cuda.job_identity(plan, "b" * 64, "c" * 64, "d" * 64,
                            {"generation": "e" * 64, "verification": "f" * 64}, "1" * 64)
    return plan, job


def wav():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as stream:
        stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        stream.writeframes(bytes([0, 16]) * (24000 * 4))
    return buf.getvalue()


class Workers:
    def __init__(self, job):
        self.job = job
        self.generations = []
        self.verifications = []
        self.interrupt = False
        self.reject_first = False

    def generate(self, output, spoken, route):
        self.generations.append(route)
        raw = wav()
        runtime = {"device": "fake CUDA"}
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
        self.verifications.append(context)
        if self.interrupt:
            raise SynthesisError("Interrupted")
        receipt = read_object(directory / "receipt.json", 65536)
        transcript = "" if self.reject_first and receipt["settings"]["attempt"] == 0 else spoken
        verifier = Mock(identity={"engine": "faster-whisper-ctranslate2", "model": verification.MODEL,
                                  "model_sha256": self.job["verifier_sha256"], "options": verification.OPTIONS,
                                  "compute_type": "float16"})
        verifier.transcribe.side_effect = [transcript, context["context_text"] + " " + transcript]
        with tempfile.TemporaryDirectory() as scratch:
            return cuda.contextual_verdict(receipt, wav(), spoken, context, context_audio, verifier, scratch)


class CudaPolicyJobTests(unittest.TestCase):
    def test_identity_is_cuda_specific_and_bounded(self):
        plan, job = fixture()
        self.assertEqual(job["backend"], "cuda")
        self.assertEqual(job["codec"], generation.CODEC)
        self.assertNotIn("mlx_cache_limit_bytes", job)
        self.assertEqual(cuda.job_identity(plan, "b" * 64, "c" * 64, "d" * 64,
                         job["worker_runtimes"], "1" * 64), job)
        changed = cuda.job_identity(plan, "b" * 64, "c" * 64, "d" * 64,
                                    job["worker_runtimes"], "2" * 64)
        self.assertNotEqual(job["job_id"], changed["job_id"])
        with self.assertRaises(SynthesisError):
            cuda.job_identity({**plan, "segment_count": 9}, "b" * 64, "c" * 64, "d" * 64,
                              job["worker_runtimes"], "1" * 64)

    def test_retry_context_and_checkpoint_replay(self):
        plan, job = fixture()
        workers = Workers(job)
        workers.reject_first = True
        with tempfile.TemporaryDirectory() as root:
            first = cuda.run(root, job, plan, workers)
            self.assertEqual(first["accepted"], 2)
            self.assertEqual([row["seed"] for row in workers.generations], [7, 1007, 7, 1007])
            self.assertEqual(workers.verifications[0]["context"], "silence")
            self.assertEqual(workers.verifications[-1]["context"], "previous-segment")
            self.assertEqual(workers.verifications[-1]["context_audio_sha256"], sha(wav()))
            directory = Path(root) / cuda.STORE / job["job_id"]
            saved = {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}
            self.assertEqual(cuda.run(root, job, plan, workers), first)
            self.assertEqual(len(workers.generations), 4)
            self.assertEqual(len(workers.verifications), 4)
            self.assertEqual(saved, {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()})
            (directory / "000000.l0.p00.a00" / "verification.json").unlink()
            with self.assertRaises(SynthesisError):
                cuda.run(root, job, plan, workers)
            self.assertEqual(len(workers.generations), 4)
            self.assertEqual(len(workers.verifications), 4)

    def test_interrupted_verification_reuses_generated_audio(self):
        plan, job = fixture()
        workers = Workers(job)
        workers.interrupt = True
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(SynthesisError):
                cuda.run(root, job, plan, workers)
            self.assertEqual(len(workers.generations), 1)
            workers.interrupt = False
            result = cuda.run(root, job, plan, workers)
            self.assertEqual(result["accepted"], 2)
            self.assertEqual(len(workers.generations), 2)
            self.assertEqual(len(workers.verifications), 3)

    def test_review_stops_retry_but_next_segment_runs(self):
        plan, job = fixture()
        workers = Workers(job)
        def decide(directory, job, segment, layout, piece, route, spoken, context, context_audio, workers, replay_only=False):
            verdict = {"passed": segment["index"] == 1,
                       "disposition": "accept" if segment["index"] == 1 else "review",
                       "reasons": [] if segment["index"] == 1 else ["uncertain"]}
            self.assertEqual(route["attempt"], 0)
            self.assertEqual(context["context"], "silence")
            return wav(), "a" * 64, verdict
        with tempfile.TemporaryDirectory() as root, patch.object(cuda, "attempt", side_effect=decide) as mocked:
            result = cuda.run(root, job, plan, workers)
            self.assertEqual(result["accepted"], 1)
            self.assertEqual(result["needs_review"], 1)
            self.assertEqual(mocked.call_count, 2)

    def test_spoken_input_matches_shared_layout(self):
        plan, _ = fixture()
        segment = plan["segments"][0]
        policy = cuda.target()
        layout = narrator_presentation.layout_segment(segment, policy)
        span = layout["pieces"][0]
        spoken, evidence = cuda.piece_text(segment, span, policy)
        self.assertEqual(sha(spoken.encode("utf-8")), span["spoken_sha256"])
        self.assertEqual(evidence["policy"], "spoken-v4")
        with self.assertRaises(SynthesisError):
            cuda.piece_text(segment, {**span, "spoken_sha256": "0" * 64}, policy)

    def test_interrupt_waits_for_stage_to_release_its_gpu_reservation(self):
        stage = Mock()
        stage.wait.side_effect = [KeyboardInterrupt, 130]
        with patch.object(cuda.subprocess, "Popen", return_value=stage), \
                patch.object(cuda.subprocess, "run", side_effect=AssertionError("run kills on Ctrl-C")):
            with self.assertRaises(KeyboardInterrupt):
                cuda.stage_command("/usr/bin/python3", "transcriber.narrator_cuda_job", ["verify-piece"])
        self.assertEqual(stage.wait.call_count, 2)
        stage.kill.assert_not_called()
        stage.terminate.assert_not_called()
        stage.send_signal.assert_not_called()
        stage.wait.side_effect = None
        stage.wait.return_value = 1
        with patch.object(cuda.subprocess, "Popen", return_value=stage):
            with self.assertRaises(SynthesisError):
                cuda.stage_command("/usr/bin/python3", "transcriber.narrator_cuda_job", ["verify-piece"])


if __name__ == "__main__":
    unittest.main()
