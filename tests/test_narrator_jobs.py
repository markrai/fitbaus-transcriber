import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
import wave

from transcriber import narrator_jobs as jobs
from transcriber import narrator_policy as policies
from transcriber.narrator_reference import reference_profile
from transcriber.narrator_synthesis import (
    JOB_SCHEMA, SynthesisError, canonical, checkpoint, run_research_job, seal, sha,
)
from transcriber.workbench import audiobook_cleanup, audiobook_lifecycle
from transcriber.workbench.narrator import audiobook_plan, restored_progress, verified_audio
from tests.test_narrator_workbench import fixture


PINNED = {
    "mlx-b8d4-pause-v1-r1": "74e2228a471433be9241ef66b89298b4363e6168149fbeeccd86e3ef34a24867",
    "mlx-q8-pause-v1-r1": "eb3a86cf9bc4f05a22417ef37363892d3df8747b68e57a18a0526c48810d2a50",
    "mlx-bf16-pause-v1-r1": "84f611419b0002a1eb2486c72dc0e188ba23e6db07c16571a46ef08014b24b1e",
    "mlx-b8d4-pause-v1-r2": "c9c78285637ce78693f1716bba526f231e5582fac0bebf4df76e48a53ad69633",
    "mlx-b8d4-pause-v1-r3": "1a80c7b8e5cd66ea7571915ed12407fbfcf01d21fc9f43ea221850152c9144ec",
    "mlx-b8d4-pause-v1-r4": "acaa97717f871a14ce1811cbd836747fa8b762a334ee420a336145835a7d02e4",
    "mlx-b8d4-spoken-v1-r1": "5091e520362e72fcda3f29a1a4cc07934bebc17c1b9ce1c743a89894eb4faf25",
    "mlx-b8d4-spoken-notes-v1-r1": "806c31e1b1c254472e6f07383b0a805d5b96a96eccc0c27dae02a3e20fb220da",
    "mlx-b8d4-spoken-v2-r1": "98084f310f05f3c98249a57d5e76deec9826153018e5f076cba2694d043c9c06",
    "mlx-b8d4-spoken-notes-v2-r1": "fa5e94f218a0354072e82f4df3f511b0e59aa5dba71297dd8b216904fca06c3e",
    "mlx-b8d4-spoken-v1-r2": "aec6612a7df8ec4a3849c6b1e6f988033ad7c3a9ce5fb7000bcc0029dea67119",
    "mlx-b8d4-spoken-notes-v1-r2": "223e83f9d4197e3aa2e1cf548add6439ba015e4122195a17d2a1bd2d5df67e2b",
    "mlx-b8d4-spoken-v2-r2": "e828d52bc0c94e134379ba3972e53fb1258c7edb9457615b70d98f1235f09120",
    "mlx-b8d4-spoken-notes-v2-r2": "2e77c07d197b350e77dc3a723cc0a3c0fcf18ccab482ec96966ca96919b9e571",
    "mlx-bf16-spoken-v3-r1": "bbfa5a2f87cffa62613eb22bb6c700ff9b3ce78bfafdc97b8d104d8ee9457e0c",
    "mlx-bf16-spoken-notes-v3-r1": "96b45cb9ad7da6714bbd005a1ebdb955f2ce20d1bbd49fd1d688fc4f6134361a",
    "mlx-bf16-spoken-v4-r1": "b5d9d2e1effe1cf5c4bc99eeee4c19f5027f27af1b6652794735d4d5ee3aa4d1",
    "mlx-bf16-spoken-notes-v4-r1": "dde70a3ae6d3ec7d1130042ea26831ca6b2cd7c4529cb70b2bc9270c0d9e7bd4",
}
EVERYTHING = {key: set(names) for key, names in policies.COMPONENTS.items()}


def wav(frames=48, sample=b"\x01\x00"):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(24000)
        audio.writeframes(sample * frames)
    return stream.getvalue()


