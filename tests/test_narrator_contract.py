import json
from pathlib import Path
import shutil
import tempfile
import unittest

from tests.test_narrator_n5 import FakeRenderer, FakeVerifier, book, fixture_context
from transcriber import narrator_contract as contracts
from transcriber import narrator_jobs as jobs
from transcriber import narrator_n5, narrator_policy as policies
from transcriber.narrator_synthesis import SynthesisError


PACKAGE = Path(contracts.__file__).resolve().parent
VERIFIER = {"protocol": "fitbaus.narrator-verifier/v1", "engine": "mlx-whisper", "model": "turbo",
            "model_sha256": "a" * 64, "python": "3.12.10", "packages": {"mlx-whisper": "0.4.2"},
            "decode": "16 kHz", "options": {"language": "en"}}
PACKAGES = {"mlx": "0.32.5", "mlx-audio": "0.6.10"}
RUNTIME = {"python": "3.12", "system": "Darwin", "release_major": "27", "machine": "arm64"}


def build(directory, model="b" * 64, verifier=VERIFIER, packages=PACKAGES, runtime=RUNTIME, schema=contracts.SCHEMA):
    return contracts.contract(model, verifier, source_dir=directory, packages=packages, runtime=runtime, schema=schema)


class ContractSourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name) / "transcriber"
        (self.dir / "workbench" / "web").mkdir(parents=True)
        for path in [*PACKAGE.glob("*.py"), PACKAGE / "workbench" / "narrator.py",
                     PACKAGE / "workbench" / "web" / "narrator.js"]:
            shutil.copyfile(path, self.dir / path.relative_to(PACKAGE))
        self.base = build(self.dir)

    def edit(self, name, old, new):
        path = self.dir / name
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count(old), 1, (name, old))
        path.write_text(text.replace(old, new), encoding="utf-8")

    def append(self, name, text):
        with (self.dir / name).open("a", encoding="utf-8") as stream:
            stream.write(text)

    def test_contract_is_deterministic_and_matches_the_installed_sources(self):
        self.assertEqual(contracts.identity(self.base), contracts.identity(build(PACKAGE)))
        self.assertEqual(contracts.identity(self.base), contracts.identity(build(self.dir)))

    def test_cosmetic_edits_to_bound_code_keep_the_contract(self):
        self.append("narrator_mlx.py", "\n# trailing comment\n")
        self.edit("narrator_presentation.py", "def present(span_text, presentation=PRESENTATION, *, note_omissions=None, section_start=False):",
                  "def present(span_text, presentation=PRESENTATION, *, note_omissions=None, section_start=False):  # wording")
        self.edit("narrator_policy.py", "def route(policy, content_class, attempt, rounds=0):",
                  'def route(policy, content_class, attempt, rounds=0):\n    """Attempt routing."""')
        path = self.dir / "narrator_segmentation.py"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        self.assertEqual(contracts.changes(self.base, build(self.dir)), [])

    def test_application_only_changes_keep_the_contract(self):
        self.append("workbench/narrator.py", "\n\ndef unrelated_workbench_feature():\n    return 1\n")
        self.append("workbench/web/narrator.js", "\n// unrelated user-interface change\n")
        self.append("narrator_review.py", "\n\nREVIEW_PAGE_SIZE = 20\n")
        self.append("narrator_jobs.py", "\n\ndef listing_helper():\n    return []\n")
        self.append("narrator_provenance.py", "\n# provenance wording\n")
        self.edit("narrator_n5.py", 'print("FITBAUS_NARRATOR_PROGRESS "', 'print("FITBAUS_NARRATOR_PROGRESS "  ')
        self.edit("narrator_policy.py", '"Unknown narrator policy: "', '"Unknown narration policy: "')
        self.edit("narrator_mlx_runtime.py", "def swap_counters():", "def swap_counters():  # sampled per render")
        self.edit("narrator_mlx_runtime.py", "def adapter_identity(", "def adapter_identity(  # legacy v2 jobs\n        ")
        self.edit("narrator_verifier.py", "HELLO_TIMEOUT_S = 180", "HELLO_TIMEOUT_S = 240")
        self.assertEqual(contracts.changes(self.base, build(self.dir)), [])
        self.assertEqual(contracts.consequence([]), "continue")

    def assertNewJob(self, current):
        parts = contracts.changes(self.base, current)
        self.assertTrue(parts)
        self.assertEqual(contracts.consequence(parts), "new-job", parts)

    def test_meaningful_synthesis_changes_require_a_new_job(self):
        edits = [
            ("narrator_mlx.py", None, None),
            ("narrator_mlx_runtime.py", "mx.clear_cache()\n        return raw, render", "return raw, render"),
            ("narrator_mlx_runtime.py", 'QUALIFIED_CHUNKED_DECODE = "5b', 'QUALIFIED_CHUNKED_DECODE = "6b'),
            ("narrator_policy.py", "seed = (seeds[\"base\"] + (position % bound", "seed = (seeds[\"base\"] + 1 + (position % bound"),
            ("narrator_presentation.py", 'replacement = " " if before', 'replacement = "  " if before'),
            ("narrator_segmentation.py", "writer.setframerate(24000)", "writer.setframerate(22050)"),
            ("narrator_n5.py", "self.retries += route[\"attempt\"] > 0", "self.retries += route[\"attempt\"] > 1"),
            ("narrator_planner.py", "ff n nn sec art ps mt ft dept est", "ff n nn sec art ps mt ft dept est fwd"),
        ]
        for name, old, new in edits:
            with self.subTest(name=name, old=old):
                original = (self.dir / name).read_text(encoding="utf-8")
                if name == "narrator_mlx.py":
                    self.append(name, "\n\ndef added_behaviour():\n    return 1\n")
                else:
                    self.edit(name, old, new)
                self.assertNewJob(build(self.dir))
                (self.dir / name).write_text(original, encoding="utf-8")
        self.assertNewJob(build(self.dir, model="c" * 64))
        self.assertNewJob(build(self.dir, packages={**PACKAGES, "mlx": "0.33.0"}))
        self.assertNewJob(build(self.dir, runtime={**RUNTIME, "python": "3.13"}))
        self.assertNewJob(build(self.dir, runtime={**RUNTIME, "release_major": "28"}))

    def test_verification_only_changes_permit_reverification_without_regeneration(self):
        self.edit("narrator_verifier.py", 'reasons.append("repetition")', 'reasons.append("repetition")  # same')
        self.assertEqual(contracts.changes(self.base, build(self.dir)), [])
        self.edit("narrator_verifier.py", 'if runs["insertion"] >= rules["max_run_words"]:',
                  'if runs["insertion"] > rules["max_run_words"]:')
        self.assertEqual(contracts.changes(self.base, build(self.dir)), ["verification"])
        self.assertEqual(contracts.consequence(["verification"]), "reverify")
        other = build(self.dir, verifier={**VERIFIER, "model_sha256": "f" * 64})
        self.assertEqual(contracts.changes(build(self.dir), other), ["verification"])

    def test_transitive_dependency_mutations_change_v2_but_not_v1(self):
        old_contract = build(self.dir, schema=contracts.SCHEMA_V1)
        edits = [
            ("narrator_segmentation.py", "MAX_JOIN_FRAMES = 24000 * 240", "MAX_JOIN_FRAMES = 24000 * 120", "synthesis"),
            ("narrator_policy.py", 'CONTENT_CLASSES = ("prose", "structured")', 'CONTENT_CLASSES = ("prose",)', "synthesis"),
            ("narrator_synthesis.py", "SAMPLE_RATE = 24000", "SAMPLE_RATE = 22050", "synthesis"),
            ("narrator_breeze.py", "MAX_MODEL_FILES = 4096", "MAX_MODEL_FILES = 8192", "synthesis"),
            ("narrator_reference.py", "return hashlib.sha256(raw).hexdigest()", "return hashlib.sha256(raw + b'x').hexdigest()", "synthesis"),
            ("narrator_jobs.py", "MAX_ATTEMPT_FILES = 100", "MAX_ATTEMPT_FILES = 99", "synthesis"),
            ("narrator_verifier.py", 'return response["transcript"]', 'return response["transcript"].lower()', "verification"),
            ("narrator_verifier.py", "from operator import mul", "from operator import add as mul", "verification"),
        ]
        for name, old, new, part in edits:
            with self.subTest(name=name, old=old):
                path = self.dir / name
                original = path.read_text(encoding="utf-8")
                self.edit(name, old, new)
                self.assertEqual(contracts.changes(self.base, build(self.dir)), [part])
                self.assertEqual(contracts.identity(old_contract),
                                 contracts.identity(build(self.dir, schema=contracts.SCHEMA_V1)))
                path.write_text(original, encoding="utf-8")

    def test_v1_schema_remains_readable_without_reinterpretation(self):
        old = build(self.dir, schema=contracts.SCHEMA_V1)
        self.assertEqual(old["synthesis"]["bindings"], contracts.bindings(contracts.SYNTHESIS, self.dir))
        self.assertEqual(old["verification"]["bindings"], contracts.bindings(contracts.VERIFICATION, self.dir))
        self.assertEqual(contracts.identity(old), contracts.identity(json.loads(json.dumps(old))))
        self.assertEqual(contracts.changes(old, self.base), ["contract-schema"])
        self.assertEqual(contracts.consequence(["contract-schema"]), "schema")

    def test_missing_or_duplicated_bound_symbols_fail_closed(self):
        self.edit("narrator_policy.py", "def route(", "def route_v2(")
        with self.assertRaises(SynthesisError):
            build(self.dir)

    def test_invalid_contracts_are_refused(self):
        broken = json.loads(json.dumps(self.base))
        del broken["synthesis"]["bindings"]["narrator_mlx.py"]
        with self.assertRaises(SynthesisError):
            contracts.identity(broken)
        with self.assertRaises(SynthesisError):
            contracts.contract("b" * 64, {"engine": "x"}, source_dir=self.dir, packages=PACKAGES, runtime=RUNTIME)


class ContractJobTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.policy = policies.registered("mlx-b8d4-pause-v1-r1")
        self.plan = book(["The tide rose over the harbour wall. " * 3, "She walked along the quay at dusk."])
        self.contract = build(PACKAGE)

    def run_job(self, contract, max_new=64, renderer=None):
        identity = contracts.identity(contract)
        renderer = renderer or FakeRenderer()
        return narrator_n5.run_policy_job(self.root, self.plan, "c" * 64, identity, self.policy, renderer,
                                          FakeVerifier(renderer), max_new=max_new,
                                          context=fixture_context(adapter=identity), contract=contract)

    def test_new_jobs_are_sealed_under_their_contract_and_resume_under_it(self):
        first = self.run_job(self.contract, max_new=1)
        directory = self.root / jobs.STORE / first["job_id"]
        job = jobs.sealed_job(json.loads((directory / "job.json").read_bytes()), first["job_id"])
        self.assertEqual((job["schema"], job["contract_schema"]), (jobs.JOB_SCHEMA_V3, contracts.SCHEMA))
        self.assertEqual(job["adapter_sha256"], contracts.identity(self.contract))
        self.assertEqual(json.loads((directory / "contract.json").read_bytes()), self.contract)
        second = self.run_job(json.loads(json.dumps(self.contract)))
        self.assertEqual((second["job_id"], second["state"]), (first["job_id"], "research_complete"))

    def test_changed_contracts_are_refused_with_what_they_permit(self):
        first = self.run_job(self.contract, max_new=1)
        synthesis = json.loads(json.dumps(self.contract))
        synthesis["synthesis"]["packages"]["mlx"] = "9.9.9"
        with self.assertRaisesRegex(jobs.JobIdentityError, r"\(synthesis\).*start a new job"):
            self.run_job(synthesis)
        verification = json.loads(json.dumps(self.contract))
        verification["verification"]["verifier"]["model_sha256"] = "f" * 64
        with self.assertRaisesRegex(jobs.JobIdentityError, r"\(verification\).*re-verified"):
            self.run_job(verification)
        directory = self.root / jobs.STORE / first["job_id"]
        self.assertEqual(len(list(directory.glob("*.l*.json"))), 1)

    def test_old_contract_job_is_readable_but_not_continued_under_new_schema(self):
        old = build(PACKAGE, schema=contracts.SCHEMA_V1)
        first = self.run_job(old, max_new=1)
        directory = self.root / jobs.STORE / first["job_id"]
        original = {path.name: path.read_bytes() for path in directory.iterdir() if path.is_file()}
        job = jobs.sealed_job(json.loads(original["job.json"]), first["job_id"])
        self.assertEqual(job["contract_schema"], contracts.SCHEMA_V1)
        self.assertEqual(jobs.read_contract(directory, job), old)
        self.assertEqual(jobs.job_state(directory, job, self.plan)["accepted"], [0])
        with self.assertRaisesRegex(jobs.JobIdentityError, "contract-schema.*original"):
            self.run_job(self.contract)
        self.assertEqual({path.name: path.read_bytes() for path in directory.iterdir() if path.is_file()}, original)
        self.assertEqual(len(list((self.root / jobs.STORE).iterdir())), 1)

    def test_tampered_saved_contract_is_refused(self):
        first = self.run_job(self.contract, max_new=1)
        path = self.root / jobs.STORE / first["job_id"] / "contract.json"
        saved = json.loads(path.read_bytes())
        saved["runtime"]["python"] = "3.99"
        path.write_text(json.dumps(saved), encoding="utf-8")
        with self.assertRaises(jobs.JobIdentityError):
            self.run_job(self.contract)

    def test_jobs_made_before_contracts_keep_their_adapter_identity(self):
        renderer = FakeRenderer()
        legacy = narrator_n5.run_policy_job(self.root, self.plan, "c" * 64, "d" * 64, self.policy, renderer,
                                            FakeVerifier(renderer), max_new=1, context=fixture_context())
        job = json.loads((self.root / jobs.STORE / legacy["job_id"] / "job.json").read_bytes())
        self.assertEqual(job["schema"], jobs.JOB_SCHEMA_V2)
        self.assertFalse((self.root / jobs.STORE / legacy["job_id"] / "contract.json").exists())
        contract, identity = narrator_n5.job_identity(self.root, self.plan, "b" * 64, VERIFIER)
        self.assertIsNone(contract)
        with self.assertRaises(jobs.JobIdentityError):
            self.run_job(self.contract)
        with tempfile.TemporaryDirectory() as fresh:
            contract, identity = narrator_n5.job_identity(fresh, self.plan, "b" * 64, VERIFIER)
            self.assertEqual(identity, contracts.identity(contract))


if __name__ == "__main__":
    unittest.main()
