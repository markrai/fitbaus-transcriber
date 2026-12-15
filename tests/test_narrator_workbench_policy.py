from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from transcriber import gpu_worker, narrator_jobs, narrator_n5, narrator_policy
from transcriber.narrator_synthesis import JOB_SCHEMA, PLANNER_V2, canonical, seal
from transcriber.workbench import narrator, narrator_routes
from transcriber.workbench.narrator import NarratorWorkbench, audiobook_plan

from tests.test_narrator_audiobook import fixture, request


ROOT = Path(__file__).resolve().parents[1]
POLICY = "mlx-b8d4-pause-v1-r1"
WORKER = textwrap.dedent('''
    import json, os, sys
    from pathlib import Path
    sys.path.insert(0, sys.argv[4])
    from tests.test_narrator_n5 import FakeRenderer, FakeVerifier, fixture_context
    from transcriber import narrator_n5, narrator_policy
    from transcriber.narrator_qualification import canonical
    directory, max_new, fail = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
    with open(directory.parent.parent / "calls.txt", "a") as calls:
        calls.write("x")
    plan = json.loads((directory / "plan.json").read_text(encoding="utf-8"))
    renderer = FakeRenderer(lambda text, route: ("omit" if fail and fail in text else "pass", None))
    result = narrator_n5.run_policy_job(
        directory.parent.parent, plan, "c" * 64, "d" * 64, narrator_policy.registered(sys.argv[5]), renderer,
        FakeVerifier(renderer), max_new=max_new, context=fixture_context(), expected_job=os.environ.get("FITBAUS_NARRATOR_EXPECTED_JOB"),
        progress=narrator_n5.progress_printer(), stop=narrator_n5.stop_path())
    result["model_sha256"] = os.environ["FITBAUS_NARRATOR_PROGRESS_MODEL"]
    print(canonical(result).decode("ascii"))
''')


def legacy_job(root, plan):
    job = seal({"schema": JOB_SCHEMA, "plan_sha256": plan["plan_sha256"], "reference_profile_sha256": "c" * 64,
                "adapter_sha256": "d" * 64, "segment_count": plan["segment_count"], "research_only": True,
                "synthesis_qualified": False}, "job_id")
    directory = root / narrator_jobs.STORE / job["job_id"]
    directory.mkdir(parents=True)
    (directory / "job.json").write_bytes(canonical(job))
    return job


class PolicyRouteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.plan = audiobook_plan(fixture(), request(fixture(), [0, 1]))[1]
        self.config = {"backend": "mlx", "work_dir": str(self.root), "model_sha256": "e" * 64,
                       "python": "/venv/bin/python", "profile": "/p", "reference_audio": "/a",
                       "reference_text": "/t", "model": "/m", "policy": POLICY, "verifier_python": "/v/bin/python"}

    def test_settings_are_optional_complete_and_registered(self):
        narrator_routes.checked_policy_settings({"backend": "mlx"})
        narrator_routes.checked_policy_settings(self.config)
        narrator_routes.checked_policy_settings({**self.config, "planner": PLANNER_V2})
        for broken in ({"planner": PLANNER_V2}, {**self.config, "planner": "unknown"}, {"policy": POLICY}, {"policy": "mlx-b8d4-unknown-r9", "verifier_python": "/v"},
                       {"policy": POLICY, "verifier_python": "relative/python"}):
            with self.assertRaises(ValueError):
                narrator_routes.checked_policy_settings(broken)

    def test_production_default_and_legacy_jobs_keep_the_original_route(self):
        plain = {key: value for key, value in self.config.items() if key not in narrator_routes.POLICY_KEYS}
        self.assertIsNone(narrator_routes.policy_for(plain, self.plan))
        self.assertIsNone(narrator_routes.policy_for({**self.config, "backend": "cuda"}, self.plan))
        self.assertEqual(narrator_routes.policy_for(self.config, self.plan), POLICY)
        legacy_job(self.root, self.plan)
        self.assertIsNone(narrator_routes.policy_for(self.config, self.plan))

    def test_policy_jobs_continue_under_their_own_policy_and_need_the_verifier(self):
        policy = narrator_jobs.policy_job(self.plan, "c" * 64, "d" * 64,
                                          narrator_routes.narrator_policy.registered("mlx-q8-pause-v1-r1"))
        directory = self.root / narrator_jobs.STORE / policy["job_id"]
        directory.mkdir(parents=True)
        (directory / "job.json").write_bytes(canonical(policy))
        self.assertEqual(narrator_routes.policy_for(self.config, self.plan), "mlx-q8-pause-v1-r1")
        plain = {key: value for key, value in self.config.items() if key not in narrator_routes.POLICY_KEYS}
        with self.assertRaisesRegex(narrator_routes.RouteError, "Configure the local verifier"):
            narrator_routes.policy_for(plain, self.plan)

    def test_new_selection_uses_configured_planner_and_legacy_job_wins(self):
        source = fixture()
        review, legacy = audiobook_plan(source, request(source, [0, 1]))
        modern = audiobook_plan(source, request(source, [0, 1]), PLANNER_V2)[1]
        config = {**self.config, "planner": PLANNER_V2}
        self.assertEqual(narrator.workbench_plan(self.config, source, review, legacy, book=True), legacy)
        self.assertEqual(narrator.workbench_plan(config, source, review, legacy, book=True), modern)
        self.assertEqual(narrator.workbench_plan({"work_dir": str(self.root)}, source, review, legacy), legacy)
        legacy_job(self.root, legacy)
        self.assertEqual(narrator.workbench_plan(config, source, review, legacy, book=True), legacy)
        self.assertEqual(narrator.workbench_plan(config, source, review, legacy,
                                                restored=modern["plan_sha256"]), modern)

    def test_preview_start_selects_the_configured_planner(self):
        app = NarratorWorkbench()
        app.source = fixture()
        config = {**self.config, "planner": PLANNER_V2}
        with patch.object(narrator, "read_config", return_value=config), \
                patch.object(NarratorWorkbench, "require_clean_storage"), \
                patch.object(narrator.threading, "Thread") as worker:
            app.start({"manifest_sha256": app.source["manifest_sha256"], "section": 0,
                       "reviewed": True, "license": True})
        self.assertEqual(worker.call_args.kwargs["args"][3]["policy"], PLANNER_V2)

    def test_saved_planner_conflict_requires_explicit_restore(self):
        source = fixture()
        review, legacy = audiobook_plan(source, request(source, [0, 1]))
        modern = audiobook_plan(source, request(source, [0, 1]), PLANNER_V2)[1]
        legacy_job(self.root, legacy)
        job = narrator_jobs.policy_job(modern, "c" * 64, "d" * 64, narrator_policy.registered(POLICY))
        directory = self.root / narrator_jobs.STORE / job["job_id"]
        directory.mkdir()
        (directory / "job.json").write_bytes(canonical(job))
        with self.assertRaisesRegex(narrator.NarratorUIError, "Multiple saved planner versions"):
            narrator.workbench_plan(self.config, source, review, legacy, book=True)
        for plan in (legacy, modern):
            self.assertEqual(narrator.workbench_plan(self.config, source, review, legacy,
                                                    restored=plan["plan_sha256"], book=True), plan)
        with self.assertRaisesRegex(narrator_routes.RouteError, "verified macOS"):
            narrator_routes.policy_for({"backend": "cuda"}, modern)
        with self.assertRaisesRegex(narrator_routes.RouteError, "Configure the local verifier"):
            narrator_routes.policy_for({"backend": "mlx", "work_dir": str(self.root)}, modern)

    def test_saved_project_without_checkpoints_preserves_its_plan(self):
        from transcriber.workbench.audiobook_projects import save_project
        source = fixture()
        review, legacy = audiobook_plan(source, request(source, [0, 1]))
        modern = audiobook_plan(source, request(source, [0, 1]), PLANNER_V2)[1]
        project = save_project(self.config, source, modern, b"private source")
        self.assertEqual(narrator.workbench_plan(self.config, source, review, legacy, book=True), modern)
        app = NarratorWorkbench()
        with patch.object(narrator, "read_config", return_value=self.config), \
                patch.object(narrator, "prepare_epub", return_value=source), \
                patch.object(narrator, "epub_presentation", return_value=({}, None)), \
                patch.object(narrator, "list_books", return_value={"books": [], "truncated": False}), \
                patch.object(NarratorWorkbench, "require_clean_storage"), \
                patch.object(narrator.threading, "Thread"):
            app.restore_project({"project_id": project["project_id"]})
            app.create(request(source, [0, 1]))
            self.assertEqual(app.book["plan"], modern)
            self.assertEqual(app.book["project_id"], project["project_id"])

    def test_policy_command_uses_the_supervised_policy_worker(self):
        directory = self.root / "inputs" / ("b" * 64)
        args = narrator.command_for({**self.config, "narration_policy": POLICY, "expected_job_id": "f" * 64},
                                    directory, 8, True)
        self.assertEqual(args[args.index("-m") + 1:args.index("-m") + 3], ["transcriber.narrator_n5", "policy-run"])
        self.assertEqual(args[args.index("--policy") + 1], POLICY)
        self.assertEqual(args[args.index("--verifier-python") + 1], "/v/bin/python")
        self.assertIn("FITBAUS_NARRATOR_EXPECTED_JOB=" + "f" * 64, args)
        self.assertNotIn("transcriber.narrator_mlx", args)
        with patch.object(gpu_worker, "verify_worker"), patch.object(narrator_n5, "main", return_value=0) as run:
            self.assertEqual(gpu_worker.main(["narrator", "mlx-policy", "policy-run"]), 0)
            run.assert_called_once_with(["policy-run"])

    def test_eta_counts_only_flagged_passages_not_the_section_review(self):
        book = {"plan": {"segment_count": 10}, "completed": 4, "review": {"sections": [1], "reviewed": True},
                "state": "running", "active_seconds": 40, "synthesis_sample": {"segments": 4, "frames": 96000,
                                                                                "active_s": 40}}
        self.assertEqual(narrator.synthesis_metrics(book, 0)["eta_s"], 60)
        self.assertEqual(narrator.synthesis_metrics({**book, "flagged": {7}}, 0)["eta_s"], 50)

    def test_actionable_worker_failures(self):
        error = narrator.breeze_failure(b"Local verification unavailable; narration paused", 3)
        self.assertIn("verifier_python", str(error))
        self.assertEqual(error.status, 409)
        self.assertIn("original settings", str(narrator.breeze_failure(b"already has saved narration under x", 1)))

    @unittest.skipIf(os.name == "nt", "Native macOS paths are POSIX")
    def test_native_configuration_accepts_policy_keys(self):
        config_path = self.root / "narrator.json"
        base = {"backend": "mlx", "model_sha256": "a" * 64,
                **{key: str(self.root / key) for key in narrator.MLX_PATHS | {"work_dir"}}}
        for extra, ok in (({}, True), ({"policy": POLICY, "verifier_python": "/v/python"}, True),
                          ({"policy": POLICY, "verifier_python": "/v/python", "planner": PLANNER_V2}, True),
                          ({"planner": PLANNER_V2}, False),
                          ({"policy": POLICY}, False), ({"policy": "nope", "verifier_python": "/v/python"}, False)):
            config_path.write_text(json.dumps({**base, **extra}), encoding="utf-8")
            with patch.object(narrator.sys, "platform", "darwin"), \
                    patch.dict(os.environ, {"FITBAUS_NARRATOR_CONFIG": str(config_path)}):
                if ok:
                    self.assertEqual(narrator.read_config().get("policy"), extra.get("policy"))
                    self.assertEqual(narrator.read_config().get("planner"), extra.get("planner"))
                else:
                    with self.assertRaises(narrator.NarratorUIError):
                        narrator.read_config()


class PolicyBookTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.worker = self.root / "worker.py"
        self.worker.write_text(WORKER, encoding="utf-8")
        self.config = {"backend": "mlx", "work_dir": str(self.root), "model_sha256": "e" * 64,
                       "python": sys.executable, "profile": "/p", "reference_audio": "/a", "reference_text": "/t",
                       "model": "/m", "policy": POLICY, "verifier_python": "/v/bin/python"}

    @contextmanager
    def patched(self, fail):
        def command(config, directory, max_new=1, progress=False):
            self.assertEqual(config["narration_policy"], POLICY)
            return [sys.executable, str(self.worker), str(directory), str(max_new), fail, str(ROOT), POLICY]
        with patch("transcriber.workbench.narrator.read_config", return_value=dict(self.config)), \
                patch("transcriber.workbench.narrator.command_for", side_effect=command), \
                patch.dict(os.environ, {"FITBAUS_NARRATOR_PROGRESS_MODEL": "e" * 64}), \
                patch("transcriber.workbench.narrator.list_books", return_value={"truncated": False, "books": []}), \
                patch("transcriber.workbench.narrator.save_project", return_value={"project_id": "a" * 64}), \
                patch("transcriber.workbench.narrator.lifecycle.save_intent",
                      side_effect=lambda c, p, d, a, recovery: {"recovery_job": recovery}), \
                patch.object(NarratorWorkbench, "require_clean_storage"), \
                patch("transcriber.workbench.narrator.threading.Thread"), \
                patch("transcriber.workbench.narrator.assemble_audiobook",
                      return_value=(None, {"book_id": "b" * 64, "title": "Fixture", "seconds": 1.0,
                                           "chapters": [], "m4b_bytes": 1})) as assemble:
            yield assemble

    def book(self, fail=""):
        app = NarratorWorkbench()
        app.source = fixture()
        app.epub_raw = b"epub"
        with self.patched(fail) as assemble:
            app.create(request(app.source, [0, 1]))
            app.run_book()
        return app, assemble

    def calls(self):
        path = self.root / "calls.txt"
        return len(path.read_text()) if path.exists() else 0

    def test_verified_book_is_assembled_from_policy_checkpoints(self):
        app, assemble = self.book()
        self.assertEqual(app.book["state"], "ready", app.book["error"])
        self.assertEqual(app.book["completed"], app.book["plan"]["segment_count"])
        report = assemble.call_args.args[3]
        self.assertEqual(report["policy"], POLICY)
        status = app.book_status()
        self.assertEqual((status["policy"], status["needs_review_segments"]), (POLICY, 0))
        self.assertTrue(all(row["completed_segments"] == row["segment_count"] for row in status["sections"]))

    def test_sentence_aware_book_uses_the_worker_and_assembles(self):
        self.config["planner"] = PLANNER_V2
        app, assemble = self.book()
        self.assertEqual(app.book["state"], "ready", app.book["error"])
        self.assertEqual(app.book["plan"]["policy"], PLANNER_V2)
        self.assertEqual(app.book["completed"], app.book["plan"]["segment_count"])
        assemble.assert_called_once()

    def test_failed_passages_stop_for_review_and_are_not_assembled(self):
        app, assemble = self.book(fail="Second chapter")
        assemble.assert_not_called()
        self.assertEqual(app.book["state"], "needs_review", app.book["error"])
        status = app.book_status()
        self.assertGreater(status["needs_review_segments"], 0)
        passages = status["review"]
        self.assertTrue(all(p["section_index"] == 1 and "omission" in p["reasons"] for p in passages))
        self.assertEqual(status["sections"][0]["completed_segments"], status["sections"][0]["segment_count"])
        self.assertEqual(status["sections"][1]["completed_segments"], 0)
        self.assertEqual(app.status()["state"], "Audiobook needs passage review")
        before = self.calls()
        again, assemble = self.book(fail="Second chapter")
        self.assertEqual((again.book["state"], self.calls()), ("needs_review", before))
        assemble.assert_not_called()

    def test_resume_after_interruption_continues_the_same_policy_job(self):
        plan = audiobook_plan(fixture(), request(fixture(), [0, 1]))[1]
        inputs = self.root / "inputs" / plan["plan_sha256"]
        inputs.mkdir(parents=True)
        (inputs / "plan.json").write_bytes(canonical(plan))
        subprocess.run([sys.executable, str(self.worker), str(inputs), "1", "", str(ROOT), POLICY], check=True,
                       capture_output=True, env={**os.environ, "FITBAUS_NARRATOR_PROGRESS_MODEL": "e" * 64})
        saved = narrator.restored_progress(self.config, plan, fixture(), {})
        self.assertEqual((saved["route"], saved["accepted_segments"]), (POLICY, [0]))
        first = self.root / narrator_jobs.STORE / saved["job_id"] / "000000.wav"
        stamp = first.stat().st_mtime_ns
        app, assemble = self.book()
        self.assertEqual(app.book["state"], "ready", app.book["error"])
        self.assertEqual(app.book["job_id"], saved["job_id"])
        self.assertEqual(first.stat().st_mtime_ns, stamp)
        attempts = sorted(path.name for path in first.parent.glob("000000.l*.json"))
        self.assertTrue(attempts and all(name.endswith(".a00.json") for name in attempts), attempts)
        assemble.assert_called_once()