def plan_for(sections=(0,)):
    source = fixture()
    review, plan = audiobook_plan(source, {"manifest_sha256": source["manifest_sha256"],
                                          "sections": list(sections), "reviewed": True, "license": True})
    return source, review, plan


def layout(segment, pieces=1, level=0):
    text = segment["text"]
    cuts = [round(len(text) * i / pieces) for i in range(pieces + 1)]
    return {"level": level, "pieces": [{"start": cuts[i], "end": cuts[i + 1], "content_class": "prose",
                                        "spoken_sha256": sha(text[cuts[i]:cuts[i + 1]].encode("utf-8"))}
                                       for i in range(pieces)]}


def verdict(passed):
    return {"passed": passed, "reasons": [] if passed else ["deletion-run"]}


class PolicyIdentityTests(unittest.TestCase):
    def test_registry_identities_are_pinned(self):
        self.assertEqual({key: policies.policy_identity(policies.registered(key)) for key in policies.REGISTRY},
                         PINNED)

    def test_every_bound_input_changes_identity_or_is_rejected(self):
        base = policies.registered("mlx-b8d4-pause-v1-r1")
        identity = policies.policy_identity(base)
        mutations = {
            "revision": lambda p: p.update(revision=2),
            "precision": lambda p: p.update(precision=policies.precision("q8")),
            "presentation": lambda p: p["presentation"].update(name="raw"),
            "generation cap": lambda p: p["segmentation"].update(max_audio_s=45),
            "entry group": lambda p: p["segmentation"].update(structured_group=2),
            "prose temperature": lambda p: p["generation"]["prose"].update(temperature=0.8),
            "structured temperature": lambda p: p["generation"]["structured"].update(temperature=0.9),
            "seed": lambda p: p["seeds"].update(base=8),
            "retry bound": lambda p: p["seeds"].update(max_attempts=2),
            "decode": lambda p: p["decode"].update(chunk_frames=200),
            "cache limit": lambda p: p["runtime"].update(mlx_cache_limit_bytes=2 << 30),
            "verifier model": lambda p: p["verification"].update(model="mlx-community/whisper-small"),
            "repetition run": lambda p: p["verification"].update(max_run_words=4),
            "duration guard": lambda p: p["verification"].update(max_duration_ratio=3.0),
            "fallback": lambda p: p.update(fallback={"name": "review-only-v1"}),
            "fallback classes": lambda p: p["fallback"].update(classes=["prose", "structured"]),
        }
        seen = {identity}
        for label, mutate in mutations.items():
            with self.subTest(label):
                changed = copy.deepcopy(base)
                mutate(changed)
                try:
                    value = policies.policy_identity(changed)
                except SynthesisError:
                    continue
                self.assertNotIn(value, seen)
                seen.add(value)

    def test_unqualified_or_malformed_policies_are_rejected(self):
        base = policies.registered("mlx-b8d4-pause-v1-r1")
        for label, mutate in {
            "compile": lambda p: p["runtime"].update(compile=True),
            "voice": lambda p: p["voice"].update(reference="other"),
            "unknown decode": lambda p: p["decode"].update(name="streaming-v9"),
            "extra field": lambda p: p.update(extra=True),
            "fallback same precision": lambda p: p["fallback"].update(precision=policies.precision("b8d4")),
            "unbounded attempts": lambda p: p["seeds"].update(max_attempts=9),
            "word-for-word prose": lambda p: p["verification"].update(prose="strict"),
            "nonfinite": lambda p: p["generation"]["prose"].update(temperature=float("nan")),
            "custom quantization": lambda p: p["precision"].update(group_size=32),
        }.items():
            with self.subTest(label):
                changed = copy.deepcopy(base)
                mutate(changed)
                with self.assertRaises(SynthesisError):
                    policies.policy_identity(changed)

    def test_components_must_be_implemented_before_use(self):
        policy = policies.registered("mlx-b8d4-pause-v1-r1")
        with self.assertRaisesRegex(SynthesisError, "decode:bounded-chunked-v1"):
            policies.require_runnable(policy, {})
        self.assertIs(policies.require_runnable(policy, EVERYTHING), policy)
        with self.assertRaises(SynthesisError):
            policies.registered("mlx-b8d4-pause-v1-r9")

    def test_deterministic_seeds_and_bounded_routes(self):
        policy = policies.registered("mlx-b8d4-pause-v1-r1")
        prose = [policies.route(policy, "prose", n) for n in range(7)]
        self.assertEqual([r["seed"] for r in prose[:6]], [7, 1007, 2007, 7, 1007, 2007])
        self.assertEqual([r["precision"]["name"] for r in prose[:6]], ["b8d4"] * 3 + ["q8"] * 3)
        self.assertEqual([r["route"] for r in prose[:6]], ["primary"] * 3 + ["fallback"] * 3)
        self.assertIsNone(prose[6])
        structured = [policies.route(policy, "structured", n) for n in range(4)]
        self.assertEqual([r["generation"]["temperature"] for r in structured[:3]], [0.6] * 3)
        self.assertIsNone(structured[3])
        q8 = policies.registered("mlx-q8-pause-v1-r1")
        self.assertIsNone(policies.route(q8, "prose", 3))


class VersionedJobTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source, self.review, self.plan = plan_for()
        self.policy = policies.registered("mlx-b8d4-pause-v1-r1")

    def open(self, **kwargs):
        options = {"reference_profile_sha256": "c" * 64, "adapter_id": "d" * 64, "policy": self.policy}
        options.update(kwargs)
        return jobs.open_policy_job(self.root, self.plan, **options)

    def attempt(self, directory, job, segment, pieces, piece, number, passed, frames=48):
        raw = wav(frames + number, bytes([number + 1, 0]))
        route = policies.route(self.policy, "prose", number)
        record = jobs.attempt_record(job, segment, pieces, piece, route, raw,
                                     {"tokens": 10, "render_s": 1.0}, verdict(passed))
        return jobs.write_attempt(directory, record, raw), raw

    def test_identity_binds_plan_reference_adapter_and_policy(self):
        base = jobs.policy_job(self.plan, "c" * 64, "d" * 64, self.policy)
        _, _, other_plan = plan_for((0, 1))
        variants = [jobs.policy_job(other_plan, "c" * 64, "d" * 64, self.policy),
                    jobs.policy_job(self.plan, "e" * 64, "d" * 64, self.policy),
                    jobs.policy_job(self.plan, "c" * 64, "e" * 64, self.policy),
                    jobs.policy_job(self.plan, "c" * 64, "d" * 64, policies.registered("mlx-q8-pause-v1-r1"))]
        ids = {base["job_id"], *(row["job_id"] for row in variants)}
        self.assertEqual(len(ids), 5)
        legacy = seal({"schema": JOB_SCHEMA, **{k: base[k] for k in ("plan_sha256", "reference_profile_sha256",
                                                                     "adapter_sha256", "segment_count",
                                                                     "research_only", "synthesis_qualified")}},
                      "job_id")
        self.assertNotEqual(legacy["job_id"], base["job_id"])
        self.assertEqual(jobs.job_route(legacy), policies.LEGACY_ROUTE)
        self.assertEqual(jobs.job_route(base), "mlx-b8d4-pause-v1-r1")

    def test_reopen_same_identity_and_refuse_changes(self):
        with self.open() as (directory, job):
            pass
        with self.open() as (again, same):
            self.assertEqual((again, same), (directory, job))
        with self.assertRaisesRegex(SynthesisError, "resume refused"):
            with self.open(expected_job="f" * 64):
                pass
        with self.assertRaisesRegex(SynthesisError, "already has saved narration under mlx-b8d4"):
            with self.open(policy=policies.registered("mlx-q8-pause-v1-r1")):
                pass
        with self.assertRaisesRegex(SynthesisError, "already has saved narration"):
            with self.open(adapter_id="e" * 64):
                pass
        saved = json.loads((directory / "policy.json").read_text())
        saved["generation"]["prose"]["temperature"] = 0.8
        (directory / "policy.json").write_bytes(canonical(saved))
        with self.assertRaisesRegex(SynthesisError, "policy changed"):
            with self.open():
                pass

    def test_legacy_job_for_plan_blocks_a_new_policy_job(self):
        legacy = seal({"schema": JOB_SCHEMA, "plan_sha256": self.plan["plan_sha256"],
                       "reference_profile_sha256": "c" * 64, "adapter_sha256": "b" * 64,
                       "segment_count": self.plan["segment_count"], "research_only": True,
                       "synthesis_qualified": False}, "job_id")
        directory = self.root / "narrator-research" / legacy["job_id"]
        directory.mkdir(parents=True)
        (directory / "job.json").write_bytes(canonical(legacy))
        with self.assertRaisesRegex(SynthesisError, "legacy-bf16-v1"):
            with self.open():
                pass
        self.assertEqual(sorted(p.name for p in directory.iterdir()), ["job.json"])

    def test_transactional_attempts_commit_and_restart(self):
        segment = self.plan["segments"][0]
        pieces = layout(segment, 2)
        with self.open() as (directory, job):
            first, _ = self.attempt(directory, job, segment, pieces, 0, 0, True)
            rejected, _ = self.attempt(directory, job, segment, pieces, 1, 0, False)
            stray = directory / "000000.l0.p01.a01.wav"
            stray.write_bytes(wav(5))
            state = jobs.job_state(directory, job, self.plan)
            self.assertEqual((state["accepted"], state["needs_review"]), ([], []))
            rows = jobs.piece_attempts(directory, job, segment, pieces, 1, 3)
            self.assertEqual([r["outcome"] for r, _ in rows], ["rejected"])
            second, _ = self.attempt(directory, job, segment, pieces, 1, 1, True)
            records = [jobs.piece_attempts(directory, job, segment, pieces, p, 3)[-1] for p in (0, 1)]
            with self.assertRaisesRegex(SynthesisError, "Only verified"):
                jobs.commit_segment(directory, job, segment, pieces,
                                    [records[0], (rejected, wav(48, b"\x01\x00"))])
            marker = jobs.commit_segment(directory, job, segment, pieces, records)
            self.assertEqual([p["attempt"] for p in marker["pieces"]], [0, 1])
            self.assertEqual(marker["pieces"][1]["seed"], 1007)
            with self.assertRaisesRegex(SynthesisError, "already committed"):
                jobs.commit_segment(directory, job, segment, pieces, records)
        with self.open() as (directory, job):
            state = jobs.job_state(directory, job, self.plan)
            self.assertEqual(state["accepted"], [0])
            raw, saved = jobs.verified_segment(directory, job, segment)
            self.assertEqual(saved, marker)
            self.assertEqual(raw, jobs.join_wavs([records[0][1], records[1][1]])[0])
            self.assertEqual(verified_audio(self.root, self.plan, {"job_id": job["job_id"], "adapter_sha256": "d" * 64,
                                                                   "completed_segments": 1}, 0), raw)
            record_path = directory / "000000.l0.p01.a00.json"
            changed = json.loads(record_path.read_text())
            changed["verification"]["passed"] = True
            record_path.write_bytes(canonical(changed))
            with self.assertRaises(SynthesisError):
                jobs.job_state(directory, job, self.plan)

    def test_interrupted_commit_is_recommitted_identically(self):
        segment = self.plan["segments"][0]
        pieces = layout(segment)
        with self.open() as (directory, job):
            unsaved = wav(7)
            ghost = jobs.attempt_record(job, segment, pieces, 0, policies.route(self.policy, "prose", 0), unsaved,
                                        {}, verdict(True))
            with self.assertRaisesRegex(SynthesisError, "persisted"):
                jobs.commit_segment(directory, job, segment, pieces, [(ghost, unsaved)])
            record, raw = self.attempt(directory, job, segment, pieces, 0, 0, True)
            (directory / "000000.wav").write_bytes(wav(3))
            self.assertEqual(jobs.job_state(directory, job, self.plan)["pending"][0], 0)
            records = jobs.piece_attempts(directory, job, segment, pieces, 0, 3)
            jobs.commit_segment(directory, job, segment, pieces, records)
            self.assertEqual(jobs.verified_segment(directory, job, segment)[0], raw)

    def test_relayout_keeps_earlier_attempts_as_evidence(self):
        segment = self.plan["segments"][0]
        whole, halves = layout(segment, 1, 0), layout(segment, 2, 1)
        with self.open() as (directory, job):
            over, _ = self.attempt(directory, job, segment, whole, 0, 0, False)
            records = [self.attempt(directory, job, segment, halves, p, 0, True) for p in (0, 1)]
            self.assertTrue((directory / "000000.l0.p00.a00.json").is_file())
            self.assertTrue((directory / "000000.l1.p01.a00.json").is_file())
            marker = jobs.commit_segment(directory, job, segment, halves, records)
            self.assertEqual(marker["layout"]["level"], 1)
            self.assertEqual(jobs.piece_attempts(directory, job, segment, whole, 0, 3)[0][0], over)
            self.assertEqual(jobs.job_state(directory, job, self.plan)["accepted"], [0])
        with self.assertRaises(SynthesisError):
            jobs.checked_layout(segment, {"level": 10, "pieces": whole["pieces"]})

    def test_fail_closed_review_and_explicit_human_acceptance(self):
        segment = self.plan["segments"][0]
        pieces = layout(segment)
        with self.open() as (directory, job):
            attempts = [self.attempt(directory, job, segment, pieces, 0, n, False)[0] for n in range(3)]
            jobs.mark_review(directory, job, segment, pieces, attempts, ["deletion-run"])
            jobs.mark_review(directory, job, segment, pieces, attempts, ["deletion-run"])
            state = jobs.job_state(directory, job, self.plan)
            self.assertEqual((state["accepted"], state["needs_review"]), ([], [0]))
            self.assertFalse(state["complete"])
            chosen = jobs.piece_attempts(directory, job, segment, pieces, 0, 3)[2]
            with self.assertRaises(SynthesisError):
                jobs.commit_segment(directory, job, segment, pieces, [chosen], decision="human-accepted")
            marker = jobs.commit_segment(directory, job, segment, pieces, [chosen], decision="human-accepted",
                                         review={"note": "Listened; wording is complete."})
            self.assertEqual(marker["decision"], "human-accepted")
            self.assertEqual(jobs.job_state(directory, job, self.plan)["accepted"], [0])

    def test_incompatible_checkpoint_formats_are_never_mixed(self):
        segment = self.plan["segments"][0]
        with self.open() as (directory, job):
            raw = wav()
            (directory / "000000.wav").write_bytes(raw)
            (directory / "000000.json").write_bytes(canonical(checkpoint(job["job_id"], segment, raw)))
            with self.assertRaisesRegex(SynthesisError, "does not match this versioned job"):
                jobs.job_state(directory, job, self.plan)


class LegacyCompatibilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source, self.review, self.plan = plan_for()
        self.reference, self.text, self.profile = (self.root / n for n in ("b1.wav", "b1.txt", "profile.json"))
        self.reference.write_bytes(wav(24000))
        self.text.write_text("Reference text.", encoding="utf-8")
        self.profile.write_bytes(canonical(reference_profile(self.reference, self.text)))
        self.calls = []

    def run_legacy(self, **kwargs):
        def render(text, index):
            self.calls.append(index)
            return wav(100 + index)
        return run_research_job(self.root, self.source, self.review, self.plan, profile_path=self.profile,
                                audio_path=self.reference, text_path=self.text, adapter_id="a" * 64,
                                render=render, **kwargs)

    def snapshot(self, directory):
        return {p.name: p.read_bytes() for p in sorted(directory.iterdir())}

    def test_legacy_jobs_load_resume_and_inventory_unchanged(self):
        first = self.run_legacy(max_new=1)
        directory = self.root / "narrator-research" / first["job_id"]
        before = self.snapshot(directory)
        job = jobs.sealed_job(json.loads((directory / "job.json").read_text()), first["job_id"])
        self.assertEqual(job["schema"], JOB_SCHEMA)
        self.assertEqual(jobs.job_route(job), policies.LEGACY_ROUTE)
        state = jobs.job_state(directory, job, self.plan)
        self.assertEqual((state["accepted"], state["needs_review"]), ([0], []))
        self.assertEqual(jobs.verified_segment(directory, job, self.plan["segments"][0])[0], before["000000.wav"])
        self.assertEqual(audiobook_cleanup.sealed_job(directory), job)
        projects = [{"plan_sha256": self.plan["plan_sha256"], "segment_count": self.plan["segment_count"]}]
        self.assertEqual(audiobook_lifecycle.checkpoint_inventory({"work_dir": str(self.root)}, projects),
                         {self.plan["plan_sha256"]: [1]})
        progress = restored_progress({"work_dir": str(self.root)}, self.plan, self.source, {})
        self.assertEqual((progress["route"], progress["completed_segments"]), (policies.LEGACY_ROUTE, 1))
        self.assertEqual(self.snapshot(directory), before)
        self.calls.clear()
        final = self.run_legacy()
        self.assertEqual(final["job_id"], first["job_id"])
        self.assertEqual(self.calls, list(range(1, self.plan["segment_count"])))
        after = self.snapshot(directory)
        self.assertEqual({k: v for k, v in after.items() if k in before}, before)

    def test_versioned_files_in_a_legacy_job_are_refused(self):
        first = self.run_legacy(max_new=1)
        directory = self.root / "narrator-research" / first["job_id"]
        job = jobs.sealed_job(json.loads((directory / "job.json").read_text()))
        (directory / "000001.l0.p00.a00.wav").write_bytes(wav())
        with self.assertRaisesRegex(SynthesisError, "Legacy narration job contains versioned"):
            jobs.job_state(directory, job, self.plan)


