import io
import json
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
import wave

from transcriber import narrator_jobs as jobs
from transcriber import narrator_n5, narrator_policy as policies, narrator_verifier as verifier
from transcriber.narrator_qualification import sha
from transcriber.narrator_synthesis import PLANNER_V2, POLICY as PLANNER_V1, SynthesisError
from transcriber.workbench.narrator import audiobook_plan
from transcriber.narrator_source import manifest, section


CATALOGUE = ("Index of songs gathered at the harbour\n\nBallad of the Grey Mare\n\nTobias Venn\n\n14\n\n"
             "Harbour Lights, The\n\nMary Ann\n\n37\n\nKettle on the Hob\n\nTobias Venn\n\n52\n\n"
             "Lament for the Pilot Boat\n\nJosiah Penn\n\n68")


def wav(seconds=2.0, amplitude=3000, silent_tail=0.0, tag=0):
    frames = int(seconds * 24000)
    quiet = int(silent_tail * 24000)
    body = bytes()
    pattern = (amplitude + tag % 7).to_bytes(2, "little", signed=True) + (-amplitude).to_bytes(2, "little", signed=True)
    body = pattern * ((frames - quiet) // 2) + b"\x00\x00" * quiet
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(24000)
        audio.writeframes(body)
    return stream.getvalue()


def book(texts, planner=PLANNER_V1):
    source = manifest(b"private source", "epub", "Fixture", "Author", [
        section(i, {"spine_index": i, "member": f"{i}.xhtml", "linear": True}, text, {})
        for i, text in enumerate(texts)], extraction={"engine": "fixture"})
    return audiobook_plan(source, {"manifest_sha256": source["manifest_sha256"],
                                   "sections": list(range(len(texts))), "reviewed": True, "license": True}, planner)[1]


class FakeRenderer:
    def __init__(self, script=None):
        self.script = script or (lambda text, route: ("pass", None))
        self.calls = []
        self.transcripts = {}

    def attempt(self, spoken, route):
        self.calls.append((spoken, route["route"], route["precision"]["name"], route["seed"],
                           route["generation"]["temperature"]))
        outcome, seconds = self.script(spoken, route)
        words = spoken.replace(".", " ").split()
        seconds = seconds or max(0.5, len(spoken) / 14)
        transcript = {"pass": " ".join(words), "omit": " ".join(words[:2] + words[6:]),
                      "loop": " ".join(words + words[-4:])}[outcome]
        raw = wav(seconds, tag=len(self.calls))
        self.transcripts[sha(raw)] = transcript
        return raw, {"render_s": seconds / 2, "tokens": 10, "token_limited": False, "audio_s": seconds,
                     "peak_mlx_bytes": 1, "active_mlx_bytes": 1, "cache_mlx_bytes": 1, "swapout_delta_bytes": 0}


def fixture_context(adapter="d" * 64, model="e" * 64):
    from transcriber import narrator_provenance
    implementation = narrator_provenance.implementation(
        Path(__file__).resolve().parents[1], adapter, revision={"commit": None, "commit_state": "unavailable"})
    return narrator_provenance.worker_context(implementation, model, {"engine": "fixture", "model": "fixture"})


class FakeVerifier:
    def __init__(self, renderer, fail_after=None):
        self.renderer = renderer
        self.fail_after = fail_after
        self.count = 0

    def transcribe(self, path):
        self.count += 1
        if self.fail_after is not None and self.count > self.fail_after:
            raise verifier.VerificationUnavailable("Local verifier stopped unexpectedly.")
        return self.renderer.transcripts[sha(Path(path).read_bytes())]


class VerdictTests(unittest.TestCase):
    def policy(self):
        return policies.registered("mlx-b8d4-pause-v1-r1")

    def judge(self, transcript, content_class="prose", seconds=None, raw=None, **render):
        source = "The keeper climbed the stair and trimmed the lamp before the storm arrived."
        seconds = seconds if seconds is not None else 5.0
        return verifier.verdict(self.policy(), content_class, source, transcript, raw or wav(seconds),
                                {"audio_s": seconds, "token_limited": False, **render})

    def test_structural_prose_check_tolerates_name_spellings(self):
        good = self.judge("The keeper climbed the stairs and trimmed the lamp before the storm arrived")
        self.assertTrue(good["passed"], good["reasons"])
        self.assertEqual(self.judge("The keeper climbed the storm arrived")["reasons"], ["omission"])
        looped = self.judge("The keeper climbed the stair and trimmed the lamp before the storm arrived "
                            "before the storm arrived")
        self.assertEqual(looped["reasons"], ["repetition"])
        self.assertEqual(self.judge("")["reasons"], ["omission"])
        self.assertEqual(self.judge("word " * 2100)["reasons"], ["unscorable"])

    def test_structured_text_is_checked_strictly(self):
        result = self.judge("The keeper climbed the stairs and trimmed the lamp before the storm arrived",
                            content_class="structured")
        self.assertEqual(result["reasons"], ["mismatch"])
        self.assertEqual(result["check"], "strict")

    def test_duration_cap_token_limit_and_silence(self):
        text = "The keeper climbed the stair and trimmed the lamp before the storm arrived"
        self.assertIn("duration-short", self.judge(text, seconds=0.5)["reasons"])
        self.assertIn("duration-long", self.judge(text, seconds=40)["reasons"])
        self.assertIn("over-cap", self.judge(text, seconds=61)["reasons"])
        self.assertIn("token-limit", self.judge(text, token_limited=True)["reasons"])
        self.assertEqual(self.judge(text, raw=wav(8, silent_tail=3.0), seconds=8)["reasons"], ["silence"])
        self.assertTrue(self.judge(text, raw=wav(5, silent_tail=1.5), seconds=5)["passed"])

    def test_silence_measurement(self):
        quiet = verifier.silences(verifier.pcm(wav(4, silent_tail=1.0)))
        self.assertEqual((quiet["leading_s"], quiet["internal_s"]), (0.0, 0.0))
        self.assertAlmostEqual(quiet["trailing_s"], 1.0, delta=0.03)
        self.assertEqual(verifier.silences(verifier.pcm(wav(1, amplitude=0)))["internal_s"], 0.0)

    def test_edit_runs_follow_the_qualified_definition(self):
        changes = [{"op": "deletion"}, {"op": "deletion"}, {"op": "substitution"}, {"op": "deletion"},
                   {"op": "insertion"}, {"op": "insertion"}, {"op": "insertion"}]
        self.assertEqual(verifier.edit_runs(changes), {"deletion": 2, "insertion": 3})


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.policy = policies.registered("mlx-b8d4-pause-v1-r1")

    def run_job(self, plan, renderer, fake=None, **kwargs):
        options = {"max_new": 64, "context": fixture_context()}
        options.update(kwargs)
        return narrator_n5.run_policy_job(self.root, plan, "c" * 64, "d" * 64, self.policy, renderer,
                                          fake or FakeVerifier(renderer), **options)

    def directory(self, result):
        return self.root / "narrator-research" / result["job_id"]

    def test_verified_job_completes_and_restart_regenerates_nothing(self):
        plan = book(["The tide rose over the harbour wall. " * 3, "She walked along the quay at dusk."])
        renderer = FakeRenderer()
        result = self.run_job(plan, renderer)
        self.assertEqual(result["state"], "research_complete")
        self.assertEqual(result["completed_segments"], plan["segment_count"])
        self.assertEqual({call[3] for call in renderer.calls}, {7})
        renderer.calls.clear()
        again = self.run_job(plan, renderer)
        self.assertEqual((again["generated_segments"], renderer.calls), (0, []))
        self.assertEqual(again["job_id"], result["job_id"])

    def test_spoken_policy_verifies_expanded_text_and_retains_edit_evidence(self):
        source = "Chapter IV\n\nThe king (r. 610) ruled the land."
        plan = book([source], PLANNER_V2)
        self.policy = policies.registered("mlx-b8d4-spoken-v1-r1")
        renderer = FakeRenderer()
        result = self.run_job(plan, renderer)
        self.assertEqual(result["state"], "research_complete")
        self.assertEqual(renderer.calls[0][0], "Chapter four. The king (reigned 610) ruled the land.")
        directory = self.directory(result)
        job = jobs.sealed_job(json.loads((directory / "job.json").read_text()))
        attempt_path = next(directory.glob("000000.l*.json"))
        record = json.loads(attempt_path.read_text())
        evidence = record["verification"]["presentation"]
        self.assertEqual(evidence["spoken_text"], renderer.calls[0][0])
        self.assertEqual(evidence["spoken_sha256"], record["spoken_sha256"])
        self.assertEqual(record["provenance"]["input"]["source_sha256"], evidence["source_sha256"])
        self.assertEqual(record["verification"]["checks"]["word_error_rate"], 0)
        self.assertEqual(plan["segments"][0]["text"], source)
        jobs.verified_segment(directory, job, plan["segments"][0])
        record["verification"]["presentation"]["spoken_text"] = "changed"
        attempt_path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(SynthesisError, "spoken-text evidence"):
            jobs.verified_segment(directory, job, plan["segments"][0])

    def test_spoken_policy_requires_the_sentence_aware_planner(self):
        self.policy = policies.registered("mlx-b8d4-spoken-v1-r1")
        renderer = FakeRenderer()
        with self.assertRaisesRegex(SynthesisError, "sentence-chunks-v2"):
            self.run_job(book(["Chapter IV\n\nThe king returned."]), renderer)
        self.assertEqual(renderer.calls, [])

    def test_rejected_prose_retries_with_derived_seeds_then_falls_back_to_q8(self):
        plan = book(["The keeper climbed the long stair and trimmed the lamp before the storm."])
        renderer = FakeRenderer(lambda text, route: ("omit" if route["attempt"] < 4 else "pass", None))
        result = self.run_job(plan, renderer)
        self.assertEqual(result["state"], "research_complete")
        self.assertEqual([c[3] for c in renderer.calls], [7, 1007, 2007, 7, 1007])
        self.assertEqual([c[2] for c in renderer.calls], ["b8d4"] * 3 + ["q8"] * 2)
        self.assertEqual((result["retries"], result["fallback_attempts"]), (4, 2))
        raw, marker = jobs.verified_segment(self.directory(result), jobs.sealed_job(
            json.loads((self.directory(result) / "job.json").read_text())), plan["segments"][0])
        self.assertEqual((marker["pieces"][0]["route"], marker["pieces"][0]["precision"]), ("fallback", "q8"))
        self.assertEqual(len(marker["pieces"][0]["history"]), 5)

    def test_structured_failures_fail_closed_to_review_without_fallback(self):
        plan = book([CATALOGUE, "The lighthouse stood above the cove."])
        renderer = FakeRenderer(lambda text, route: ("omit" if "Venn" in text else "pass", None))
        result = self.run_job(plan, renderer)
        self.assertEqual(result["state"], "needs_review")
        self.assertEqual(result["needs_review_segments"], [0])
        self.assertEqual(result["completed_segments"], 1)
        structured = [c for c in renderer.calls if "Venn" in c[0]]
        self.assertTrue(all(c[2] == "b8d4" and c[4] == 0.6 for c in structured))
        review = json.loads((self.directory(result) / "000000.review.json").read_text())
        self.assertEqual(review["reasons"], ["mismatch", "omission"])
        self.assertFalse((self.directory(result) / "000000.wav").exists())
        renderer.calls.clear()
        again = self.run_job(plan, renderer)
        self.assertEqual((renderer.calls, again["state"]), ([], "needs_review"))

    def test_over_cap_audio_triggers_relayout_and_keeps_the_evidence(self):
        text = "The keeper wrote every evening in the log. " * 12
        plan = book([text])
        renderer = FakeRenderer(lambda spoken, route: ("pass", 62.0 if len(spoken) > 300 else None))
        result = self.run_job(plan, renderer)
        self.assertEqual((result["state"], result["relayouts"]), ("research_complete", 1))
        directory = self.directory(result)
        self.assertTrue((directory / "000000.l0.p00.a00.json").is_file())
        marker = json.loads((directory / "000000.json").read_text())
        self.assertEqual(marker["layout"]["level"], 1)
        self.assertGreater(len(marker["pieces"]), 1)

    def test_verifier_outage_records_nothing_and_resume_reuses_verified_attempts(self):
        plan = book(["The tide rose over the harbour wall. " * 3, "She walked along the quay at dusk.",
                     "The bell rang twice."])
        renderer = FakeRenderer()
        with self.assertRaises(verifier.VerificationUnavailable):
            self.run_job(plan, renderer, FakeVerifier(renderer, fail_after=1))
        files = sorted(p.name for p in next((self.root / "narrator-research").iterdir()).iterdir())
        self.assertEqual([f for f in files if f.endswith(".json") and ".l0." in f], ["000000.l0.p00.a00.json"])
        self.assertNotIn("000001.l0.p00.a00.json", files)
        first_calls = len(renderer.calls)
        result = self.run_job(plan, renderer)
        self.assertEqual(result["state"], "research_complete")
        self.assertEqual(len(renderer.calls) - first_calls, plan["segment_count"] - 1)
        self.assertEqual(result["attempts"], plan["segment_count"] - 1)

    def test_budget_and_stop_request(self):
        plan = book(["The tide rose over the harbour wall.", "She walked along the quay.", "The bell rang."])
        renderer = FakeRenderer()
        stop = self.root / "stop"
        stop.touch()
        self.assertEqual(self.run_job(plan, renderer, stop=stop)["generated_segments"], 0)
        stop.unlink()
        first = self.run_job(plan, renderer, max_new=1)
        self.assertEqual((first["generated_segments"], first["state"]), (1, "paused"))
        with self.assertRaises(SynthesisError):
            self.run_job(plan, renderer, max_new=0)
        with self.assertRaisesRegex(SynthesisError, "resume refused"):
            self.run_job(plan, renderer, expected_job="e" * 64)

    def test_progress_reports_verified_state(self):
        plan = book(["The tide rose over the harbour wall.", "She walked along the quay."])
        events = []
        self.run_job(plan, FakeRenderer(), progress=events.append)
        self.assertEqual([e["completed_segments"] for e in events], [0, 1, 2])
        self.assertTrue(all(e["policy"] == "mlx-b8d4-pause-v1-r1" for e in events))


class VerifierClientTests(unittest.TestCase):
    def test_verifier_runs_only_while_transcribing_and_must_keep_its_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "transcriber"
            package.mkdir()
            (package / "__init__.py").write_text("")
            (root / "identity.txt").write_text("one")
            (package / "narrator_verifier.py").write_text(textwrap.dedent('''
                import json, pathlib, sys
                print(json.dumps({"hello": {"protocol": "fitbaus.narrator-verifier/v1", "engine": "fake",
                                            "weights": pathlib.Path("identity.txt").read_text()}}), flush=True)
                for line in sys.stdin:
                    request = json.loads(line)
                    if request["path"].endswith("bad.wav"):
                        print(json.dumps({"id": request["id"], "error": "RuntimeError"}), flush=True)
                    elif request["path"].endswith("crash.wav"):
                        sys.exit(1)
                    else:
                        print(json.dumps({"id": request["id"], "transcript": "hello", "verify_s": 0.5}), flush=True)
            '''))
            client = verifier.VerifierClient(sys.executable, "fake", root)
            try:
                self.assertEqual(client.identity["engine"], "fake")
                self.assertIsNone(client.process)
                self.assertEqual(client.transcribe(root / "a.wav"), "hello")
                self.assertIsNone(client.process)
                self.assertEqual(client.transcribe(root / "b.wav"), "hello")
                self.assertEqual((client.verify_s, client.starts), (1.0, 3))
                for name in ("bad.wav", "crash.wav"):
                    with self.assertRaises(verifier.VerificationUnavailable):
                        client.transcribe(root / name)
                    self.assertIsNone(client.process)
                events = []

                class Renderer:
                    def begin_verification(self):
                        if client.process is not None:
                            raise AssertionError("Verifier already started")
                        events.append("released")

                    def end_verification(self):
                        if client.process is not None:
                            raise AssertionError("Verifier still running")
                        events.append("unblocked")

                renderer = Renderer()
                for limit in (0, 65, True, 1.5):
                    with self.assertRaisesRegex(verifier.VerificationUnavailable, "request limit"):
                        with client.exclusive_batch(renderer, limit):
                            self.fail("Invalid batch opened")
                self.assertEqual(events, [])
                starts = client.starts
                with client.exclusive_batch(renderer, 2) as session:
                    process = client.process
                    self.assertIs(session, client)
                    self.assertEqual(events, ["released"])
                    self.assertEqual(client.transcribe(root / "a.wav"), "hello")
                    self.assertEqual(client.transcribe(root / "b.wav"), "hello")
                    self.assertIs(client.process, process)
                    with self.assertRaisesRegex(verifier.VerificationUnavailable, "already active"):
                        with client.exclusive_batch(renderer, 1):
                            self.fail("Nested batch opened")
                    with self.assertRaisesRegex(verifier.VerificationUnavailable, "exhausted"):
                        client.transcribe(root / "c.wav")
                    with self.assertRaisesRegex(verifier.VerificationUnavailable, "cannot be restarted"):
                        client.start()
                self.assertIsNotNone(process.poll())
                self.assertIsNone(client.process)
                self.assertEqual(client.starts, starts + 1)
                self.assertEqual(client.batches, 1)
                self.assertEqual(events, ["released", "unblocked"])
                for name in ("bad.wav", "crash.wav"):
                    with client.exclusive_batch(renderer, 3):
                        with self.assertRaises(verifier.VerificationUnavailable):
                            client.transcribe(root / name)
                        self.assertIsNone(client.process)
                        with self.assertRaisesRegex(verifier.VerificationUnavailable, "failed"):
                            client.transcribe(root / "a.wav")
                        with self.assertRaisesRegex(verifier.VerificationUnavailable, "cannot be restarted"):
                            client.start()
                    self.assertEqual(events[-2:], ["released", "unblocked"])
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    with client.exclusive_batch(renderer, 2):
                        client.transcribe(root / "a.wav")
                        raise RuntimeError("interrupted")
                self.assertIsNone(client.process)
                self.assertEqual(events[-2:], ["released", "unblocked"])
                self.assertEqual(client.transcribe(root / "a.wav"), "hello")
                (root / "identity.txt").write_text("two")
                with self.assertRaisesRegex(verifier.VerificationUnavailable, "changed"):
                    with client.exclusive_batch(renderer, 1):
                        self.fail("Changed identity admitted")
                self.assertIsNone(client.process)
                self.assertEqual(events[-2:], ["released", "unblocked"])
                with self.assertRaisesRegex(verifier.VerificationUnavailable, "changed"):
                    client.transcribe(root / "a.wav")
            finally:
                client.close()
            with self.assertRaises(verifier.VerificationUnavailable):
                verifier.VerifierClient("relative/python", "fake", root)


if __name__ == "__main__":
    unittest.main()
