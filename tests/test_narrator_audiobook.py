import io
import json
import math
import shutil
import struct
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path
from unittest.mock import ANY, patch

from transcriber.narrator_source import manifest, section
from transcriber.narrator_synthesis import canonical, seal, sha
from transcriber.workbench.audiobook import (
    MASTERED_BOOK_SCHEMA, MASTERING_POLICY, assemble_checkpoint_program, assemble_program, cover_from_epub,
    ffmetadata, master_m4b, mastering_gain, measure_loudness, mux_m4b, read_wav, sanitize_ascii, valid_mastering,
)
from transcriber.workbench.narrator import (
    AUDIOBOOK_BUDGET, NarratorUIError, NarratorWorkbench, audiobook_plan,
)


def fixture():
    return manifest(b"private source", "epub", "Fixture", "Author", [
        section(0, {"spine_index": 0, "member": "one.xhtml", "linear": True},
                "First chapter text here. " * 40, {}),
        section(1, {"spine_index": 1, "member": "two.xhtml", "linear": True},
                "Second chapter text here. " * 40, {}),
        section(2, {"spine_index": 2, "member": "three.xhtml", "linear": True},
                "", {"nonlinear_spine_entry": 1}),
    ], extraction={"engine": "fixture"})


def request(source, sections):
    return {"manifest_sha256": source["manifest_sha256"], "sections": sections,
            "reviewed": True, "license": True}


def tone(frames, amplitude=10000):
    return [int(amplitude) if i % 2 == 0 else int(-amplitude) for i in range(frames)]


def wav_bytes(frames):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(24000)
        audio.writeframes(struct.pack("<%dh" % len(frames), *frames))
    return stream.getvalue()


class AudiobookPlanTests(unittest.TestCase):
    def test_requires_acks_and_nonempty_eligible_selection(self):
        source = fixture()
        good = request(source, [0, 1])
        for changes in ({"reviewed": False}, {"license": False}, {"sections": []},
                        {"sections": [0, 99]}, {"sections": [2]}, {"sections": [0, 0.5]},
                        {"sections": "01"}, {"manifest_sha256": "a" * 64}):
            with self.subTest(changes=changes), self.assertRaises(NarratorUIError):
                audiobook_plan(source, {**good, **changes})
        with self.assertRaises(NarratorUIError):
            audiobook_plan(None, good)

    def test_includes_selected_sections_in_reading_order(self):
        source = fixture()
        review, plan = audiobook_plan(source, request(source, [1, 0]))
        self.assertEqual(plan["omitted_sections"], [2])
        self.assertTrue(all(s["section_index"] in (0, 1) for s in plan["segments"]))
        self.assertEqual([s["section_index"] for s in plan["segments"][:2]], [0, 0])
        self.assertFalse(plan["synthesis_qualified"])
        self.assertEqual(review["sections"][0]["decision"], "include")
        self.assertEqual(review["sections"][2]["decision"], "omit")


class AssemblyTests(unittest.TestCase):
    def test_peak_ceiling_and_chapter_timing(self):
        loud = tone(24000, 32767)
        quiet = tone(48000, 1000)
        raw, chapters, seconds = assemble_program([loud, quiet])
        self.assertEqual(len(chapters), 2)
        self.assertAlmostEqual(chapters[0]["end_s"], 1.0, places=2)
        self.assertAlmostEqual(chapters[1]["start_s"], 2.0, places=2)
        self.assertAlmostEqual(seconds, 4.0, places=2)
        self.assertEqual(chapters[0]["title"], "Section 1")
        program = read_wav(raw)
        self.assertEqual(len(program), 24000 + 24000 + 48000)
        peak = max(abs(sample) for sample in program) / 32768.0
        self.assertLessEqual(peak, 10.0 ** (-3.0 / 20.0) + 1e-4)
        self.assertGreaterEqual(peak, 0.70)
        self.assertTrue(all(sample == 0 for sample in program[24000:48000]))

    def test_streaming_program_groups_multiple_segments(self):
        segments = [{"index": 0, "section_index": 1}, {"index": 1, "section_index": 1},
                    {"index": 2, "section_index": 3}]
        inputs = [wav_bytes(tone(24000, 2000)), wav_bytes(tone(24000, 3000)),
                  wav_bytes(tone(24000, 32767))]
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "program.wav"
            chapters, duration = assemble_checkpoint_program(segments, inputs.__getitem__, path,
                                                            {1: "First", 3: "Later"})
            self.assertEqual([row["title"] for row in chapters], ["First", "Later"])
            self.assertEqual(duration, 4.0)
            self.assertEqual(chapters[1]["start_s"], 3.0)
            samples = read_wav(path.read_bytes())
            self.assertEqual(len(samples), 96000)
            self.assertEqual(samples[48000:72000], [0] * 24000)

    def test_quiet_audio_passes_through_unchanged(self):
        frames = tone(24000, 1000)
        raw, _, _ = assemble_program([frames])
        self.assertEqual(read_wav(raw), frames)

    def test_rejects_empty_or_silent_sections(self):
        with self.assertRaises(Exception):
            assemble_program([[]])
        with self.assertRaises(Exception):
            assemble_program([[0] * 24000])

    def test_ffmetadata_is_ascii_chapters(self):
        chapters = [{"title": "Section 1", "start_s": 0.0, "end_s": 1.5},
                    {"title": "Section 2", "start_s": 2.5, "end_s": 4.0}]
        meta = ffmetadata("Title", "Author", chapters).decode("ascii")
        self.assertIn("START=0", meta)
        self.assertIn("END=1500", meta)
        self.assertIn("START=2500", meta)

    def test_sanitize_ascii(self):
        self.assertEqual(sanitize_ascii("  Héllo—world  ", 8), "H?llo?wo")
        self.assertEqual(sanitize_ascii("", 8), "Untitled")

    def test_cover_from_epub(self):
        opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="b">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>T</dc:title></metadata>
