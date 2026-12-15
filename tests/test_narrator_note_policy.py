import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest

from tests.test_narrator_source import epub
from tests.test_narrator_n5 import FakeRenderer, FakeVerifier, fixture_context
from transcriber import narrator_jobs as jobs, narrator_n5, narrator_policy as policies
from transcriber import narrator_presentation as presentation
from transcriber import narrator_synthesis as synthesis
from transcriber.narrator_source import prepare_epub
from transcriber.workbench import narrator_routes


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

    def test_workbench_does_not_offer_an_unintegrated_note_route(self):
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


if __name__ == "__main__":
    unittest.main()
