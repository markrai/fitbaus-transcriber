import io
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import wave
import zipfile

from transcriber import narrator_cuda_completion as completion
from transcriber import narrator_cuda_execution as execution
from transcriber import narrator_cuda_generation as generation
from transcriber import narrator_cuda_job as research
from transcriber import narrator_cuda_mastering as mastering
from transcriber import narrator_cuda_source_candidate as source_candidate
from transcriber import narrator_cuda_verifier as verification
from transcriber import narrator_cuda_workbench as bridge
from transcriber.narrator_qualification import canonical, sha
from transcriber.narrator_source import manifest, prepare_epub, section
from transcriber.workbench import audiobook, audiobook_library, audiobook_projects
from transcriber.workbench import audiobook_cleanup as cleanup, audiobook_api_delivery as api_delivery
from transcriber.workbench import narrator_cuda_admission as admission
from transcriber.workbench import narrator, narrator_cuda_routes as native
from transcriber.workbench import narrator_source_binding as source_binding
from transcriber.narrator_synthesis import (
    PLANNER_V2, SynthesisError, atomic_bytes, audio_info, create_plan, job_lock, read_object, review_template,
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


class ReviewWorkers(Workers):
    def __init__(self, job):
        super().__init__(job)
        self.review_first = True
        self.routes = []

    def generate(self, output, spoken, route):
        self.routes.append(route)
        super().generate(output, spoken, route)

    def verify(self, directory, spoken, context, context_audio):
        result = super().verify(directory, spoken, context, context_audio)
        if self.review_first:
            self.review_first = False
            verdict = {**result["verdict"], "passed": False, "disposition": "review",
                       "reasons": ["uncertain"]}
            return completion.seal({**{k: v for k, v in result.items() if k != "record_sha256"},
                                    "verdict": verdict}, "record_sha256")
        return result


def review_fixture(root):
    source, review, plan, job = fixture(2)
    job = execution.identity(source, review, plan, job["model_sha256"], job["reference_profile_sha256"],
                             job["verifier_sha256"], job["worker_runtimes"], execution.implementation_identity())
    workers = ReviewWorkers(job)
    result = execution.run(root, source, review, plan, job, workers)
    if result["needs_review"] != 1 or result["accepted"] != 1:
        raise AssertionError(result)
    return plan, job, workers


def snapshot(directory):
    return {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}


def resolve_first(base, overlay, job, plan, **options):
    rows = list(completion.original_rows(base, job, plan))
    segment, row, previous, _ = rows[0]
    return completion.resolve(base, overlay, job, plan, segment, row, previous, **options)


class CudaCompletionTests(unittest.TestCase):
    def test_targeted_regeneration_and_completion_preserve_original(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            plan, job, workers = review_fixture(root)
            with completion.opened(root, plan["plan_sha256"], job["job_id"]) as (base, overlay, job, plan):
                before = snapshot(base)
                state = completion.complete_book(base, overlay, job, plan, None)
                self.assertEqual(state["unresolved_segments"], [0])
                quota = execution.Quota(base)
                result = resolve_first(base, overlay, job, plan, action="regenerate",
                                       workers=execution.BudgetWorkers(workers, quota), quota=quota)
                self.assertEqual(result["unresolved"], [])
                self.assertEqual(workers.generations, 3)
                self.assertEqual(workers.routes[-1]["seed"], 3007)
                self.assertEqual(workers.routes[-1]["rounds"], 1)
                self.assertEqual(result["complete"]["pieces"][0]["authority"], "risk-v3")
                sealed = completion.complete_book(base, overlay, job, plan, quota, seal_book=True)
                self.assertEqual(sealed["state"], "resolved")
                self.assertTrue(sealed["sealed"])
                retained = snapshot(overlay)
                self.assertEqual(completion.complete_book(base, overlay, job, plan, quota), sealed)
                self.assertEqual(snapshot(overlay), retained)
                self.assertEqual(snapshot(base), before)
                self.assertEqual(workers.generations, 3)
                self.assertEqual(workers.verifications, 3)

    def test_interrupted_recovery_reuses_saved_wav(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            plan, job, workers = review_fixture(root)
            with completion.opened(root, plan["plan_sha256"], job["job_id"]) as (base, overlay, job, plan):
                before = snapshot(base)
                quota = execution.Quota(base)
                bounded = execution.BudgetWorkers(workers, quota)
                workers.interrupt = True
                with self.assertRaises(KeyboardInterrupt):
                    resolve_first(base, overlay, job, plan, action="regenerate", workers=bounded, quota=quota)
                state = resolve_first(base, overlay, job, plan)
                self.assertIsNotNone(state["pending"])
                entry = state["candidates"][0]
                with self.assertRaises(SynthesisError):
                    resolve_first(base, overlay, job, plan, action="approve", piece=entry["piece"],
                                  audio=entry["audio_sha256"], verification=entry["verification_sha256"],
                                  workers=bounded, quota=quota)
                self.assertEqual(workers.generations, 3)
                workers.interrupt = False
                result = resolve_first(base, overlay, job, plan, action="regenerate", workers=bounded, quota=quota)
                self.assertEqual(result["unresolved"], [])
                self.assertIsNone(result["pending"])
                self.assertEqual(workers.generations, 3)
                self.assertEqual(snapshot(base), before)

    def test_manual_approval_exact_candidate_without_gpu_and_tamper_refusal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            plan, job, workers = review_fixture(root)
            with completion.opened(root, plan["plan_sha256"], job["job_id"]) as (base, overlay, job, plan):
                before = snapshot(base)
                quota = execution.Quota(base)
                state = resolve_first(base, overlay, job, plan)
                entry = state["candidates"][0]
                with self.assertRaises(SynthesisError):
                    resolve_first(base, overlay, job, plan, action="approve", piece=entry["piece"],
                                  audio="0" * 64, verification=entry["verification_sha256"], quota=quota)
                result = resolve_first(base, overlay, job, plan, action="approve", piece=entry["piece"],
                                       audio=entry["audio_sha256"], verification=entry["verification_sha256"],
                                       quota=quota)
                self.assertEqual(result["complete"]["pieces"][0]["authority"], "operator-listened")
                self.assertEqual(workers.generations, 2)
                self.assertEqual(workers.verifications, 2)
                self.assertEqual(snapshot(base), before)
                completion.complete_book(base, overlay, job, plan, quota, seal_book=True)
                marker = overlay / "000000" / "000000" / "result.json"
                marker.unlink()
                with self.assertRaises(SynthesisError):
                    completion.complete_book(base, overlay, job, plan, quota)


def mastering_fixture(root):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml",
                   '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                   '<rootfile full-path="book.opf" media-type="application/oebps-package+xml"/>'
                   '</rootfiles></container>')
        z.writestr("book.opf", '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
                   '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>CUDA fixture</dc:title>'
                   '<dc:creator>Fixture author</dc:creator></metadata><manifest>'
                   '<item id="a" href="a.xhtml" media-type="application/xhtml+xml"/>'
                   '<item id="b" href="b.xhtml" media-type="application/xhtml+xml"/>'
                   '</manifest><spine><itemref idref="a"/><itemref idref="b"/></spine></package>')
        for name in ("a", "b"):
            z.writestr(name + ".xhtml", '<html xmlns="http://www.w3.org/1999/xhtml">'
                       '<body><p>The quick brown fox jumps over the lazy dog.</p></body></html>')
    raw = archive.getvalue()
    source = prepare_epub(raw)
    review = review_template(source)
    for row in review["sections"]:
        row.update(decision="include", reason="Reviewed fixture.")
    plan = create_plan(source, review, PLANNER_V2)
    job = execution.identity(source, review, plan, "b" * 64, "c" * 64, "d" * 64,
                             {"generation": "e" * 64, "verification": "f" * 64},
                             execution.implementation_identity())
    workers = Workers(job)
    state = execution.run(root, source, review, plan, job, workers)
    if state["state"] != "all_accepted":
        raise AssertionError(state)
    return raw, plan, job, workers


def fake_master(ffmpeg, program, meta, cover, title, author, output, *, progress, seconds):
    with wave.open(str(program), "rb") as stream:
        if stream.getnframes() != 24000 * seconds:
            raise AssertionError("Program duration changed")
    output.write_bytes(b"test M4B output")
    return {"policy": audiobook.LIMITED_MASTERING_POLICY, "target_lufs": audiobook.LOUDNESS_TARGET,
            "true_peak_limit_dbtp": audiobook.TRUE_PEAK_LIMIT, "input_lufs": -23.0,
            "input_true_peak_dbtp": -6.0, "gain_db": 4.0, "output_lufs": -19.0,
            "output_true_peak_dbtp": -3.5, "limiter_ceiling_dbfs": -4.0,
            "target_met": True, "attempt": 1}


class CudaMasteringTests(unittest.TestCase):
    def test_sealed_completion_mastering_and_delivery_compatible_handoff(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            raw, plan, job, workers = mastering_fixture(root)
            with completion.opened(root, plan["plan_sha256"], job["job_id"]) as (base, overlay, job, plan):
                completion.complete_book(base, overlay, job, plan, execution.Quota(base), seal_book=True)
                before, recovery = snapshot(base), snapshot(overlay)
            with patch.object(audiobook, "master_default_m4b", side_effect=fake_master) as encode:
                result = mastering.master(root, plan["plan_sha256"], job["job_id"], raw, ffmpeg="fixture")
                self.assertEqual(mastering.master(root, plan["plan_sha256"], job["job_id"], raw), result)
                self.assertEqual(encode.call_count, 1)
            directory = root / mastering.STORE / plan["plan_sha256"]
            config = {"work_dir": str(directory)}
            record, path = audiobook_library.record_for(config, job["job_id"])
            self.assertEqual(record["book_id"], result["book_id"])
            self.assertEqual(record["seconds"], 9.0)
            self.assertEqual(len(record["chapters"]), 2)
            self.assertEqual(record["chapters"][1]["start_s"], 5.0)
            self.assertEqual(audiobook_projects.read_project(config, result["project_id"])[1], raw)
            self.assertFalse(result["publication_authorized"])
            self.assertFalse(result["workbench_admitted"])
            self.assertFalse((root / "audiobooks").exists())
            self.assertFalse((path.parent / "api-delivery.json").exists())
            self.assertEqual(snapshot(base), before)
            self.assertEqual(snapshot(overlay), recovery)
            self.assertEqual(workers.generations, 2)
            self.assertEqual(workers.verifications, 2)
            path.write_bytes(b"TEST M4B output")
            with self.assertRaises(SynthesisError):
                mastering.master(root, plan["plan_sha256"], job["job_id"], raw)

    def test_requires_sealed_completion_and_exact_epub(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            raw, plan, job, workers = mastering_fixture(root)
            with patch.object(audiobook, "master_default_m4b") as encode:
                with self.assertRaisesRegex(SynthesisError, "Seal the fully resolved"):
                    mastering.master(root, plan["plan_sha256"], job["job_id"], raw)
                with completion.opened(root, plan["plan_sha256"], job["job_id"]) as (base, overlay, job, plan):
                    completion.complete_book(base, overlay, job, plan, execution.Quota(base), seal_book=True)
                with self.assertRaisesRegex(SynthesisError, "exact original EPUB"):
                    mastering.master(root, plan["plan_sha256"], job["job_id"], raw + b"changed")
                encode.assert_not_called()
            self.assertFalse((root / mastering.STORE).exists())

    def test_failed_mastering_does_not_commit_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            raw, plan, job, workers = mastering_fixture(root)
            with completion.opened(root, plan["plan_sha256"], job["job_id"]) as (base, overlay, job, plan):
                completion.complete_book(base, overlay, job, plan, execution.Quota(base), seal_book=True)
                before, recovery = snapshot(base), snapshot(overlay)
            with patch.object(audiobook, "master_default_m4b", side_effect=SynthesisError("fixture failure")):
                with self.assertRaisesRegex(SynthesisError, "fixture failure"):
                    mastering.master(root, plan["plan_sha256"], job["job_id"], raw, ffmpeg="fixture")
            self.assertFalse((root / mastering.STORE / plan["plan_sha256"]).exists())
            self.assertEqual(snapshot(base), before)
            self.assertEqual(snapshot(overlay), recovery)
            with patch.object(audiobook, "master_default_m4b", side_effect=fake_master):
                result = mastering.master(root, plan["plan_sha256"], job["job_id"], raw, ffmpeg="fixture")
            self.assertTrue(result["handoff_sha256"])


class CudaAdmissionTests(unittest.TestCase):
    def make_bundle(self, root):
        raw, plan, job, _ = mastering_fixture(root)
        with completion.opened(root, plan["plan_sha256"], job["job_id"]) as (base, overlay, job, plan):
            completion.complete_book(base, overlay, job, plan, execution.Quota(base), seal_book=True)
        with patch.object(audiobook, "master_default_m4b", side_effect=fake_master):
            handoff = mastering.master(root, plan["plan_sha256"], job["job_id"], raw, ffmpeg="fixture")
        verified = mastering.verify_handoff(root, plan["plan_sha256"], job["job_id"], raw)
        self.assertEqual(verified, handoff)
        return root / mastering.STORE / plan["plan_sha256"], verified

    def test_admit_and_replay_without_publication(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            bundle, handoff = self.make_bundle(root / "private")
            before = snapshot(bundle)
            config = {"work_dir": str(root / "native")}
            opts = {"plan": handoff["plan_sha256"], "job": handoff["job_id"],
                    "digest": handoff["handoff_sha256"]}
            receipt = admission.admit(config, bundle, handoff, **opts)
            self.assertTrue(receipt["workbench_admitted"])
            self.assertFalse(receipt["publication_authorized"])
            book, path = audiobook_library.record_for(config, handoff["job_id"])
            self.assertEqual(book["book_id"], handoff["book_id"])
            self.assertEqual(audiobook_projects.list_projects(config)["projects"][0]["project_id"],
                             handoff["project_id"])
            self.assertFalse((path.parent / "api-delivery.json").exists())
            self.assertFalse((path.parent / "delivery.json").exists())
            native_before = snapshot(root / "native")
            self.assertEqual(admission.admit(config, bundle, handoff, **opts), receipt)
            self.assertEqual(snapshot(root / "native"), native_before)
            self.assertEqual(snapshot(bundle), before)

    def test_changed_audio_refused_before_native_commit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            bundle, handoff = self.make_bundle(root / "private")
            audio_path = bundle / "audiobooks" / handoff["job_id"] / "book.m4b"
            audio_path.write_bytes(b"TEST M4B output")
            config = {"work_dir": str(root / "native")}
            with self.assertRaisesRegex(SynthesisError, "audio changed"):
                admission.admit(config, bundle, handoff, plan=handoff["plan_sha256"],
                                job=handoff["job_id"], digest=handoff["handoff_sha256"])
            self.assertEqual(audiobook_library.list_books(config)["books"], [])
            self.assertEqual(audiobook_projects.list_projects(config)["projects"], [])

    def test_wrong_handoff_identity_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            bundle, handoff = self.make_bundle(root / "private")
            with self.assertRaises(SynthesisError):
                admission.admit({"work_dir": str(root / "native")}, bundle, handoff,
                                plan=handoff["plan_sha256"], job=handoff["job_id"], digest="0" * 64)
            self.assertFalse((root / "native").exists())


class CudaWorkbenchTests(unittest.TestCase):
    def test_native_wire_constants_match_wsl_protocol(self):
        self.assertEqual(native.EXECUTION_STORE, execution.STORE)
        self.assertEqual(native.RUN_SCHEMA, execution.RUN_SCHEMA)
        self.assertEqual(native.MASTERED_STORE, mastering.STORE)
        self.assertEqual(admission.SCHEMA, mastering.SCHEMA)
        self.assertEqual(native.SCHEMA, bridge.SCHEMA)

    def test_scan_partial_and_preview_replay_without_worker(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            source, review, plan, job = fixture(2)
            job = execution.identity(source, review, plan, job["model_sha256"], job["reference_profile_sha256"],
                                     job["verifier_sha256"], job["worker_runtimes"], execution.implementation_identity())
            workers = Workers(job)
            execution.run(root, source, review, plan, job, workers, max_new=1)
            before = snapshot(root / execution.STORE)
            state = bridge.scan(root, plan["plan_sha256"], job["job_id"])
            self.assertEqual(state["accepted"], [0])
            self.assertEqual(state["processed"], 1)
            self.assertEqual(bridge.scan(root, plan["plan_sha256"], job["job_id"], preview_index=0),
                             (job["job_id"], audio()))
            with self.assertRaises(SynthesisError):
                bridge.scan(root, plan["plan_sha256"], job["job_id"], preview_index=1)
            self.assertEqual(snapshot(root / execution.STORE), before)
            self.assertEqual(workers.generations, 1)

    def test_review_bridge_binds_exact_audio_and_verification(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            plan, job, workers = review_fixture(root)
            state = bridge.scan(root, plan["plan_sha256"], job["job_id"])
            self.assertEqual(state["accepted"], [1])
            self.assertEqual(state["flagged"], [0])
            with completion.opened(root, plan["plan_sha256"], job["job_id"]) as (base, overlay, job, plan):
                before = snapshot(base)
                segment, row, previous = bridge.target(base, job, plan, 0)
                detail = bridge.detail(base, overlay, job, plan, segment, row, previous)
                attempt = detail["pieces"][0]["attempts"][0]
                choice = {"piece": 0, **{k: attempt[k] for k in
                                         ("attempt", "audio_sha256", "verification_sha256")}}
                quota = execution.Quota(base)
                with self.assertRaises(SynthesisError):
                    bridge.approve(base, overlay, job, plan, segment, row, previous,
                                   [{**choice, "audio_sha256": "0" * 64}], quota)
                self.assertFalse(overlay.exists())
                self.assertEqual(bridge.approve(base, overlay, job, plan, segment, row, previous,
                                                [choice], quota)["state"], "accepted")
                self.assertEqual(snapshot(base), before)
            state = bridge.scan(root, plan["plan_sha256"], job["job_id"])
            self.assertEqual(state["accepted"], [0, 1])
            self.assertEqual(state["flagged"], [])
            self.assertEqual(workers.generations, 2)

    def test_native_planner_selects_modern_only_for_configured_cuda(self):
        with tempfile.TemporaryDirectory() as temp:
            source, review, modern, _ = fixture(2)
            legacy = create_plan(source, review)
            config = {"backend": "cuda", "work_dir": str(Path(temp).resolve())}
            self.assertEqual(narrator.workbench_plan(config, source, review, legacy), modern)
            with self.assertRaises(narrator.NarratorUIError):
                narrator.workbench_plan(config, source, review, legacy, restored=legacy["plan_sha256"])
            self.assertEqual(narrator.workbench_plan({"work_dir": config["work_dir"]},
                                                    source, review, legacy), legacy)

    def test_native_book_uses_cuda_review_then_existing_finish_path(self):
        source, review, plan, job = fixture(2)
        workbench = narrator.NarratorWorkbench()
        config = {"backend": "cuda", "work_dir": "/private/work"}
        book = {"config": config, "source": source, "review": review, "plan": plan,
                "epub_raw": b"fixture", "job_id": None, "completed": 0, "state": "checking",
                "paused": False, "cancelled": False, "wake": threading.Event()}
        workbench.book = book
        workbench.running = True
        flagged = {"job_id": job["job_id"], "accepted": [1], "flagged": [0], "pending": [],
                   "audio_frames": 96000, "processed": 2}
        accepted = {**flagged, "accepted": [0, 1], "flagged": [], "audio_frames": 192000}
        record = {"job_id": job["job_id"], "book_id": "a" * 64, "title": "Fixture",
                  "seconds": 9, "chapters": [], "m4b_bytes": 10}
        with patch.object(native, "persist_inputs"), patch.object(native, "scan", return_value=flagged), \
                patch.object(native, "master_and_admit") as master:
            workbench.run_book()
            self.assertEqual(book["state"], "needs_review")
            self.assertEqual(book["review_passages"][0]["index"], 0)
            self.assertFalse(workbench.running)
            master.assert_not_called()
        book["cuda_regenerate"] = [0]
        workbench.running = True
        with patch.object(native, "persist_inputs"), patch.object(native, "scan", side_effect=[flagged, accepted]), \
                patch.object(native, "regenerate") as regen, \
                patch.object(native, "master_and_admit", return_value=record) as master:
            workbench.run_book()
            regen.assert_called_once_with(config, plan, job["job_id"], 0)
            master.assert_called_once()
            self.assertEqual(book["state"], "ready")
            self.assertEqual(book["assembled"]["book_id"], record["book_id"])
            self.assertFalse(workbench.running)


class CudaEtaTests(unittest.TestCase):
    def test_eta_counts_processed_passages_and_uses_verified_audio_timing(self):
        book = {"state": "running", "plan": {"segment_count": 13}, "completed": 3,
                "flagged": {3}, "active_seconds": 240,
                "synthesis_sample": {"segments": 4, "active_s": 240}}
        metrics = narrator.synthesis_metrics(book, 1000)
        self.assertEqual(metrics["eta_state"], "estimated")
        self.assertEqual(metrics["eta_s"], 540)
        self.assertEqual(metrics["segments_per_minute"], 1.0)
        self.assertIsNone(metrics["audio_realtime_factor"])
        book["synthesis_sample"].update(frames=24000 * 120, frame_active_s=240)
        self.assertEqual(narrator.synthesis_metrics(book, 1000)["audio_realtime_factor"], 0.5)
        book["batch_started"] = 1000
        self.assertEqual(narrator.synthesis_metrics(book, 1181)["eta_state"], "stale")
        book["state"] = "paused"
        self.assertIsNone(narrator.synthesis_metrics(book, 1181)["eta_s"])

    def test_resume_does_not_count_old_checkpoints_as_new_work(self):
        book = {"state": "running", "plan": {"segment_count": 100}, "completed": 81,
                "flagged": set(), "active_seconds": 20,
                "synthesis_sample": {"segments": 1, "active_s": 20}}
        self.assertEqual(narrator.synthesis_metrics(book, 1000)["eta_state"], "measuring")


@unittest.skipIf(os.name == "nt", "CUDA deletion transaction runs inside WSL")
class CudaCleanupTests(unittest.TestCase):
    def fixture(self, root):
        bundle, handoff = CudaAdmissionTests.make_bundle(self, root / "fitbaus-cuda-workbench")
        config = {"work_dir": str(root / "fitbaus-narrator-preview")}
        admission.admit(config, bundle, handoff, plan=handoff["plan_sha256"],
                        job=handoff["job_id"], digest=handoff["handoff_sha256"])
        return config, handoff

    def test_delete_includes_nested_cuda_stores_and_preserves_unrelated_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            config, handoff = self.fixture(root)
            other = root / "fitbaus-cuda-workbench" / execution.STORE / ("0" * 64)
            other.mkdir()
            (other / "keep").write_bytes(b"unrelated")
            plan = cleanup.deletion_plan(config, "version", handoff["project_id"])
            self.assertEqual(plan["job_count"], 1)
            self.assertEqual(plan["output_count"], 1)
            self.assertEqual({k for k, _ in plan["targets"]},
                             {"projects", "audiobooks", *cleanup.CUDA_KINDS})
            paths = [cleanup.target_path(Path(config["work_dir"]), *t) for t in plan["targets"]]
            self.assertGreater(plan["bytes"], 0)
            directory = cleanup.target_path(Path(config["work_dir"]), execution.STORE, handoff["plan_sha256"])
            lock_before = (directory / "job.lock").stat()
            rename = os.rename

            def windows_sharing(source, destination):
                source = Path(source)
                if source in (directory, directory / "job.lock"):
                    raise PermissionError("fixture: Windows refuses rename of locked directory")
                with self.assertRaises(SynthesisError):
                    with job_lock(directory):
                        pass
                return rename(source, destination)

            with patch.object(cleanup.os, "rename", side_effect=windows_sharing):
                result = cleanup.execute_deletion(config, "version", handoff["project_id"], plan["token"])
            self.assertFalse(result["cleanup_pending"])
            self.assertEqual(snapshot(directory), {Path("job.lock"): b"\0"})
            self.assertEqual((directory / "job.lock").stat().st_ino, lock_before.st_ino)
            self.assertTrue(all(not p.exists() for p in paths if p != directory))
            with job_lock(directory):
                self.assertTrue(cleanup.lock_only_execution(directory))
            self.assertEqual((other / "keep").read_bytes(), b"unrelated")

    def test_busy_job_and_changed_snapshot_refuse_deletion(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            config, handoff = self.fixture(root)
            native_root = Path(config["work_dir"])
            directory = cleanup.target_path(native_root, execution.STORE, handoff["plan_sha256"])
            plan = cleanup.deletion_plan(config, "version", handoff["project_id"])
            with job_lock(directory), self.assertRaises(SynthesisError):
                cleanup.execute_deletion(config, "version", handoff["project_id"], plan["token"])
            (directory / "changed").write_bytes(b"changed")
            with self.assertRaises(SynthesisError):
                cleanup.execute_deletion(config, "version", handoff["project_id"], plan["token"])
            self.assertTrue(directory.exists())
            self.assertFalse(cleanup.pending_cleanup(config))

    def test_nested_symlink_and_hardlink_refuse_review(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            config, handoff = self.fixture(root)
            directory = cleanup.target_path(Path(config["work_dir"]), execution.STORE, handoff["plan_sha256"])
            outside = root / "outside"
            outside.write_bytes(b"keep")
            link = directory / "link"
            link.symlink_to(outside)
            with self.assertRaises(SynthesisError):
                cleanup.deletion_plan(config, "version", handoff["project_id"])
            link.unlink()
            os.link(outside, link)
            with self.assertRaises(SynthesisError):
                cleanup.deletion_plan(config, "version", handoff["project_id"])
            self.assertEqual(outside.read_bytes(), b"keep")

    def test_interrupted_staging_rolls_back_nested_cuda_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            config, handoff = self.fixture(root)
            native_root = Path(config["work_dir"])
            plan = cleanup.deletion_plan(config, "version", handoff["project_id"])
            directory = cleanup.target_path(native_root, execution.STORE, handoff["plan_sha256"])
            before = snapshot(directory)
            folder = native_root / cleanup.TRASH / ("a" * 32)
            folder.mkdir(parents=True)
            cleanup.transaction_record(folder, plan["targets"], "staging")
            os.rename(directory, folder / cleanup.staged_name(execution.STORE, handoff["plan_sha256"]))
            self.assertFalse(directory.exists())
            cleanup.recover_cleanup(config)
            self.assertEqual(snapshot(directory), before)
            self.assertFalse(cleanup.pending_cleanup(config))

    def test_partial_execution_move_rolls_back_with_original_lock_held(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            config, handoff = self.fixture(root)
            native_root = Path(config["work_dir"])
            directory = cleanup.target_path(native_root, execution.STORE, handoff["plan_sha256"])
            before = snapshot(root)
            plan = cleanup.deletion_plan(config, "version", handoff["project_id"])
            rename = os.rename
            moved = []

            def fail_second(source, destination):
                source = Path(source)
                if source.parent == directory:
                    if moved:
                        raise PermissionError("fixture: second execution child is busy")
                    moved.append(source)
                return rename(source, destination)

            with patch.object(cleanup.os, "rename", side_effect=fail_second):
                with self.assertRaisesRegex(SynthesisError, "original storage restored"):
                    cleanup.execute_deletion(config, "version", handoff["project_id"], plan["token"])
            self.assertEqual(len(moved), 1)
            self.assertEqual(snapshot(root), before)
            self.assertFalse(cleanup.pending_cleanup(config))

    def test_interrupted_child_staging_recovers_and_refuses_conflicting_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            config, handoff = self.fixture(root)
            native_root = Path(config["work_dir"])
            ident = handoff["plan_sha256"]
            directory = cleanup.target_path(native_root, execution.STORE, ident)
            before = snapshot(root)
            plan = cleanup.deletion_plan(config, "version", handoff["project_id"])
            folder = native_root / cleanup.TRASH / ("b" * 32)
            folder.mkdir(parents=True)
            staged = folder / cleanup.staged_name(execution.STORE, ident)
            fingerprint = cleanup.execution_fingerprint(cleanup.execution_contents(directory))
            cleanup.transaction_record(folder, plan["targets"], "staging",
                                       execution_inventory={ident: fingerprint})
            staged.mkdir()
            os.rename(directory / "job.json", staged / "job.json")
            with job_lock(directory), self.assertRaises(SynthesisError):
                cleanup.recover_cleanup(config)
            (directory / "unexpected").write_bytes(b"new execution")
            with self.assertRaisesRegex(SynthesisError, "rollback inventory changed"):
                cleanup.recover_cleanup(config)
            self.assertTrue((staged / "job.json").is_file())
            self.assertEqual((directory / "unexpected").read_bytes(), b"new execution")
            (directory / "unexpected").unlink()
            cleanup.recover_cleanup(config)
            self.assertEqual(snapshot(root), before)
            self.assertFalse(cleanup.pending_cleanup(config))

    def test_committed_cleanup_resumes_without_moving_or_deleting_lock(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            config, handoff = self.fixture(root)
            native_root = Path(config["work_dir"])
            directory = cleanup.target_path(native_root, execution.STORE, handoff["plan_sha256"])
            plan = cleanup.deletion_plan(config, "version", handoff["project_id"])
            with patch.object(cleanup.shutil, "rmtree", side_effect=OSError("fixture: interrupted purge")):
                result = cleanup.execute_deletion(config, "version", handoff["project_id"], plan["token"])
            self.assertTrue(result["cleanup_pending"])
            self.assertTrue(cleanup.lock_only_execution(directory))
            with job_lock(directory), self.assertRaises(SynthesisError):
                cleanup.recover_cleanup(config)
            (directory / "new-checkpoint").write_bytes(b"keep")
            with self.assertRaisesRegex(SynthesisError, "new execution storage"):
                cleanup.recover_cleanup(config)
            self.assertEqual((directory / "new-checkpoint").read_bytes(), b"keep")
            (directory / "new-checkpoint").unlink()
            cleanup.recover_cleanup(config)
            self.assertTrue(cleanup.lock_only_execution(directory))
            self.assertFalse(cleanup.pending_cleanup(config))

    def test_published_book_requires_remote_verification_before_release(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            config, handoff = self.fixture(root)
            job = handoff["job_id"]
            project = handoff["project_id"]
            book = handoff["book_id"]
            target = {"server": "http://fixture", "account": "a", "library": "b",
                      "folder": "c", "root": "/fixture"}
            api_delivery.write_receipt(config, job, book, project, target, "indexed")
            with self.assertRaises(SynthesisError):
                cleanup.deletion_plan(config, "version", project)
            plan = cleanup.release_plan(config, job)
            self.assertEqual({k for k, _ in plan["targets"]}, {"local-audio", *cleanup.CUDA_KINDS})
            with patch.object(api_delivery, "check_api_index", return_value={"state": "not_indexed"}):
                with self.assertRaises(SynthesisError):
                    cleanup.release_local(config, None, job, plan["token"])
            self.assertTrue(audiobook_library.record_for(config, job)[1].exists())
            with patch.object(api_delivery, "check_api_index",
                              return_value={"state": "indexed", "item_id": "fixture"}):
                result = cleanup.release_local(config, None, job, plan["token"])
            self.assertFalse(result["cleanup_pending"])
            record, local = audiobook_library.retained_record(config, job)
            self.assertFalse(local)
            self.assertEqual(record["book_id"], book)
            self.assertIsNotNone(audiobook_library.release_proof(config, record))
            self.assertEqual(audiobook_projects.list_projects(config)["projects"][0]["project_id"], project)
            directory = cleanup.target_path(Path(config["work_dir"]), execution.STORE, handoff["plan_sha256"])
            self.assertTrue(cleanup.lock_only_execution(directory))
            self.assertEqual(cleanup.cuda_targets(Path(config["work_dir"]),
                             audiobook_projects.list_projects(config)["projects"][0], book=record), [])
            self.assertTrue(all(not cleanup.target_path(Path(config["work_dir"]), k, ident).exists()
                                for k, ident in plan["targets"] if k != execution.STORE))


class CudaSourceCandidateTests(unittest.TestCase):
    def test_candidate_replays_original_source_and_piece_timing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            private = root / "fitbaus-cuda-workbench"
            bundle, handoff = CudaAdmissionTests.make_bundle(self, private)
            config = {"work_dir": str(root / "fitbaus-narrator-preview"), "backend": "cuda"}
            admission.admit(config, bundle, handoff, plan=handoff["plan_sha256"],
                            job=handoff["job_id"], digest=handoff["handoff_sha256"])
            before = snapshot(private)
            frames = 9 * 24000
            streams = {"streams": [{"codec_name": "aac", "profile": "LC", "sample_rate": "24000",
                                    "channels": 1, "time_base": "1/24000", "start_pts": 0,
                                    "duration_ts": frames}]}
            first = {"packets": [{"pts": -1024, "duration": 1024, "side_data_list": [
                {"side_data_type": "Skip Samples", "skip_samples": 1024, "discard_padding": 0}]}]}

            def compare(executable, path, plan, timeline, load):
                self.assertEqual(timeline["program_frames"], frames)
                for segment in plan["segments"]:
                    self.assertEqual(load(segment), audio())
                return {"basis": "fixture-alignment"}

            args = (private, handoff["plan_sha256"], handoff["job_id"], handoff["project_id"],
                    handoff["book_id"], handoff["handoff_sha256"])
            with patch.object(source_candidate, "probe_audio", return_value=(streams, first)), \
                    patch.object(source_candidate, "verify_decoded", side_effect=compare):
                candidate = source_candidate.build(*args, ffprobe="fixture", ffmpeg="fixture")
            self.assertEqual(candidate["timing_granularity"], "accepted-piece")
            self.assertFalse(candidate["publication_authorized"])
            self.assertEqual([(row["start_frame"], row["end_frame"]) for row in candidate["piece_ranges"]],
                             [(0, 96000), (120000, 216000)])
            self.assertEqual([row["text"] for row in candidate["windows"][0]["cues"]],
                             ["The quick brown fox jumps over the lazy dog."] * 2)
            self.assertEqual(snapshot(private), before)
            record, path = audiobook_library.record_for(config, handoff["job_id"])

            def run(command):
                output = Path(command[command.index("--output") + 1])
                raw = canonical(candidate)
                atomic_bytes(output, raw)
                return {"job_id": record["job_id"], "report_sha256": sha(raw)}

            with patch.object(native, "command", side_effect=lambda config, module, args: [module, *args]), \
                    patch.object(narrator, "wsl_path", side_effect=lambda config, path: str(path)), \
                    patch.object(narrator, "run_command", side_effect=run):
                self.assertEqual(source_binding.cuda_candidate(config, record, path, handoff["project_id"]),
                                 candidate)
                timeline_path = path.parent / "source-timeline.json"
                timeline = read_object(timeline_path, 64 * 1024 * 1024)
                timeline["program_frames"] += 1
                atomic_bytes(timeline_path, canonical(timeline))
                with self.assertRaises(SynthesisError):
                    source_binding.cuda_candidate(config, record, path, handoff["project_id"])

    def test_candidate_refuses_wrong_handoff_before_decode(self):
        with tempfile.TemporaryDirectory() as temp:
            private = Path(temp).resolve()
            _, handoff = CudaAdmissionTests.make_bundle(self, private)
            with patch.object(source_candidate, "probe_audio") as probe, \
                    patch.object(source_candidate, "verify_decoded") as decode:
                with self.assertRaises(SynthesisError):
                    source_candidate.build(private, handoff["plan_sha256"], handoff["job_id"],
                                           handoff["project_id"], handoff["book_id"], "0" * 64,
                                           ffprobe="fixture", ffmpeg="fixture")
                probe.assert_not_called()
                decode.assert_not_called()


if __name__ == "__main__":
    unittest.main()
