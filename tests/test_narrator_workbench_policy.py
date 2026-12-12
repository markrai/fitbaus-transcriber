import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from transcriber import gpu_worker, narrator_jobs, narrator_n5
from transcriber.narrator_synthesis import JOB_SCHEMA, canonical, seal
from transcriber.workbench import narrator, narrator_routes
from transcriber.workbench.narrator import NarratorWorkbench, audiobook_plan

from tests.test_narrator_audiobook import fixture, request


ROOT = Path(__file__).resolve().parents[1]
POLICY = "mlx-b8d4-pause-v1-r1"
WORKER = textwrap.dedent('''
    import json, os, sys
    from pathlib import Path
    sys.path.insert(0, sys.argv[4])
    from tests.test_narrator_n5 import FakeRenderer, FakeVerifier
    from transcriber import narrator_n5, narrator_policy
    from transcriber.narrator_qualification import canonical
    directory, max_new, fail = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
    with open(directory.parent.parent / "calls.txt", "a") as calls:
        calls.write("x")
    plan = json.loads((directory / "plan.json").read_text(encoding="utf-8"))
    renderer = FakeRenderer(lambda text, route: ("omit" if fail and fail in text else "pass", None))
    result = narrator_n5.run_policy_job(
        directory.parent.parent, plan, "c" * 64, "d" * 64, narrator_policy.registered(sys.argv[5]), renderer,
        FakeVerifier(renderer), max_new=max_new, expected_job=os.environ.get("FITBAUS_NARRATOR_EXPECTED_JOB"),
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
        for broken in ({"policy": POLICY}, {"policy": "mlx-b8d4-unknown-r9", "verifier_python": "/v"},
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
                          ({"policy": POLICY}, False), ({"policy": "nope", "verifier_python": "/v/python"}, False)):
            config_path.write_text(json.dumps({**base, **extra}), encoding="utf-8")
            with patch.object(narrator.sys, "platform", "darwin"), \
                    patch.dict(os.environ, {"FITBAUS_NARRATOR_CONFIG": str(config_path)}):
                if ok:
                    self.assertEqual(narrator.read_config().get("policy"), extra.get("policy"))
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

    def book(self, fail=""):
        app = NarratorWorkbench()
        app.source = fixture()
        app.epub_raw = b"epub"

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


if __name__ == "__main__":
    unittest.main()