<manifest><item id="c" href="cover.jpg" media-type="image/jpeg" properties="cover-image"/>
<item id="x" href="x.xhtml" media-type="application/xhtml+xml"/></manifest>
<spine><itemref idref="x"/></spine></package>"""
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("mimetype", "application/epub+zip")
            archive.writestr("META-INF/container.xml",
                             '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"'
                             ' version="1.0"><rootfiles><rootfile full-path="OEBPS/content.opf"'
                             ' media-type="application/oebps-package+xml"/></rootfiles></container>')
            archive.writestr("OEBPS/content.opf", opf)
            archive.writestr("OEBPS/cover.jpg", b"\xff\xd8" + b"\x00" * 100)
            archive.writestr("OEBPS/x.xhtml", "<html/>")
        cover = cover_from_epub(stream.getvalue())
        self.assertEqual(cover, (b"\xff\xd8" + b"\x00" * 100, "image/jpeg"))
        self.assertIsNone(cover_from_epub(b"not a zip"))
        bare = io.BytesIO()
        with zipfile.ZipFile(bare, "w") as archive:
            archive.writestr("mimetype", "application/epub+zip")
        self.assertIsNone(cover_from_epub(bare.getvalue()))

    def test_mastering_gain_limits(self):
        self.assertEqual(mastering_gain(-30.0, -20.0), 11.0)
        self.assertEqual(mastering_gain(-50.0, -30.0), 12.0)
        self.assertEqual(mastering_gain(-30.0, -5.0), 1.0)
        self.assertEqual(mastering_gain(-12.0, -3.0), -7.0)
        self.assertEqual(mastering_gain(None, -20.0), 0.0)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required for mastering test")
    def test_mastering_measures_encoded_output(self):
        frames = [round(1800 * math.sin(2 * math.pi * 440 * index / 24000))
                  for index in range(24000 * 3)]
        raw, chapters, _ = assemble_program([frames])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            wav = root / "program.wav"
            meta = root / "chapters.ffmeta"
            out = root / "book.m4b"
            wav.write_bytes(raw)
            meta.write_bytes(ffmetadata("Title", "Author", chapters))
            events = []
            result = master_m4b(shutil.which("ffmpeg"), wav, meta, None, "Title", "Author", out,
                                progress=events.append, seconds=3.0)
            self.assertEqual(list(dict.fromkeys(event["stage"] for event in events)),
                             ["analyze_loudness", "encode_m4b", "verify_output"])
            self.assertTrue(any(event["completed"] > 0 for event in events))
            self.assertTrue(all(0 <= event["completed"] < 100 and event["total"] == 100
                                for event in events))
            self.assertTrue(valid_mastering(result))
            self.assertGreater(result["gain_db"], 0)
            self.assertAlmostEqual(result["output_lufs"], -19.0, delta=0.8)
            self.assertLessEqual(result["output_true_peak_dbtp"], -3.0)
            self.assertEqual(wav.read_bytes(), raw)
            self.assertEqual(measure_loudness(shutil.which("ffmpeg"), out),
                             (result["output_lufs"], result["output_true_peak_dbtp"]))

    def test_checkpoint_assembly_reports_both_measured_passes(self):
        segments = [{"index": 0, "section_index": 0}, {"index": 1, "section_index": 1}]
        raw = wav_bytes(tone(2400))
        events = []
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "program.wav"
            assemble_checkpoint_program(segments, lambda index: raw, destination, {}, progress=events.append)
            self.assertTrue(destination.is_file())
        self.assertEqual([(event["stage"], event["completed"], event["total"]) for event in events],
                         [(stage, count, 2) for stage in ("verify_checkpoints", "assemble_chapters")
                          for count in range(3)])

    def test_mastering_retry_reports_a_new_attempt_without_claiming_completion(self):
        events = []
        with patch("transcriber.workbench.audiobook.measure_loudness",
                   side_effect=[(-25.0, -8.0), (-19.0, -2.0), (-20.5, -4.0)]), \
                patch("transcriber.workbench.audiobook.mux_m4b") as mux:
            result = master_m4b("ffmpeg", None, None, None, "T", "A", None,
                                progress=events.append, seconds=10)
        self.assertEqual([(event["stage"], event["attempt"]) for event in events],
                         [("analyze_loudness", 1), ("encode_m4b", 1), ("verify_output", 1),
                          ("encode_m4b", 2), ("verify_output", 2)])
        self.assertEqual(mux.call_count, 2)
        self.assertTrue(valid_mastering(result))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required for mux test")
    def test_mux_m4b_with_chapters(self):
        raw, chapters, _ = assemble_program([tone(24000, 8000)])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "program.wav").write_bytes(raw)
            (root / "chapters.ffmeta").write_bytes(ffmetadata("T", "A", chapters))
            out = root / "book.m4b"
            mux_m4b(shutil.which("ffmpeg"), root / "program.wav",
                    root / "chapters.ffmeta", None, "T", "A", out)
            self.assertGreater(out.stat().st_size, 0)


class AudiobookWorkerTests(unittest.TestCase):
    def test_restart_after_all_checkpoints_masters_without_breeze(self):
        from transcriber.narrator_synthesis import JOB_SCHEMA, checkpoint
        from transcriber.workbench.audiobook_projects import save_project
        from transcriber.workbench.audiobook_lifecycle import save_intent, read_intent
        source = fixture()
        _, plan = audiobook_plan(source, request(source, [0]))
        job = seal({"schema": JOB_SCHEMA, "plan_sha256": plan["plan_sha256"],
                    "segment_count": plan["segment_count"], "adapter_sha256": "a" * 64,
                    "reference_profile_sha256": "b" * 64,
                    "research_only": True, "synthesis_qualified": False}, "job_id")
        raw = wav_bytes(tone(24))
        with tempfile.TemporaryDirectory() as temporary:
            config = {"work_dir": temporary}
            project = save_project(config, source, plan, b"private source")
            target = {"server": "http://example.test", "account": "account",
                      "library": "library", "folder": "folder", "root": "/books"}
            saved = save_intent(config, project, None, target, None)
            folder = Path(temporary) / "narrator-research" / job["job_id"]
            folder.mkdir(parents=True)
            (folder / "job.json").write_bytes(canonical(job))
            for segment in plan["segments"]:
                stem = "%06d" % segment["index"]
                (folder / (stem + ".wav")).write_bytes(raw)
                (folder / (stem + ".json")).write_bytes(canonical(checkpoint(job["job_id"], segment, raw)))
            app = NarratorWorkbench()
            assembled = {"book_id": "c" * 64, "title": "T", "seconds": 1.0,
                         "chapters": [{}], "m4b_bytes": 10, "job_id": job["job_id"]}
            with patch("transcriber.workbench.narrator.read_config", return_value=config), \
                    patch("transcriber.workbench.narrator.prepare_epub", return_value=source), \
                    patch("transcriber.workbench.narrator.threading.Thread"), \
                    patch("transcriber.workbench.narrator.render_preview") as render, \
                    patch("transcriber.workbench.narrator.assemble_audiobook", return_value=(None, assembled)) as assemble, \
                    patch("transcriber.workbench.narrator.api_delivery.prepare_delivery"), \
                    patch("transcriber.workbench.narrator.api_delivery.api_summary", return_value={"state": "transferred"}):
                restored = app.restore_project({"project_id": project["project_id"]})
                self.assertEqual(restored["intent"]["destination_key"], saved["destination_key"])
                self.assertEqual(restored["recovery"]["completed_segments"], plan["segment_count"])
                sender_calls = []
                app.create({**request(source, [0]), "deliver_to_abs": True},
                           api_target=target, api_sender=lambda *args: sender_calls.append(args))
                app.run_book()
                render.assert_not_called()
                self.assertEqual(assemble.call_count, 1)
                self.assertEqual(len(sender_calls), 1)
                self.assertEqual(app.book["generated"], 0)
                self.assertEqual(app.book["state"], "ready")
                self.assertEqual(app.book["delivery"], "transferred")
                self.assertEqual(read_intent(config, project), saved)

    def test_create_pause_resume_cancel_transitions(self):
        app = NarratorWorkbench()
        app.source = fixture()
        app.epub_raw = b"epub"
        with patch("transcriber.workbench.narrator.render_preview") as render, \
             patch("transcriber.workbench.narrator.assemble_audiobook") as assemble:
            total = audiobook_plan(app.source, request(app.source, [0, 1]))[1]["segment_count"]
            render.return_value = (None, {"job_id": "a" * 64, "completed_segments": total,
                                          "segment_count": total})
            assemble.return_value = (None, {"book_id": "b" * 64, "title": "T",
                                            "seconds": 1.0, "chapters": [{"t": 1}],
                                            "m4b_bytes": 10, "job_id": "a" * 64})
            with patch("transcriber.workbench.narrator.read_config", return_value={"work_dir": "w"}), \
                 patch("transcriber.workbench.narrator.save_project"), \
                 patch("transcriber.workbench.narrator.lifecycle.save_intent", side_effect=lambda c, p, d, a, recovery: {"recovery_job": recovery}), \
             patch("transcriber.workbench.narrator.threading.Thread"):
                app.create(request(app.source, [0, 1]))
            app.run_book()
            self.assertEqual(app.book["state"], "ready")
            self.assertFalse(app.running)
            with self.assertRaises(NarratorUIError):
                app.pause()
            with self.assertRaises(NarratorUIError):
                app.cancel()

    def test_automatic_delivery_failure_keeps_mastered_book_ready(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                app = NarratorWorkbench()
                app.source = fixture()
                app.epub_raw = b"epub"
                total = audiobook_plan(app.source, request(app.source, [0, 1]))[1]["segment_count"]
                report = {"job_id": "a" * 64, "completed_segments": total, "segment_count": total}
                assembled = {"book_id": "b" * 64, "title": "T", "seconds": 1.0,
                             "chapters": [{"t": 1}], "m4b_bytes": 10, "job_id": "a" * 64}
                with patch("transcriber.workbench.narrator.read_config", return_value={"work_dir": "w"}), \
                     patch("transcriber.workbench.narrator.save_project", return_value={"project_id": "c" * 64}), \
                     patch("transcriber.workbench.narrator.lifecycle.save_intent", side_effect=lambda c, p, d, a, recovery: {"recovery_job": recovery}), \
                     patch("transcriber.workbench.narrator.destination_identity", return_value="d" * 64), \
                     patch("transcriber.workbench.narrator.threading.Thread"), \
                     patch("transcriber.workbench.narrator.render_preview", return_value=(None, report)), \
                     patch("transcriber.workbench.narrator.assemble_audiobook", return_value=(None, assembled)), \
                     patch("transcriber.workbench.narrator.deliver_project") as deliver:
                    if fail:
                        deliver.side_effect = OSError("share unavailable")
                    else:
                        deliver.return_value = {"bundle": True}
                    app.create({**request(app.source, [0, 1]), "deliver_to_abs": True})
                    app.run_book()
                    deliver.assert_called_once_with({"work_dir": "w"}, "a" * 64, "b" * 64, "c" * 64, "d" * 64)
                self.assertEqual(app.book["state"], "ready")
                self.assertEqual(app.book["delivery"], "failed" if fail else "transferred")
                self.assertIsNone(app.book["error"])
                self.assertFalse(app.running)

    def test_completed_chapter_recovery_never_invokes_synthesis(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                app = NarratorWorkbench()
                app.source = fixture()
                app.epub_raw = b"epub"
                total = audiobook_plan(app.source, request(app.source, [0]))[1]["segment_count"]
                report = {"job_id": "a" * 64, "adapter_sha256": "e" * 64,
                          "completed_segments": total, "segment_count": total,
                          "audio_frames": 24 * total, "generated_segments": 0}
                assembled = {"book_id": "b" * 64, "title": "T", "seconds": 1.0,
                             "chapters": [{}], "m4b_bytes": 10, "job_id": "a" * 64}
                with patch("transcriber.workbench.narrator.read_config", return_value={"work_dir": "w"}), \
                     patch("transcriber.workbench.narrator.save_project", return_value={"project_id": "c" * 64}), \
                     patch("transcriber.workbench.narrator.lifecycle.save_intent", side_effect=lambda c, p, d, a, recovery: {"recovery_job": recovery}), \
                     patch("transcriber.workbench.narrator.destination_identity", return_value="d" * 64), \
                     patch("transcriber.workbench.narrator.threading.Thread"), \
                     patch("transcriber.workbench.narrator.recover_completed_chapters", return_value=report) as recover, \
                     patch("transcriber.workbench.narrator.render_preview") as render, \
                     patch("transcriber.workbench.narrator.assemble_audiobook", return_value=(None, assembled)) as assemble, \
                     patch("transcriber.workbench.narrator.deliver_project", return_value={"bundle": True}) as deliver:
                    if fail:
                        recover.side_effect = OSError("checkpoint unavailable")
                    app.create({**request(app.source, [0]), "recover_from_job": "f" * 64,
                                "deliver_to_abs": True})
                    self.assertEqual(app.book["state"], "assembling")
                    app.run_book()
                    render.assert_not_called()
                    recover.assert_called_once_with({"work_dir": "w"}, app.source, app.book["review"],
                                                    app.book["plan"], "f" * 64)
                    if fail:
                        assemble.assert_not_called()
                        deliver.assert_not_called()
                        self.assertEqual(app.book["state"], "failed")
                    else:
                        assemble.assert_called_once_with({"work_dir": "w"}, app.source, app.book["plan"],
                                                         report, app.epub_raw, progress=ANY)
                        deliver.assert_called_once_with({"work_dir": "w"}, "a" * 64, "b" * 64,
                                                        "c" * 64, "d" * 64)
                        self.assertEqual(app.book["state"], "ready")
                        self.assertEqual(app.book["completed"], total)
                        self.assertEqual(app.book["generated"], 0)
                        self.assertEqual(app.book["delivery"], "transferred")
                    self.assertFalse(app.running)

    def test_cancel_between_invocations_keeps_checkpoints(self):
        app = NarratorWorkbench()
        source = fixture()
        app.source = source
        app.epub_raw = b"epub"
        calls = []

        def fake_render(config, src, review, plan, budget, progress):
            self.assertEqual(budget, AUDIOBOOK_BUDGET)
            calls.append(1)
            app.cancel()
            self.assertEqual(app.book["state"], "cancelling")
            return None, {"job_id": "a" * 64, "completed_segments": 1,
                          "segment_count": plan["segment_count"]}

        with patch("transcriber.workbench.narrator.render_preview", side_effect=fake_render), \
             patch("transcriber.workbench.narrator.read_config", return_value={"work_dir": "w"}), \
             patch("transcriber.workbench.narrator.save_project"), \
             patch("transcriber.workbench.narrator.lifecycle.save_intent", side_effect=lambda c, p, d, a, recovery: {"recovery_job": recovery}), \
             patch("transcriber.workbench.narrator.threading.Thread"), \
             patch("transcriber.workbench.narrator.assemble_audiobook") as assemble:
            app.create(request(source, [0, 1]))
            app.run_book()
            assemble.assert_not_called()
        self.assertEqual(app.book["state"], "cancelled")
        self.assertEqual(app.book["completed"], 1)
        self.assertEqual(len(calls), 1)
        self.assertFalse(app.running)

    def test_pause_stops_worker_at_segment_boundary_then_resumes(self):
        import threading
        import time as time_module
        from transcriber.workbench.narrator import command_for, stop_request_path
        app = NarratorWorkbench()
        source = fixture()
        app.source = source
        app.epub_raw = b"epub"
        with tempfile.TemporaryDirectory() as temporary:
            config = {"work_dir": temporary, "distribution": "Ubuntu", "python": "/p", "model_sha256": "c" * 64,
                      **{key: "/x" for key in ("profile", "reference_audio", "reference_text",
                                               "breeze_checkout", "model")}}
            stops = []

            def fake_render(config_, src, review, plan, budget, progress):
                stop = stop_request_path(config_, plan)
                stops.append(stop.exists())
                if len(stops) == 1:
                    stop.parent.mkdir(parents=True)  # render_preview persists inputs here
                    app.pause()
                    self.assertTrue(stop.exists())  # worker is asked to stop after its current segment
                    # Pause landed before the first new segment: zero progress is a clean stop.
                    return None, {"job_id": "a" * 64, "completed_segments": 0,
                                  "segment_count": plan["segment_count"]}
                return None, {"job_id": "a" * 64, "completed_segments": plan["segment_count"],
                              "segment_count": plan["segment_count"]}

            with patch("transcriber.workbench.narrator.render_preview", side_effect=fake_render), \
                 patch("transcriber.workbench.narrator.read_config", return_value=config), \
                 patch("transcriber.workbench.narrator.save_project"), \
                 patch("transcriber.workbench.narrator.lifecycle.save_intent", side_effect=lambda c, p, d, a, recovery: {"recovery_job": recovery}), \
                 patch("transcriber.workbench.narrator.assemble_audiobook") as assemble:
                assemble.return_value = (None, {"book_id": "b" * 64, "title": "T", "seconds": 1.0,
                                                "chapters": [{}], "m4b_bytes": 10, "job_id": "a" * 64})
                with patch("transcriber.workbench.narrator.threading.Thread"):
                    app.create(request(source, [0, 1]))
                worker = threading.Thread(target=app.run_book)
                worker.start()
                deadline = time_module.monotonic() + 5
                while app.book["state"] != "paused" and time_module.monotonic() < deadline:
                    time_module.sleep(0.01)
                self.assertEqual(app.book["state"], "paused")
                self.assertIsNone(app.book["error"])
                app.resume()
                worker.join(5)
            self.assertEqual(app.book["state"], "ready")
            self.assertEqual(stops, [False, False])  # each invocation starts without a stale request
            with patch("transcriber.workbench.narrator.wsl_path", side_effect=lambda c, p: "/mnt/" + Path(p).name):
                command = command_for(config, Path(temporary) / "inputs" / "plan", 8, True)
            self.assertIn("FITBAUS_NARRATOR_STOP_FILE=/mnt/plan/stop-request", command)
            with patch("transcriber.workbench.narrator.wsl_path", side_effect=lambda c, p: "/mnt/" + Path(p).name):
                self.assertFalse(any(arg.startswith("FITBAUS_NARRATOR_STOP_FILE=")
                                     for arg in command_for(config, Path(temporary) / "inputs" / "plan", 1, False)))

    def test_invocation_without_progress_still_fails_unless_stop_requested(self):
        app = NarratorWorkbench()
        source = fixture()
        app.source = source
        app.epub_raw = b"epub"

        def stalled(config, src, review, plan, budget, progress):
            return None, {"job_id": "a" * 64, "completed_segments": 0,
                          "segment_count": plan["segment_count"]}

        with patch("transcriber.workbench.narrator.render_preview", side_effect=stalled), \
             patch("transcriber.workbench.narrator.read_config", return_value={"work_dir": "w"}), \
             patch("transcriber.workbench.narrator.save_project"), \
             patch("transcriber.workbench.narrator.lifecycle.save_intent", side_effect=lambda c, p, d, a, recovery: {"recovery_job": recovery}), \
             patch("transcriber.workbench.narrator.threading.Thread"), \
             patch("transcriber.workbench.narrator.assemble_audiobook") as assemble:
            app.create(request(source, [0, 1]))
            app.run_book()
            assemble.assert_not_called()
        self.assertEqual(app.book["state"], "failed")

    def test_cancel_during_final_invocation_prevents_assembly(self):
        app = NarratorWorkbench()
        app.source = fixture()
        app.epub_raw = b"epub"

        def render(config, source, review, plan, budget, progress):
            app.cancel()
            self.assertEqual(app.book["state"], "cancelling")
            return None, {"job_id": "a" * 64, "completed_segments": plan["segment_count"],
                          "segment_count": plan["segment_count"]}
        with patch("transcriber.workbench.narrator.read_config", return_value={"work_dir": "w"}), \
             patch("transcriber.workbench.narrator.save_project"), \
             patch("transcriber.workbench.narrator.lifecycle.save_intent", side_effect=lambda c, p, d, a, recovery: {"recovery_job": recovery}), \
             patch("transcriber.workbench.narrator.threading.Thread"), \
             patch("transcriber.workbench.narrator.render_preview", side_effect=render), \
             patch("transcriber.workbench.narrator.assemble_audiobook") as assemble:
            app.create(request(app.source, [0, 1]))
            app.run_book()
            assemble.assert_not_called()
        self.assertEqual(app.book["state"], "cancelled")
        self.assertFalse(app.running)

    def test_live_progress_reports_retained_and_new_audio(self):
        app = NarratorWorkbench()
        source = fixture()
        _, plan = audiobook_plan(source, request(source, [0, 1]))
        import time as time_module
        book = {"plan": plan, "source": source, "config": {"work_dir": "w", "model_sha256": "c" * 64},
                "completed": 0, "state": "running", "error": None, "started": time_module.monotonic(),
                "assembled": None, "job_id": None}
        app.book = book
        event = {"job_id": "a" * 64, "adapter_sha256": "b" * 64,
                 "model_sha256": "c" * 64, "plan_sha256": plan["plan_sha256"],
                 "segment_count": plan["segment_count"], "completed_segments": 1,
                 "generated_segments": 0, "audio_frames": 24000}
        with patch("transcriber.workbench.narrator.verified_audio") as verify:
            baseline = app.observe_progress(book, event, None, 0)
            self.assertEqual(baseline, 1)
            self.assertEqual(app.book_status()["audio_seconds"], 1)
            self.assertIsNone(app.book_status()["eta_s"])
            next_event = {**event, "completed_segments": 2, "generated_segments": 1, "audio_frames": 48000}
            app.observe_progress(book, next_event, baseline, 0)
            self.assertEqual(app.book_status()["completed_segments"], 2)
            self.assertEqual(app.book_status()["audio_seconds"], 2)
            self.assertEqual(verify.call_count, 2)
            with self.assertRaises(ValueError):
                app.observe_progress(book, event, baseline, 0)
            with self.assertRaises(ValueError):
                app.observe_progress(book, {**next_event, "job_id": "d" * 64}, baseline, 0)

    def test_book_status_reports_per_section_progress(self):
        app = NarratorWorkbench()
        source = fixture()
        review_plan = audiobook_plan(source, request(source, [0, 1]))
        import time as time_module
        app.book = {"plan": review_plan[1], "source": source, "completed": 0,
                    "state": "running", "error": None, "started": time_module.monotonic(),
                    "assembled": None, "job_id": None}
        status = app.book_status()
        self.assertEqual(status["completed_segments"], 0)
        self.assertIsNone(status["eta_s"])
        self.assertEqual(len(status["sections"]), 2)
        self.assertEqual(status["state"], "running")

    def test_mastered_record_is_backward_compatible_with_library(self):
        from transcriber.workbench.audiobook_library import list_books, open_verified
        with tempfile.TemporaryDirectory() as temporary:
            config = {"work_dir": temporary}
            job = "c" * 64
            directory = Path(temporary) / "audiobooks" / job
            directory.mkdir(parents=True)
            mastering = {"policy": MASTERING_POLICY, "target_lufs": -19.0,
                         "true_peak_limit_dbtp": -3.0, "input_lufs": -25.0,
                         "input_true_peak_dbtp": -12.0, "gain_db": 6.0,
                         "output_lufs": -19.1, "output_true_peak_dbtp": -6.0}
            fields = {"schema": MASTERED_BOOK_SCHEMA, "job_id": job,
                      "plan_sha256": "d" * 64, "title": "T", "author": "A",
                      "chapters": [], "seconds": 1.0, "m4b_sha256": sha(b"audio"),
                      "m4b_bytes": 5, "peak_dbfs": -3.0, "chapter_pause_s": 1.0,
                      "bitrate": "64k", "research_only": True,
                      "synthesis_qualified": False, "mastering": mastering}
            (directory / "book.m4b").write_bytes(b"audio")
            (directory / "book.json").write_bytes(canonical(seal(fields, "book_id")))
            self.assertEqual(list_books(config)["books"][0]["mastering"], mastering)
            stream, size = open_verified(config, job)
            with stream:
                self.assertEqual(stream.read(), b"audio")
            self.assertEqual(size, 5)
            mastering["output_true_peak_dbtp"] = -2.0
            (directory / "book.json").write_bytes(canonical(seal(fields, "book_id")))
            self.assertEqual(list_books(config)["skipped"], 1)

    def test_assembly_never_retains_uncompressed_program(self):
        from transcriber.workbench import narrator
        source = fixture()
        _, plan = audiobook_plan(source, request(source, [0, 1]))
        result = {"job_id": "a" * 64, "completed_segments": plan["segment_count"]}
        seen = []

        def fake_master(ffmpeg, wav, meta, cover, title, author, out, *, progress=None, seconds=None):
            seen.append(wav.stat().st_size)
            out.write_bytes(b"m4b")
            return {"gain_db": 0.0}

        def failing_master(ffmpeg, wav, meta, cover, title, author, out, *, progress=None, seconds=None):
            self.assertTrue(wav.is_file())
            raise narrator.SynthesisError("Mastered audiobook exceeded the true-peak ceiling")

        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(narrator, "verified_audio", return_value=wav_bytes(tone(2400))), \
                patch.object(narrator, "require_ffmpeg", return_value="ffmpeg"):
            config = {"work_dir": temporary}
            with patch.object(narrator, "master_m4b", side_effect=fake_master):
                directory, book = narrator.assemble_audiobook(config, source, plan, result, b"not an epub")
            self.assertGreater(seen[0], 2400 * 2 * plan["segment_count"])
            self.assertEqual((directory / "book.m4b").read_bytes(), b"m4b")
            self.assertEqual(book["m4b_sha256"], sha(b"m4b"))
            self.assertFalse((directory / "program.wav").exists())
            timeline_path = directory / "source-timeline.json"
            timeline_raw = timeline_path.read_bytes()
            timeline = json.loads(timeline_raw)
            self.assertEqual(timeline["book_id"], book["book_id"])
            self.assertEqual(timeline["m4b_sha256"], book["m4b_sha256"])
            self.assertEqual(timeline["text_basis"], "intended-source-text")
            self.assertFalse(timeline["playback_qualified"])
            self.assertEqual(timeline["program_frames"], 2400 * plan["segment_count"] + 24000)
            cursor = 0
            previous = None
            for segment, row in zip(plan["segments"], timeline["segments"]):
                if previous is not None and previous != segment["section_index"]:
                    cursor += 24000
                self.assertEqual(row["start_frame"], cursor)
                self.assertEqual(row["end_frame"], cursor + 2400)
                self.assertEqual(row["source_text"], segment["text"])
                self.assertEqual(row["source_text_sha256"], segment["text_sha256"])
                self.assertEqual(row["checkpoint_audio_sha256"], sha(wav_bytes(tone(2400))))
                cursor += 2400
                previous = segment["section_index"]
            from transcriber.workbench import narrator_timeline
            self.assertEqual(narrator_timeline.build_timeline(plan, book, timeline["segments"]), timeline)
            invalid = [dict(row) for row in timeline["segments"]]
            invalid[0]["start_frame"] += 1
            with self.assertRaises(narrator.SynthesisError):
                narrator_timeline.build_timeline(plan, book, invalid)
            with self.assertRaises(narrator.SynthesisError):
                narrator_timeline.build_timeline(plan, book, timeline["segments"][:-1])
            with patch.object(narrator, "master_m4b", side_effect=failing_master):
                with self.assertRaises(narrator.SynthesisError):
                    narrator.assemble_audiobook(config, source, plan, result, b"not an epub")
            self.assertFalse((directory / "program.wav").exists())
            self.assertEqual((directory / "book.m4b").read_bytes(), b"m4b")
            self.assertEqual(sorted(path.name for path in directory.iterdir()),
                             ["book.json", "book.m4b", "chapters.ffmeta", "source-timeline.json"])
            self.assertEqual(timeline_path.read_bytes(), timeline_raw)

    def test_audiobook_serves_only_verified_bytes(self):
        app = NarratorWorkbench()
        with tempfile.TemporaryDirectory() as temporary:
            config = {"work_dir": temporary}
            job = "c" * 64
            directory = Path(temporary) / "audiobooks" / job
            directory.mkdir(parents=True)
            record = seal({"schema": "fitbaus.narrator-audiobook/v1", "job_id": job,
                           "plan_sha256": "d" * 64, "title": "T", "author": "A",
                           "chapters": [], "seconds": 0.0, "m4b_sha256": sha(b"audio"),
                           "m4b_bytes": 5, "peak_dbfs": -3.0, "chapter_pause_s": 1.0,
                           "bitrate": "64k", "research_only": True,
                           "synthesis_qualified": False}, "book_id")
            (directory / "book.json").write_bytes(canonical(record))
            (directory / "book.m4b").write_bytes(b"audio")
            app.book = {"config": config, "assembled": {"book_id": record["book_id"]},
                        "record": record}
            self.assertEqual(app.audiobook(job), b"audio")
            with patch("transcriber.workbench.narrator.read_config", return_value=config):
                with self.assertRaises(NarratorUIError):
                    app.audiobook("e" * 64)
                reopened = NarratorWorkbench()
                self.assertEqual(reopened.library()["books"][0]["job_id"], job)
                self.assertEqual(reopened.audiobook(job), b"audio")
                self.assertEqual(reopened.library()["skipped"], 0)
                (directory / "book.m4b").write_bytes(b"other")
                with self.assertRaises(NarratorUIError):
                    reopened.audiobook(job)
                (directory / "book.m4b").write_bytes(b"audio")
                (directory / "book.json").write_bytes(b"{}")
                self.assertEqual(reopened.library()["skipped"], 1)
                self.assertEqual(reopened.library()["books"], [])
                (directory / "book.json").write_bytes(canonical(record))
            (directory / "book.m4b").write_bytes(b"tampered!")
            with self.assertRaises(NarratorUIError):
                app.audiobook(job)


class LimitedMasteringPromotionTests(unittest.TestCase):
    def test_default_record_and_legacy_validation(self):
        from transcriber.workbench import audiobook as audio
        from transcriber import narrator_mastering_limiter as limiter
        trial = {"policy": limiter.NAME, "target_lufs": -19.0, "true_peak_limit_dbtp": -3.0,
                 "input_lufs": -23.28, "input_true_peak_dbtp": -4.02, "gain_db": 4.28,
                 "limiter_ceiling_dbfs": -4.0, "output_lufs": -19.02, "output_true_peak_dbtp": -3.77,
                 "target_met": True, "attempt": 1, "qualified": False}
        with patch.object(limiter, "master_limited", return_value=trial) as master:
            record = audio.master_default_m4b("ffmpeg", None, None, None, "T", "A", None, seconds=3)
        master.assert_called_once()
        self.assertNotIn("qualified", record)
        self.assertEqual(record["policy"], audio.DEFAULT_MASTERING_POLICY)
        self.assertTrue(audio.valid_mastering(record))
        for changes in ({"target_met": False}, {"attempt": True}, {"limiter_ceiling_dbfs": -2.0},
                        {"output_true_peak_dbtp": -2.99}, {"output_lufs": None}, {"qualified": True}):
            self.assertFalse(audio.valid_mastering({**record, **changes}))
        legacy = {key: value for key, value in record.items()
                  if key not in ("limiter_ceiling_dbfs", "target_met", "attempt")}
        legacy["policy"] = audio.MASTERING_POLICY
        self.assertTrue(audio.valid_mastering(legacy))

    def test_limiter_progress_and_peak_retry(self):
        from transcriber.workbench import audiobook as audio
        from transcriber import narrator_mastering_limiter as limiter
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "book.m4b"
            path.write_bytes(b"fixture")
            events = []
            with patch.object(audio, "measure_loudness", side_effect=[(-23.3,-3),(-19,-2.8),(-19.2,-3.5)]), \
                    patch.object(audio, "run_ffmpeg", return_value=type("R", (), {"returncode":0})()) as run:
                record = audio.master_default_m4b("ffmpeg", path, path, None, "T", "A", path,
                                                   seconds=3, progress=events.append)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(record["attempt"], 2)
            self.assertEqual([(e["stage"], e["attempt"]) for e in events],
                             [("analyze_loudness",1),("encode_m4b",1),("verify_output",1),
                              ("encode_m4b",2),("verify_output",2)])
            self.assertTrue(audio.valid_mastering(record))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required for limiter test")
    def test_default_mastering_measured_output(self):
        from transcriber.workbench import audiobook as audio
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            program, meta, out = root / "program.wav", root / "chapters.ffmeta", root / "book.m4b"
            raw, chapters, seconds = assemble_program([tone(72000, 1800)])
            program.write_bytes(raw)
            meta.write_bytes(ffmetadata("T","A",chapters))
            record = audio.master_default_m4b(shutil.which("ffmpeg"),program,meta,None,"T","A",out,seconds=seconds)
            self.assertTrue(audio.valid_mastering(record))
            self.assertLessEqual(record["output_true_peak_dbtp"],-3)
            self.assertEqual(program.read_bytes(),raw)
            self.assertEqual(measure_loudness(shutil.which("ffmpeg"),out),
                             (record["output_lufs"],record["output_true_peak_dbtp"]))


if __name__ == "__main__":
    unittest.main()
