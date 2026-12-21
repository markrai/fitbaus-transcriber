import io
from html.parser import HTMLParser
import json
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from transcriber.narrator_source import manifest, section
from transcriber.narrator_synthesis import canonical, checkpoint, seal
from transcriber.workbench.narrator import (
    NarratorUIError, NarratorWorkbench, audiobook_plan, preview_plan, recover_completed_chapters,
    restored_progress, run_command, synthesis_metrics, verified_audio,
)
from transcriber.workbench.server import load_static_assets


def fixture():
    return manifest(b"private source", "epub", "Fixture", "Author", [
        section(0, {"spine_index": 0, "member": "one.xhtml", "linear": True},
                "A complete sentence. " * 100, {}),
        section(1, {"spine_index": 1, "member": "two.xhtml", "linear": True},
                "Omitted section.", {}),
    ], extraction={"engine": "fixture"})


def request(source):
    return {"manifest_sha256": source["manifest_sha256"], "section": 0,
            "reviewed": True, "license": True}


class NarratorWorkbenchTests(unittest.TestCase):
    def test_synthesis_eta_requires_verified_progress_and_excludes_inactive_stages(self):
        book = {"state": "running", "plan": {"segment_count": 100}, "completed": 50,
                "generated": 2, "active_seconds": 20, "batch_started": 100,
                "synthesis_sample": {"segments": 2, "frames": 240000, "active_s": 20}}
        metrics = synthesis_metrics(book, 110)
        self.assertEqual(metrics["eta_state"], "measuring")
        self.assertIsNone(metrics["eta_s"])
        book["completed"] = 53
        book["synthesis_sample"] = {"segments": 5, "frames": 1200000, "active_s": 40}
        metrics = synthesis_metrics(book, 120)
        self.assertEqual(metrics["eta_s"], 376)
        self.assertEqual(metrics["segments_per_minute"], 7.5)
        self.assertEqual(metrics["audio_realtime_factor"], 1.25)
        self.assertEqual(metrics["synthesis_active_s"], 40)
        self.assertEqual(synthesis_metrics(book, 150)["eta_s"], 376)
        stale = synthesis_metrics(book, 241)
        self.assertEqual(stale["eta_state"], "stale")
        self.assertIsNone(stale["eta_s"])
        self.assertIsNone(stale["segments_per_minute"])
        book.pop("batch_started")
        book["active_seconds"] = 40
        for state in ("checking", "paused", "pausing", "cancelling", "assembling", "ready", "failed", "cancelled"):
            with self.subTest(state=state):
                book["state"] = state
                metrics = synthesis_metrics(book, 1000)
                self.assertEqual(metrics["synthesis_active_s"], 40)
                self.assertEqual(metrics["eta_state"], "inactive")
                self.assertIsNone(metrics["eta_s"])

    def test_checkpoint_measurement_excludes_retained_audio_and_duplicate_events(self):
        source = manifest(b"private source", "epub", "Throughput fixture", "Author", [
            section(0, {"spine_index": 0, "member": "one.xhtml", "linear": True},
                    "A complete sentence. " * 300, {}),
        ], extraction={"engine": "fixture"})
        _, plan = audiobook_plan(source, {"manifest_sha256": source["manifest_sha256"],
                                        "reviewed": True, "license": True, "sections": [0]})
        self.assertGreaterEqual(plan["segment_count"], 4)
        narrator = NarratorWorkbench()
        book = {"plan": plan, "config": {"model_sha256": "a" * 64, "work_dir": "."},
                "completed": 0, "state": "running", "batch_started": 100}
        narrator.book = book
        event = {"plan_sha256": plan["plan_sha256"], "model_sha256": "a" * 64,
                 "segment_count": plan["segment_count"], "job_id": "b" * 64,
                 "adapter_sha256": "c" * 64, "completed_segments": 1,
                 "generated_segments": 0, "audio_frames": 240000}
        with patch("transcriber.workbench.narrator.verified_audio"), \
                patch("transcriber.workbench.narrator.time.monotonic", return_value=105):
            baseline = narrator.observe_progress(book, event, None, 0)
            self.assertNotIn("synthesis_sample", book)
        event.update(completed_segments=4, generated_segments=3, audio_frames=384000)
        with patch("transcriber.workbench.narrator.verified_audio"), \
                patch("transcriber.workbench.narrator.time.monotonic", return_value=130):
            narrator.observe_progress(book, event, baseline, 0)
            narrator.observe_progress(book, event, baseline, 0)
        self.assertEqual(book["synthesis_sample"], {"segments": 3, "frames": 144000, "active_s": 30})

    def test_preview_requires_both_acknowledgements_and_exact_source(self):
        source = fixture()
        for changes in ({"reviewed": False}, {"license": False}, {"section": True},
                        {"section": 999}, {"manifest_sha256": "a" * 64}, {"path": "/private"},
                        {"max_new": True}, {"max_new": 0}, {"max_new": 5}, {"max_new": "4"}):
            with self.subTest(changes=changes), self.assertRaises(NarratorUIError):
                preview_plan(source, {**request(source), **changes})
        review, plan = preview_plan(source, request(source))
        self.assertEqual(plan["omitted_sections"], [1])
        self.assertEqual("".join(s["text"] for s in plan["segments"]), source["sections"][0]["text"])
        self.assertFalse(plan["synthesis_qualified"])
        self.assertEqual(review["sections"][0]["decision"], "include")
        for budget in (1, 2, 3, 4):
            self.assertEqual(preview_plan(source, {**request(source), "max_new": budget}), (review, plan))

    def test_upload_reuses_preparation_and_rejects_replacement_while_running(self):
        app = NarratorWorkbench()
        with patch("transcriber.workbench.narrator.prepare_epub", return_value=fixture()) as prepare:
            source = app.prepare(b"epub")
            prepare.assert_called_once_with(b"epub")
        self.assertNotIn("text", source["sections"][0])
        row = app.section(source["manifest_sha256"], 0)
        self.assertIn("A complete sentence.", row["text"])
        app.running = True
        with self.assertRaises(NarratorUIError) as failure:
            app.prepare(b"other")
        self.assertEqual(failure.exception.status, 409)
        with self.assertRaises(NarratorUIError):
            app.start(request(fixture()))

    def test_clear_loaded_epub_resets_only_editor_state(self):
        app = NarratorWorkbench()
        with patch("transcriber.workbench.narrator.prepare_epub", return_value=fixture()):
            source = app.prepare(b"epub")
        app.titles = {0: "Title"}
        app.cover = (b"cover", "image/png")
        app.result = app.book = app.recovery = {"saved": True}
        app.restored_plan_sha256 = "a" * 64
        app.restored_sections = [0]
        app.restored_intent = {"mode": "local"}
        app.restored_mastered = True
        app.error = app.recovery_error = "old error"
        app.state = "ready"
        with patch("transcriber.workbench.narrator.read_config", side_effect=AssertionError("No disk operations")), \
                patch("transcriber.workbench.narrator.cleanup") as cleanup:
            self.assertEqual(app.clear_source({"manifest_sha256": source["manifest_sha256"]}), {"cleared": True})
            self.assertEqual(cleanup.mock_calls, [])
        for name in ("source", "epub_raw", "cover", "result", "book", "recovery", "recovery_error",
                     "restored_plan_sha256", "restored_sections", "restored_intent", "error"):
            self.assertIsNone(getattr(app, name), name)
        self.assertEqual(app.titles, {})
        self.assertFalse(app.restored_mastered)
        self.assertEqual(app.state, "idle")
        with patch("transcriber.workbench.narrator.read_config"), \
                patch("transcriber.workbench.narrator.destination_identity", return_value=None):
            status = app.status()
        self.assertIsNone(status["source"])
        self.assertIsNone(status["preview"])
        self.assertIsNone(status["audiobook"])
        with patch("transcriber.workbench.narrator.prepare_epub", return_value=fixture()):
            self.assertEqual(app.prepare(b"epub")["manifest_sha256"], source["manifest_sha256"])

    def test_clear_loaded_epub_rejects_stale_identity_and_busy_editor(self):
        app = NarratorWorkbench()
        with patch("transcriber.workbench.narrator.prepare_epub", return_value=fixture()):
            source = app.prepare(b"epub")
        exact = {"manifest_sha256": source["manifest_sha256"]}
        for body in ({}, {"manifest_sha256": "invalid"}, {**exact, "delete": True},
                     {"manifest_sha256": "f" * 64}):
            with self.assertRaises(NarratorUIError):
                app.clear_source(body)
            self.assertEqual(app.source["manifest_sha256"], exact["manifest_sha256"])
        app.running = True
        with self.assertRaises(NarratorUIError) as busy:
            app.clear_source(exact)
        self.assertEqual(busy.exception.status, 409)
        app.running = False
        with app.delivery_lock:
            with self.assertRaises(NarratorUIError) as busy:
                app.clear_source(exact)
            self.assertEqual(busy.exception.status, 409)
        self.assertEqual(app.epub_raw, b"epub")
        app.clear_source(exact)
        with self.assertRaises(NarratorUIError) as stale:
            app.clear_source(exact)
        self.assertEqual(stale.exception.status, 409)

    def test_audio_is_bound_to_plan_and_completion_marker(self):
        source = fixture()
        _, plan = preview_plan(source, request(source))
        job = seal({"plan_sha256": plan["plan_sha256"], "segment_count": plan["segment_count"],
                    "adapter_sha256": "b" * 64, "research_only": True}, "job_id")
        result = {"job_id": job["job_id"], "adapter_sha256": "b" * 64, "completed_segments": 1}
        stream = io.BytesIO()
        with wave.open(stream, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(24000)
            audio.writeframes(b"\x01\x00" * 24)
        raw = stream.getvalue()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / "narrator-research" / job["job_id"]
            directory.mkdir(parents=True)
            (directory / "job.json").write_bytes(canonical(job))
            (directory / "000000.wav").write_bytes(raw)
            marker = directory / "000000.json"
            marker.write_bytes(canonical(checkpoint(job["job_id"], plan["segments"][0], raw)))
            self.assertEqual(verified_audio(root, plan, result, 0), raw)
            app = NarratorWorkbench()
            app.result = (root, plan, result)
            self.assertEqual(app.audio(job["job_id"], 0), raw)
            with self.assertRaises(NarratorUIError):
                app.audio("../private", 0)
            with self.assertRaises(NarratorUIError):
                app.audio(job["job_id"], 1)
            result["completed_segments"] = 2
            (directory / "000001.wav").write_bytes(raw)
            (directory / "000001.json").write_bytes(canonical(checkpoint(job["job_id"], plan["segments"][1], raw)))
            self.assertEqual(app.audio(job["job_id"], 0), raw)
            self.assertEqual(app.audio(job["job_id"], 1), raw)
            self.assertEqual(len(app.status()["preview"]["segments"]), 2)
            marker.write_text(json.dumps({"bad": True}), encoding="utf-8")
            with self.assertRaises(NarratorUIError):
                app.audio(job["job_id"], 0)

    def test_restored_progress_verifies_saved_prefix(self):
        source = fixture()
        _, plan = audiobook_plan(source, {"manifest_sha256": source["manifest_sha256"],
                                         "sections": [0], "reviewed": True, "license": True})
        job = seal({"schema": "fitbaus.narrator-research-job/v1",
                    "plan_sha256": plan["plan_sha256"], "segment_count": plan["segment_count"],
                    "adapter_sha256": "b" * 64, "reference_profile_sha256": "c" * 64,
                    "research_only": True, "synthesis_qualified": False}, "job_id")
        stream = io.BytesIO()
        with wave.open(stream, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(24000)
            audio.writeframes(b"\x01\x00" * 24)
        raw = stream.getvalue()
        with tempfile.TemporaryDirectory() as temporary:
            config = {"work_dir": temporary}
            directory = Path(temporary) / "narrator-research" / job["job_id"]
            directory.mkdir(parents=True)
            (directory / "job.json").write_bytes(canonical(job))
            self.assertIsNone(restored_progress(config, plan, source, {}))
            (directory / "000000.wav").write_bytes(raw)
            marker = directory / "000000.json"
            marker.write_bytes(canonical(checkpoint(job["job_id"], plan["segments"][0], raw)))
            recovered = restored_progress(config, plan, source, {0: "Chapter"})
            self.assertEqual(recovered["job_id"], job["job_id"])
            self.assertEqual(recovered["state"], "interrupted")
            self.assertEqual(recovered["completed_segments"], 1)
            self.assertEqual(recovered["segment_count"], plan["segment_count"])
            self.assertEqual(recovered["selection"], [0])
            self.assertEqual(recovered["sections"][0]["completed_segments"], 1)
            self.assertEqual(recovered["audio_seconds"], 0.001)
            marker.write_text('{"bad": true}', encoding="utf-8")
            with self.assertRaises(ValueError):
                restored_progress(config, plan, source, {})

    def test_recover_completed_chapters_without_synthesis(self):
        source = fixture()
        request = {"manifest_sha256": source["manifest_sha256"], "reviewed": True, "license": True}
        _, original = audiobook_plan(source, {**request, "sections": [0, 1]})
        review, plan = audiobook_plan(source, {**request, "sections": [0]})
        job = seal({"schema": "fitbaus.narrator-research-job/v1",
                    "plan_sha256": original["plan_sha256"], "segment_count": original["segment_count"],
                    "adapter_sha256": "b" * 64, "reference_profile_sha256": "c" * 64,
                    "research_only": True, "synthesis_qualified": False}, "job_id")
        stream = io.BytesIO()
        with wave.open(stream, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(24000)
            audio.writeframes(b"\x01\x00" * 24)
        raw = stream.getvalue()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = {"work_dir": temporary}
            directory = root / "narrator-research" / job["job_id"]
            directory.mkdir(parents=True)
            (directory / "job.json").write_bytes(canonical(job))
            inputs = root / "inputs" / original["plan_sha256"]
            inputs.mkdir(parents=True)
            (inputs / "plan.json").write_bytes(canonical(original))
            with self.assertRaises(ValueError):
                recover_completed_chapters(config, source, review, plan, job["job_id"])
            for segment in original["segments"]:
                if segment["section_index"] != 0:
                    continue
                stem = f'{segment["index"]:06d}'
                (directory / (stem + ".wav")).write_bytes(raw)
                (directory / (stem + ".json")).write_bytes(canonical(checkpoint(job["job_id"], segment, raw)))
            before = {path.name: path.read_bytes() for path in directory.iterdir()}
            result = recover_completed_chapters(config, source, review, plan, job["job_id"])
            self.assertNotEqual(result["job_id"], job["job_id"])
            self.assertEqual(result["generated_segments"], 0)
            self.assertEqual(result["completed_segments"], plan["segment_count"])
            self.assertEqual(result["audio_frames"], 24 * plan["segment_count"])
            for segment in plan["segments"]:
                self.assertEqual(verified_audio(root, plan, result, segment["index"]), raw)
            self.assertEqual(recover_completed_chapters(config, source, review, plan, job["job_id"]), result)
            self.assertEqual({path.name: path.read_bytes() for path in directory.iterdir()}, before)
            missing_review, missing_plan = audiobook_plan(source, {**request, "sections": [1]})
            with self.assertRaises(ValueError):
                recover_completed_chapters(config, source, missing_review, missing_plan, job["job_id"])
            (directory / "000000.wav").write_bytes(b"corrupted")
            with self.assertRaises(ValueError):
                recover_completed_chapters(config, source, review, plan, job["job_id"])

    def test_progress_pipe_and_final_report(self):
        event = {"completed_segments": 1}
        report = {"job_id": "a" * 64}
        code = ("import sys; print('FITBAUS_NARRATOR_PROGRESS ' + " + repr(json.dumps(event))
                + ", flush=True); print('x' * 70000, flush=True); print(" + repr(json.dumps(report)) + ")")
        seen = []
        self.assertEqual(run_command([sys.executable, "-c", code], seen.append), report)
        self.assertEqual(seen, [event])

    def test_breeze_failure_retains_bounded_private_output_and_safe_message(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "breeze-last-failure.log"
            code = ("import sys; print('x' * 100000); print('PRIVATE_BOOK_TEXT'); "
                    "print('Breeze reached a generation limit; segment not committed'); sys.exit(1)")
            with self.assertRaises(NarratorUIError) as failure:
                run_command([sys.executable, "-c", code], failure_log=path)
            self.assertIn("generation limit", str(failure.exception))
            self.assertIn("Private diagnostic saved", str(failure.exception))
            self.assertNotIn("PRIVATE_BOOK_TEXT", str(failure.exception))
            raw = path.read_bytes()
            self.assertLess(len(raw), 65600)
            self.assertIn(b"PRIVATE_BOOK_TEXT", raw)
            self.assertIn(b"exit code: 1", raw)

    def test_unknown_breeze_failure_reports_exit_code_without_private_output(self):
        code = "import sys; print('PRIVATE_PATH'); sys.exit(7)"
        with self.assertRaises(NarratorUIError) as failure:
            run_command([sys.executable, "-c", code])
        self.assertIn("code 7", str(failure.exception))
        self.assertNotIn("PRIVATE_PATH", str(failure.exception))

    def test_progress_observer_failure_waits_for_worker_exit(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "finished"
            code = ("from pathlib import Path; print('FITBAUS_NARRATOR_PROGRESS {}', flush=True); "
                    "Path(" + repr(str(path)) + ").write_text('finished')")

            def reject(event):
                raise ValueError("bad event")

            with self.assertRaises(ValueError):
                run_command([sys.executable, "-c", code], reject)
            self.assertEqual(path.read_text(), "finished")

    def test_native_assets_include_unified_library(self):
        class Document(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = {}
                self.scripts = []

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if "id" in attrs:
                    if attrs["id"] in self.ids:
                        raise AssertionError("Duplicate DOM id: " + attrs["id"])
                    self.ids[attrs["id"]] = attrs
                if tag == "script":
                    self.scripts.append(attrs)

        assets = load_static_assets()
        self.assertIn("/workbench.js", assets)
        self.assertEqual(assets["/"][1], assets["/narrator"][1])
        for route in ("/", "/narrator"):
            with self.subTest(route=route):
                parser = Document()
                parser.feed(assets[route][1].decode("utf-8"))
                for id_ in ("books", "start", "ebook", "book-create", "book-recovery", "book-recovery-progress", "book-use-completed", "book-finish", "book-progress-note", "book-mastering-stages", "error", "narrator-error", "narrator-status-error",
                            "abs-destination", "abs-destination-status", "abs-destination-refresh",
                            "transcriber-panel", "narrator-panel"):
                    self.assertIn(id_, parser.ids)
                for button_id, description_ids in (
                        ("book-use-completed", ["book-completed-note", "book-skip-help"]),
                        ("book-finish", ["book-finish-help"])):
                    button = parser.ids[button_id]
                    self.assertTrue(button.get("title"))
                    self.assertEqual(button["aria-describedby"].split(), description_ids)
                    for description_id in description_ids:
                        self.assertIn(description_id, parser.ids)
                self.assertEqual(parser.ids["clear-ebook"]["type"], "button")
                self.assertIn("hidden", parser.ids["clear-ebook"])
                self.assertIn("disabled", parser.ids["clear-ebook"])
                self.assertEqual(parser.ids["book-create"]["aria-describedby"], "book-create-help")
                self.assertIn("book-create-help", parser.ids)
                self.assertIn(b"Skip unfinished chapters", assets[route][1])
                self.assertIn(b"Create M4B from saved audio", assets[route][1])
                self.assertEqual(parser.ids["book-deliver"]["type"], "radio")
                self.assertIn("checked", parser.ids["book-deliver"])
                self.assertEqual(parser.ids["book-local"]["name"], parser.ids["book-deliver"]["name"])
                self.assertNotIn("checked", parser.ids["book-local"])
                self.assertNotIn("checked", parser.ids["book-license"])
                self.assertIn("book-delivery-rights", parser.ids)
                self.assertIn("hidden", parser.ids["book-abs-link"])
                self.assertIn("hidden", parser.ids["narrator-status-error"])
                self.assertEqual(parser.ids["narrator-status-error"]["role"], "status")
                self.assertIn("library-books", parser.ids)
                self.assertIn("hidden", parser.ids["book-mastered-note"])
                for id_ in ("cleanup-panel", "cleanup-recovery"):
                    self.assertIn("hidden", parser.ids[id_])
                self.assertIn("disabled", parser.ids["cleanup-confirm"])
                self.assertIn("cleanup-cancel", parser.ids)
                self.assertIn("cleanup-recover", parser.ids)
                self.assertIn(b'<h2 id="library-heading">Library</h2>', assets[route][1])
                for id_ in ("unified-library", "unified-catalog-status", "unified-empty", "new-ebook",
                            "production-editor", "transcription-details", "local-auth", "search", "refresh"):
                    self.assertIn(id_, parser.ids)
                self.assertNotIn("transcriber-mode", parser.ids)
                self.assertNotIn("narrator-mode", parser.ids)
                self.assertNotIn(b"Workbench modes", assets[route][1])
                self.assertNotIn("saved-projects", parser.ids)
                self.assertNotIn("projects-list", parser.ids)
                self.assertNotIn(b"My Audiobooks", assets[route][1])
                self.assertNotIn("hidden", parser.ids["transcriber-panel"])
                self.assertNotIn("hidden", parser.ids["narrator-panel"])
                self.assertIn("hidden", parser.ids["local-transcriber-content"])
                markup = assets[route][1].decode("utf-8")
                self.assertIn('<dialog id="local-auth"', markup)
                self.assertEqual(parser.ids["local-auth"]["aria-labelledby"], "local-auth-title")
                for button in ("local-auth-open", "local-signout-open"):
                    self.assertEqual(parser.ids[button]["aria-haspopup"], "dialog")
                    self.assertEqual(parser.ids[button]["aria-controls"], "local-auth")
                self.assertLess(markup.index('id="start"'), markup.index('id="books"'))
                self.assertIn("workbench-book-grid", parser.ids["books"]["class"])
                self.assertIn("workbench-book-grid", parser.ids["library-books"]["class"])
                for src in ("/app.js", "/narrator.js"):
                    self.assertIn({"type": "module", "src": src}, parser.scripts)
                self.assertIn({"defer": None, "src": "/workbench.js"}, parser.scripts)
                self.assertNotIn(b"{{", assets[route][1])


if __name__ == "__main__":
    unittest.main()