class PassageReviewTests(PolicyBookTests):
    def test_terminal_sentence_aware_review_reopens_without_verifier(self):
        self.config["planner"] = PLANNER_V2
        original, _ = self.book(fail="Second chapter")
        self.assertEqual(original.book["state"], "needs_review", original.book["error"])
        job_id = original.book["job_id"]
        directory = self.root / narrator_jobs.STORE / job_id
        before = {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}
        calls = self.calls()
        for key in ("planner", "policy", "verifier_python"):
            self.config.pop(key)
        reopened, assemble = self.book()
        self.assertEqual(reopened.book["state"], "needs_review", reopened.book["error"])
        self.assertEqual(reopened.book["job_id"], job_id)
        self.assertEqual(self.calls(), calls)
        assemble.assert_not_called()
        index = reopened.book_status()["review"][0]["index"]
        detail = reopened.review_detail(job_id, index)
        self.assertEqual(detail["state"], "needs_review")
        self.assertTrue(reopened.attempt_audio(job_id, index, 0, 0).startswith(b"RIFF"))
        with self.assertRaisesRegex(narrator.NarratorUIError, "Configure the original local verifier"):
            reopened.regenerate_passage({"job_id": job_id, "index": index})
        self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}, before)

    def test_historical_contract_review_preserves_identity_and_blocks_regeneration(self):
        from tests.test_narrator_contract import build, PACKAGE
        from tests.test_narrator_n5 import FakeRenderer, FakeVerifier, fixture_context
        from transcriber import narrator_contract
        plan = audiobook_plan(fixture(), request(fixture(), [0, 1]), PLANNER_V2)[1]
        contract = build(PACKAGE, schema=narrator_contract.SCHEMA_V1)
        identity = narrator_contract.identity(contract)
        renderer = FakeRenderer(lambda text, route: ("omit" if "Second chapter" in text else "pass", None))
        result = narrator_n5.run_policy_job(
            self.root, plan, "c" * 64, identity, narrator_policy.registered(POLICY),
            renderer, FakeVerifier(renderer), max_new=64,
            context=fixture_context(adapter=identity), contract=contract)
        job_id = result["job_id"]
        directory = self.root / narrator_jobs.STORE / job_id
        before = {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}
        app, assemble = self.book()
        self.assertEqual(app.book["state"], "needs_review", app.book["error"])
        self.assertEqual(app.book["job_id"], job_id)
        self.assertEqual(self.calls(), 0)
        assemble.assert_not_called()
        index = app.book_status()["review"][0]["index"]
        self.assertEqual(app.review_detail(job_id, index)["state"], "needs_review")
        with self.assertRaisesRegex(narrator.NarratorUIError, "older synthesis contract"):
            app.regenerate_passage({"job_id": job_id, "index": index})
        self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}, before)
        (directory / "contract.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(narrator_jobs.SynthesisError):
            narrator.restored_progress(self.config, plan, fixture(), {})
        with self.assertRaises(narrator.NarratorUIError):
            app.review_detail(job_id, index)

    def test_review_accept_regenerate_and_continue_to_a_complete_book(self):
        app, _ = self.book(fail="Second chapter")
        job_id = app.book["job_id"]
        flagged = [p["index"] for p in app.book_status()["review"]]
        self.assertGreaterEqual(len(flagged), 2)
        first, *rest = flagged
        detail = app.review_detail(job_id, first)
        self.assertEqual((detail["state"], detail["regeneration_rounds_left"]), ("needs_review", 3))
        attempts = detail["pieces"][0]["attempts"]
        self.assertEqual([a["precision"] for a in attempts], ["b8d4"] * 3 + ["q8"] * 3)
        self.assertTrue(all(a["outcome"] == "rejected" and "omission" in a["reasons"] for a in attempts))
        self.assertTrue(app.attempt_audio(job_id, first, 0, 5).startswith(b"RIFF"))
        choices = [len(piece["attempts"]) - 1 for piece in detail["pieces"]]
        for broken in ({"job_id": job_id, "index": first, "choices": choices, "note": " "},
                       {"job_id": job_id, "index": first, "choices": choices[:-1] + [99], "note": "ok"},
                       {"job_id": job_id, "index": first, "choices": choices + [0], "note": "ok"}):
            with self.assertRaises(narrator.NarratorUIError):
                app.accept_passage(broken)
        with self.assertRaises(narrator.NarratorUIError):
            app.continue_review()
        accepted = app.accept_passage({"job_id": job_id, "index": first, "choices": choices,
                                       "note": "Listened: the omission is a recognition error, audio is complete."})
        self.assertEqual(accepted["decision"], "human-accepted")
        marker = json.loads((self.root / narrator_jobs.STORE / job_id / f"{first:06d}.json").read_text())
        self.assertEqual((marker["decision"], marker["listening_qualified"]), ("human-accepted", False))
        self.assertTrue(marker["review"]["note"].startswith("Listened"))
        for index in rest:
            self.assertEqual(app.regenerate_passage({"job_id": job_id, "index": index})["regeneration_rounds_used"], 1)
        self.assertTrue((self.root / narrator_jobs.STORE / job_id / f"{rest[0]:06d}.review.r0.json").is_file())
        status = app.book_status()
        self.assertEqual((status["review"], status["regenerating"], status["reviewed"]), ([], rest, [first]))
        with self.patched("") as assemble:
            app.continue_review()
            app.run_book()
        self.assertEqual(app.book["state"], "ready", app.book["error"])
        assemble.assert_called_once()
        record = json.loads((self.root / narrator_jobs.STORE / job_id / f"{rest[0]:06d}.l0.p00.a06.json").read_text())
        self.assertEqual((record["seed"], record["precision"], record["outcome"]), (3007, "b8d4", "passed"))
        self.assertFalse((self.root / narrator_jobs.STORE / job_id / f"{rest[0]:06d}.l0.p00.a07.json").exists())

    def test_review_is_unavailable_while_running_or_for_other_jobs(self):
        app, _ = self.book(fail="Second chapter")
        index = app.book_status()["review"][0]["index"]
        with self.assertRaises(narrator.NarratorUIError):
            app.review_detail("f" * 64, index)
        app.running = True
        with self.assertRaises(narrator.NarratorUIError):
            app.review_detail(app.book["job_id"], index)


class RegenerationRoundTests(unittest.TestCase):
    def test_rounds_extend_the_bound_with_unique_seeds(self):
        policy = narrator_policy.registered(POLICY)
        base = [narrator_policy.route(policy, "prose", a)["seed"] for a in range(6)]
        self.assertEqual(base, [7, 1007, 2007, 7, 1007, 2007])
        self.assertIsNone(narrator_policy.route(policy, "prose", 6))
        second = [narrator_policy.route(policy, "prose", a, 1) for a in range(6, 12)]
        self.assertEqual([r["seed"] for r in second], [3007, 4007, 5007, 3007, 4007, 5007])
        self.assertEqual([r["precision"]["name"] for r in second], ["b8d4"] * 3 + ["q8"] * 3)
        self.assertIsNone(narrator_policy.route(policy, "prose", 12, 1))
        self.assertEqual(narrator_policy.route(policy, "structured", 3, 1)["seed"], 3007)
        with self.assertRaises(narrator_jobs.SynthesisError):
            narrator_policy.route(policy, "prose", 0, narrator_policy.MAX_REGENERATION_ROUNDS + 1)


if __name__ == "__main__":
    unittest.main()
