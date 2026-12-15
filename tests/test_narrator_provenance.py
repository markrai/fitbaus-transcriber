import json
from pathlib import Path
import tempfile
import unittest

from tests.test_narrator_n5 import FakeRenderer, FakeVerifier, book, fixture_context, wav
from transcriber import narrator_jobs as jobs
from transcriber import narrator_n5, narrator_policy as policies, narrator_presentation, narrator_provenance
from transcriber import narrator_verifier
from transcriber.narrator_qualification import canonical, sha
from transcriber.narrator_synthesis import SynthesisError


class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.policy = policies.registered("mlx-b8d4-pause-v1-r1")
        self.plan = book(["The tide rose over the harbour wall and the boats lifted. " * 2,
                          "She walked along the quay at dusk."])

    def run_job(self, renderer=None, **options):
        renderer = renderer or FakeRenderer()
        values = {"max_new": 64, "context": fixture_context()}
        values.update(options)
        return narrator_n5.run_policy_job(self.root, self.plan, "c" * 64, "d" * 64, self.policy, renderer,
                                          FakeVerifier(renderer), **values)

    def records(self, result):
        directory = self.root / jobs.STORE / result["job_id"]
        return directory, sorted(directory.glob("*.l*.p*.a*.json"))

    def test_every_new_attempt_records_complete_provenance(self):
        result = self.run_job(FakeRenderer(lambda text, route: ("omit" if route["attempt"] == 0 else "pass", None)))
        directory, paths = self.records(result)
        self.assertGreaterEqual(len(paths), 4)
        for path in paths:
            record = json.loads(path.read_bytes())
            self.assertEqual(record["schema"], jobs.ATTEMPT_SCHEMA_V2)
            value = record["provenance"]
            self.assertEqual(value["schema"], narrator_provenance.SCHEMA)
            self.assertEqual(value["implementation"]["adapter_sha256"], "d" * 64)
            self.assertIn("narrator_n5.py", value["implementation"]["modules"])
            self.assertIn("narrator_jobs.py", value["implementation"]["modules"])
            self.assertEqual(value["implementation"]["commit_state"], "unavailable")
            self.assertIsNone(value["implementation"]["commit"])
            self.assertEqual(value["plan"], {"plan_sha256": self.plan["plan_sha256"], "schema": self.plan["schema"],
                                             "planner": self.plan["policy"]})
            self.assertEqual(value["policy"]["presentation"], "pause-v1")
            self.assertEqual(value["policy"]["key"], "mlx-b8d4-pause-v1-r1")
            synthesis = value["synthesis"]
            self.assertEqual((synthesis["seed"], synthesis["route"], synthesis["attempt"]),
                             (record["seed"], record["route"], record["attempt"]))
            self.assertEqual(synthesis["precision"]["name"], record["precision"])
            self.assertEqual(synthesis["model_sha256"], "e" * 64)
            self.assertEqual(synthesis["generation"]["temperature"], 0.9)
            segment = self.plan["segments"][record["segment_index"]]
            self.assertEqual(value["input"]["source_sha256"],
                             sha(segment["text"][record["start"]:record["end"]].encode("utf-8")))
            self.assertEqual(value["audio"]["audio_sha256"], record["audio_sha256"])
            self.assertEqual(value["audio"]["audio_sha256"], sha(path.with_suffix(".wav").read_bytes()))
            self.assertEqual(value["verification"]["policy_sha256"], sha(canonical(self.policy["verification"])))
            self.assertEqual(value["verification"]["transcript_sha256"],
                             sha(record["verification"]["transcript"].encode("utf-8")))
            self.assertEqual(value["verification"]["verifier"], {"engine": "fixture", "model": "fixture"})
        self.assertEqual(result["state"], "research_complete")

    def test_historical_records_without_provenance_remain_valid_and_are_not_backfilled(self):
        job = jobs.policy_job(self.plan, "c" * 64, "d" * 64, self.policy)
        segment = self.plan["segments"][0]
        layout = narrator_presentation.layout(segment["text"], self.policy, 0)
        with jobs.open_policy_job(self.root, self.plan, "c" * 64, "d" * 64, self.policy) as (directory, _):
            for piece, span in enumerate(layout["pieces"]):
                source = segment["text"][span["start"]:span["end"]]
                raw = wav(len(source) / 14, tag=piece)
                verdict = narrator_verifier.verdict(self.policy, "prose", source, source, raw,
                                                    {"audio_s": len(source) / 14, "token_limited": False})
                record = jobs.attempt_record(job, segment, layout, piece, policies.route(self.policy, "prose", 0),
                                             raw, {"audio_s": len(source) / 14}, verdict)
                self.assertEqual(record["schema"], jobs.ATTEMPT_SCHEMA)
                jobs.write_attempt(directory, record, raw)
        historical = sorted(directory.glob("000000.*.json"))
        before = {path.name: path.read_bytes() for path in historical}
        renderer = FakeRenderer()
        result = self.run_job(renderer)
        self.assertEqual(result["state"], "research_complete")
        self.assertEqual(result["attempts"], len(self.records(result)[1]) - len(historical))
        self.assertEqual({path.name: path.read_bytes() for path in historical}, before)
        marker = json.loads((directory / "000000.json").read_bytes())
        self.assertEqual(marker["decision"], "verified")
        newer = [json.loads(p.read_bytes()) for p in directory.glob("000001.*.json")]
        self.assertTrue(newer and all(row["schema"] == jobs.ATTEMPT_SCHEMA_V2 for row in newer))
        self.assertIsNotNone(jobs.verified_segment(directory, job, segment))

    def test_tampered_or_inconsistent_provenance_is_refused(self):
        result = self.run_job()
        directory, paths = self.records(result)
        job = json.loads((directory / "job.json").read_bytes())
        path = paths[0]
        original = json.loads(path.read_bytes())
        segment = self.plan["segments"][original["segment_index"]]
        layout = narrator_presentation.layout(segment["text"], self.policy, original["layout_level"])
        edits = [
            lambda v: v["synthesis"].update(seed=v["synthesis"]["seed"] + 1),
            lambda v: v["input"].update(source_sha256="0" * 64),
            lambda v: v["verification"].update(transcript_sha256="0" * 64),
            lambda v: v["plan"].update(plan_sha256="0" * 64),
            lambda v: v["implementation"].update(commit="a" * 40),
            lambda v: v.pop("audio"),
            lambda v: v["implementation"]["modules"].clear(),
        ]
        for edit in edits:
            record = json.loads(json.dumps(original))
            edit(record["provenance"])
            path.write_bytes(canonical(record))
            with self.assertRaises(SynthesisError):
                jobs.read_attempt(directory, job, segment, layout, original["piece"], original["attempt"])
        stripped = {k: v for k, v in original.items() if k != "provenance"}
        path.write_bytes(canonical(stripped))
        with self.assertRaises(SynthesisError):
            jobs.read_attempt(directory, job, segment, layout, original["piece"], original["attempt"])
        path.write_bytes(canonical(original))
        self.assertIsNotNone(jobs.read_attempt(directory, job, segment, layout, original["piece"],
                                               original["attempt"]))

    def test_attempts_without_provenance_or_from_another_worker_are_refused(self):
        with self.assertRaises(SynthesisError):
            self.run_job(context=None)
        with self.assertRaises(SynthesisError):
            self.run_job(context=fixture_context(adapter="f" * 64))
        self.assertFalse(list((self.root / jobs.STORE).glob("*/*.l*.json")))

    def test_revision_is_read_or_marked_unavailable_never_guessed(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(narrator_provenance.source_revision(empty),
                             {"commit": None, "commit_state": "unavailable"})
        found = narrator_provenance.source_revision(Path(__file__).resolve().parents[1])
        self.assertIn(found["commit_state"], narrator_provenance.COMMIT_STATES)
        if found["commit"] is not None:
            self.assertEqual(len(found["commit"]), 40)

    def test_module_digests_cover_only_loaded_package_sources(self):
        modules = narrator_provenance.loaded_modules()
        self.assertIn("narrator_provenance.py", modules)
        self.assertTrue(all(name.endswith(".py") for name in modules))
        root = Path(narrator_provenance.__file__).resolve().parent
        self.assertEqual(modules["narrator_jobs.py"], sha((root / "narrator_jobs.py").read_bytes()))
        with self.assertRaises(SynthesisError):
            narrator_provenance.loaded_modules(modules={})


if __name__ == "__main__":
    unittest.main()
