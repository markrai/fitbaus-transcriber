import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.test_narrator_source import epub
from tests.test_narrator_n5 import FakeRenderer, FakeVerifier, fixture_context
from transcriber import narrator_jobs as jobs, narrator_n5, narrator_policy as policies
from transcriber import narrator_presentation as presentation
from transcriber import narrator_synthesis as synthesis
from transcriber.narrator_source import prepare_epub
from transcriber.workbench import narrator, narrator_routes
from transcriber.workbench.audiobook_projects import read_project


KEY = "mlx-b8d4-spoken-notes-v1-r1"


def fixture():
    return epub([
        ('<p>The king read [1] in the manuscript<a role="doc-noteref" href="s1.xhtml#note"><sup>[1]</sup></a>. '
         'The chronicler recorded these events for posterity.</p>', "yes"),
        ('<aside id="note" role="doc-footnote"><p>[1] The manuscript was copied in the monastery.</p></aside>', "yes"),
    ])


def prepare(raw, selection=(0, 1)):
    source = prepare_epub(raw, note_references=True)
    review = synthesis.review_template(source)
    for row in review["sections"]:
        row.update(decision="include" if row["index"] in selection else "omit", reason="fixture")
    plan = synthesis.create_plan(source, review, synthesis.PLANNER_NOTES)
    return source, review, plan


class NotePlanTests(unittest.TestCase):
    def test_selection_preserves_source_and_omits_only_the_resolved_reference(self):
        source, review, plan = prepare(fixture())
        self.assertEqual(plan["schema"], synthesis.PLAN_SCHEMA_V3)
        first, second = plan["segments"]
        self.assertEqual(first["text"], source["sections"][0]["text"])
        self.assertEqual(second["text"], source["sections"][1]["text"])
        self.assertEqual(len(first["note_omissions"]), 1)
        self.assertEqual(second["note_omissions"], [])
        row = first["note_omissions"][0]
        self.assertEqual(first["text"][row["start"]:row["end"]], "[1]")
        self.assertEqual(row["target"]["section_index"], 1)
        self.assertEqual(synthesis.verify_plan(source, review, plan, (synthesis.PLANNER_NOTES,)), plan)
        with self.assertRaises(synthesis.SynthesisError):
            synthesis.verify_plan(source, review, plan)

    def test_excluded_note_section_preserves_reference(self):
        _, _, plan = prepare(fixture(), (0,))
        self.assertEqual(plan["segments"][0]["note_omissions"], [])
        policy = policies.registered(KEY)
        segment = plan["segments"][0]
        layout = presentation.layout_segment(segment, policy)
        spoken, _ = presentation.present_piece(segment, layout["pieces"][0], presentation.NOTES_PRESENTATION)
        self.assertEqual(spoken.count("[1]"), 2)

    def test_ordinary_planner_identity_is_not_reinterpreted(self):
        source, review, note_plan = prepare(fixture())
        for planner in (synthesis.POLICY, synthesis.PLANNER_V2):
            plan = synthesis.create_plan(source, review, planner)
            self.assertNotEqual(note_plan["plan_sha256"], plan["plan_sha256"])
            self.assertTrue(all("note_omissions" not in segment for segment in plan["segments"]))
        plain = prepare_epub(fixture())
        plain_review = synthesis.review_template(plain)
        for row in plain_review["sections"]:
            row.update(decision="include", reason="fixture")
        with self.assertRaisesRegex(synthesis.SynthesisError, "sealed EPUB reference evidence"):
            synthesis.create_plan(plain, plain_review, synthesis.PLANNER_NOTES)

    def test_cli_planner_accepts_explicit_note_evidence(self):
        source, review, expected = prepare(fixture())
        with tempfile.TemporaryDirectory() as root:
            source_path = Path(root) / "source.json"
            review_path = Path(root) / "review.json"
            source_path.write_bytes(synthesis.canonical(source))
            review_path.write_bytes(synthesis.canonical(review))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(synthesis.main([str(source_path), "--review", str(review_path),
                                                 "--planner", synthesis.PLANNER_NOTES]), 0)
            self.assertEqual(json.loads(output.getvalue()), expected)

    def test_workbench_requires_matching_note_planner_and_policy(self):
        narrator_routes.checked_policy_settings({"policy": KEY, "verifier_python": "/v/bin/python",
                                                 "planner": synthesis.PLANNER_NOTES})
        with self.assertRaises(ValueError):
            narrator_routes.checked_policy_settings({"policy": KEY, "verifier_python": "/v/bin/python",
                                                     "planner": synthesis.PLANNER_V2})
        with self.assertRaises(ValueError):
            narrator_routes.checked_policy_settings({"policy": "mlx-b8d4-spoken-v1-r1",
                                                     "verifier_python": "/v/bin/python",
                                                     "planner": synthesis.PLANNER_NOTES})


class NoteSynthesisTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.raw = fixture()
        self.source, self.review, self.plan = prepare(self.raw)
        self.policy = policies.registered(KEY)

    def run_job(self, renderer, plan=None, **kwargs):
        return narrator_n5.run_policy_job(
            self.root, self.plan if plan is None else plan, "c" * 64, "d" * 64, self.policy, renderer,
            FakeVerifier(renderer), max_new=64, context=fixture_context(), **kwargs)

    def test_original_epub_is_required_before_any_job_or_render(self):
        renderer = FakeRenderer()
        with self.assertRaisesRegex(synthesis.SynthesisError, "original bounded EPUB"):
            self.run_job(renderer)
        with self.assertRaisesRegex(synthesis.SynthesisError, "Original EPUB identity"):
            self.run_job(renderer, note_epub=b"other source", note_review=self.review)
        self.assertEqual(renderer.calls, [])
        self.assertFalse((self.root / jobs.STORE).exists())

    def test_resealed_forged_evidence_cannot_authorize_an_omission(self):
        changed = copy.deepcopy(self.source)
        row = changed["extraction"]["note_references"]["references"][0]
        row["start"] = changed["sections"][0]["text"].index("[1]")
        row["end"] = row["start"] + 3
        changed = synthesis.seal({k: v for k, v in changed.items() if k != "manifest_sha256"}, "manifest_sha256")
        review = copy.deepcopy(self.review)
        review["source_manifest_sha256"] = changed["manifest_sha256"]
        plan = synthesis.create_plan(changed, review, synthesis.PLANNER_NOTES)
        renderer = FakeRenderer()
        with self.assertRaises(synthesis.SynthesisError):
            self.run_job(renderer, plan, note_epub=self.raw, note_review=review)
        self.assertEqual(renderer.calls, [])
        self.assertFalse((self.root / jobs.STORE).exists())

    def test_render_verify_and_resume_with_auditable_omission(self):
        renderer = FakeRenderer()
        result = self.run_job(renderer, note_epub=self.raw, note_review=self.review)
        self.assertEqual(result["state"], "research_complete")
        self.assertEqual(len(renderer.calls), 2)
        self.assertEqual(renderer.calls[0][0],
                         "The king read [1] in the manuscript. The chronicler recorded these events for posterity.")
        self.assertEqual(renderer.calls[1][0], self.plan["segments"][1]["text"])
        directory = self.root / jobs.STORE / result["job_id"]
        job = jobs.sealed_job(json.loads((directory / "job.json").read_bytes()))
        path = next(directory.glob("000000.l*.json"))
        record = json.loads(path.read_bytes())
        evidence = record["verification"]["presentation"]
        omissions = [e for e in evidence["edits"] if e["rule"] == "selected-note-reference"]
        self.assertEqual(len(omissions), 1)
        self.assertEqual(omissions[0]["source"], "[1]")
        self.assertEqual(omissions[0]["target"], self.plan["segments"][0]["note_omissions"][0]["target"])
        self.assertEqual(evidence["spoken_text"], renderer.calls[0][0])
        self.assertEqual(presentation.apply_spoken_edits(self.plan["segments"][0]["text"], evidence["edits"]),
                         evidence["spoken_text"])
        renderer.calls.clear()
        again = self.run_job(renderer, note_epub=self.raw, note_review=self.review)
        self.assertEqual(again["job_id"], result["job_id"])
        self.assertEqual(renderer.calls, [])
        omissions[0]["target"]["id"] = "forged"
        path.write_bytes(synthesis.canonical(record))
        with self.assertRaisesRegex(synthesis.SynthesisError, "spoken-text evidence"):
            jobs.verified_segment(directory, job, self.plan["segments"][0])

    def test_policy_planner_mismatch_is_refused(self):
        renderer = FakeRenderer()
        ordinary = synthesis.create_plan(self.source, self.review, synthesis.PLANNER_V2)
        with self.assertRaisesRegex(synthesis.SynthesisError, "sentence-notes-v1"):
            self.run_job(renderer, ordinary, note_epub=self.raw, note_review=self.review)
        self.policy = policies.registered("mlx-b8d4-pause-v1-r4")
        with self.assertRaisesRegex(synthesis.SynthesisError, "sentence-notes-v1"):
            self.run_job(renderer, note_epub=self.raw, note_review=self.review)
        self.assertEqual(renderer.calls, [])


class NoteWorkbenchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.raw = fixture()
        self.config = {"backend": "mlx", "work_dir": str(self.root), "model_sha256": "e" * 64,
                       "python": "/v/bin/python", "profile": "/p", "reference_audio": "/a",
                       "reference_text": "/t", "model": "/m", "policy": KEY,
                       "verifier_python": "/v/bin/python", "planner": synthesis.PLANNER_NOTES}
        self.calls = []
        for name, value in (("read_config", self.config), ("epub_presentation", ({}, None)),
                            ("list_books", {"books": [], "truncated": False})):
            patcher = patch.object(narrator, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(narrator.NarratorWorkbench, "require_clean_storage")
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(narrator, "run_command", side_effect=self.worker)
        self.command = patcher.start()
        self.addCleanup(patcher.stop)

    def worker(self, command, progress=None, **kwargs):
        def arg(name):
            return command[command.index(name) + 1]

        original = Path(arg("--original-epub"))
        plan = json.loads(Path(arg("--plan")).read_bytes())
        review = json.loads(Path(arg("--review")).read_bytes())
        self.assertEqual(arg("--policy"), KEY)
        self.assertEqual(original.parent, Path(arg("--plan")).parent)
        self.assertEqual(original.read_bytes(), self.raw)
        renderer = FakeRenderer()
        result = narrator_n5.run_policy_job(
            self.root, plan, "c" * 64, "d" * 64, policies.registered(KEY), renderer,
            FakeVerifier(renderer), max_new=int(arg("--max-new")), context=fixture_context(),
            note_epub=original.read_bytes(), note_review=review)
        self.calls.extend(renderer.calls)
        return {**result, "model_sha256": self.config["model_sha256"]}

    def upload(self):
        app = narrator.NarratorWorkbench()
        app.prepare(self.raw)
        return app

    def book_request(self, app, sections=(0, 1)):
        return {"manifest_sha256": app.source["manifest_sha256"], "sections": list(sections),
                "reviewed": True, "license": True}

    def test_preview_excludes_note_omission_when_target_not_selected(self):
        app = self.upload()
        self.assertNotIn("note_references", app.source["extraction"])
        request = {"manifest_sha256": app.source["manifest_sha256"], "section": 0,
                   "reviewed": True, "license": True}
        with patch.object(narrator.threading, "Thread") as thread:
            app.start(request)
        app.run(*thread.call_args.kwargs["args"])
        self.assertEqual(app.state, "ready", app.error)
        _, plan, _ = app.result
        self.assertEqual(plan["policy"], synthesis.PLANNER_NOTES)
        self.assertEqual(plan["segments"][0]["note_omissions"], [])
        self.assertEqual(self.calls[0][0].count("[1]"), 2)

    def test_book_restores_exact_note_plan_and_resumes_after_settings_change(self):
        app = self.upload()
        with patch.object(narrator.threading, "Thread"):
            app.create(self.book_request(app))
        book = app.book
        self.assertEqual(book["plan"]["policy"], synthesis.PLANNER_NOTES)
        self.assertEqual(len(book["plan"]["segments"][0]["note_omissions"]), 1)
        self.assertEqual(book["source"]["sections"], app.source["sections"])
        record, raw = read_project(self.config, book["project_id"])
        self.assertEqual(raw, self.raw)
        self.assertEqual(record["manifest_sha256"], book["source"]["manifest_sha256"])
        _, partial = narrator.render_preview(self.config, book["source"], book["review"], book["plan"],
                                             epub_raw=self.raw)
        self.assertEqual(partial["completed_segments"], 1)
        self.assertEqual(len(self.calls), 1)

        self.config.update(policy="mlx-b8d4-spoken-v1-r1", planner=synthesis.PLANNER_V2)
        reopened = narrator.NarratorWorkbench()
        restored = reopened.restore_project({"project_id": record["project_id"]})
        self.assertEqual(restored["source"]["manifest_sha256"], record["manifest_sha256"])
        self.assertEqual(restored["recovery"]["job_id"], partial["job_id"])
        with patch.object(narrator.threading, "Thread"):
            reopened.create(self.book_request(reopened))
        self.assertEqual(reopened.book["plan"], book["plan"])
        self.assertEqual(reopened.book["project_id"], book["project_id"])
        with patch.object(narrator, "assemble_audiobook", return_value=(None, {
                "book_id": "b" * 64, "title": "Fixture", "seconds": 1.0, "chapters": [], "m4b_bytes": 1})) as assemble:
            reopened.run_book()
        self.assertEqual(reopened.book["state"], "ready", reopened.book["error"])
        self.assertEqual(reopened.book["job_id"], partial["job_id"])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0][0].count("[1]"), 1)
        self.assertIn("The manuscript was copied in the monastery.", self.calls[1][0])
        assemble.assert_called_once()

    def test_changed_original_copy_refuses_dispatch_without_overwriting(self):
        app = self.upload()
        review, legacy = narrator.audiobook_plan(app.source, self.book_request(app))
        source, review, plan = narrator.workbench_selection(self.config, app.source, review, legacy,
                                                           self.raw, book=True)
        with self.assertRaisesRegex(synthesis.SynthesisError, "original verified EPUB"):
            narrator.render_preview(self.config, source, review, plan, epub_raw=b"changed")
        self.command.assert_not_called()
        narrator.render_preview(self.config, source, review, plan, epub_raw=self.raw)
        original = self.root / "inputs" / plan["plan_sha256"] / narrator_routes.ORIGINAL_EPUB
        original.write_bytes(b"changed")
        self.command.reset_mock()
        with self.assertRaisesRegex(synthesis.SynthesisError, "Existing preview input changed"):
            narrator.render_preview(self.config, source, review, plan, epub_raw=self.raw)
        self.assertEqual(original.read_bytes(), b"changed")
        self.command.assert_not_called()

    def test_existing_ordinary_project_restores_under_note_configuration(self):
        from transcriber.workbench.audiobook_projects import save_project
        app = self.upload()
        review, legacy = narrator.audiobook_plan(app.source, self.book_request(app))
        project = save_project(self.config, app.source, legacy, self.raw)
        source, _, selected = narrator.workbench_selection(self.config, app.source, review, legacy,
                                                          self.raw, book=True)
        self.assertEqual(selected, legacy)
        self.assertEqual(source, app.source)
        reopened = narrator.NarratorWorkbench()
        reopened.restore_project({"project_id": project["project_id"]})
        self.assertEqual(reopened.restored_plan_sha256, legacy["plan_sha256"])
        self.assertNotIn("note_references", reopened.source["extraction"])


if __name__ == "__main__":
    unittest.main()