class WorkbenchVersionedJobTests(unittest.TestCase):
    def test_collection_progress_and_cleanup_accept_versioned_jobs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, plan = plan_for()
            self.assertGreaterEqual(plan["segment_count"], 3)
            policy = policies.registered("mlx-b8d4-pause-v1-r1")
            with jobs.open_policy_job(root, plan, "c" * 64, "d" * 64, policy) as (directory, job):
                for index in (0, 2):
                    segment = plan["segments"][index]
                    pieces = layout(segment)
                    raw = wav(30 + index)
                    record = jobs.attempt_record(job, segment, pieces, 0, policies.route(policy, "prose", 0), raw,
                                                 {}, verdict(True))
                    jobs.write_attempt(directory, record, raw)
                    jobs.commit_segment(directory, job, segment, pieces, [(record, raw)])
                segment = plan["segments"][1]
                pieces = layout(segment)
                raw = wav(40)
                record = jobs.attempt_record(job, segment, pieces, 0, policies.route(policy, "prose", 0), raw,
                                             {}, verdict(False))
                jobs.write_attempt(directory, record, raw)
                jobs.mark_review(directory, job, segment, pieces, [record], ["deletion-run"])
            config = {"work_dir": str(root)}
            progress = restored_progress(config, plan, source, {})
            self.assertEqual(progress["route"], "mlx-b8d4-pause-v1-r1")
            self.assertEqual(progress["completed_segments"], 2)
            self.assertEqual(progress["needs_review_segments"], [1])
            projects = [{"plan_sha256": plan["plan_sha256"], "segment_count": plan["segment_count"]}]
            self.assertEqual(audiobook_lifecycle.checkpoint_inventory(config, projects), {plan["plan_sha256"]: [2]})
            self.assertEqual(audiobook_cleanup.sealed_job(directory)["job_id"], job["job_id"])


if __name__ == "__main__":
    unittest.main()
