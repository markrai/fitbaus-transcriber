import base64
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from heavy import PROFILE_PREFIX, TranscriberServer, WorkbenchError, checkpoint_directory
from transcriber.contract import AudioIdentity, Cue, TranscriptWindow
from epub_delivery import png_dimensions
from epub_enrichment import canonical

from stem.notation_artifact import SCHEMA, build_artifact, prepare
from stem.notation_render import render_batch, transparent_svg
from stem.notation_publish import publish

IDENTITY = AudioIdentity("home", "book", "a" * 64)
PROFILE = PROFILE_PREFIX + "auto"
RENDERER = {"policy": "fixture", "lock_sha256": "a" * 64, "worker_sha256": "b" * 64}


def window():
    return TranscriptWindow(IDENTITY, 0, 3000, (
        Cue(0, 1000, "Einstein said E equals"),
        Cue(1100, 2000, "M C square."),
        Cue(2100, 3000, "E Equals M C Square."),
    ))


def fixture_png():
    image = Image.new("RGBA", (4, 4))
    image.putpixel((1, 1), (245, 245, 245, 255))
    target = io.BytesIO()
    image.save(target, format="PNG")
    raw = target.getvalue()
    return {"png_sha256": hashlib.sha256(raw).hexdigest(), "width": 4, "height": 4,
            "size": len(raw), "payload_base64": base64.b64encode(raw).decode("ascii")}


class NotationArtifactTests(unittest.TestCase):
    def test_real_renderer_uses_transparent_off_white_glyphs(self):
        formulas = ["E=mc^{2}", r"\frac{x}{y}", r"\sqrt{x}", r"\sin\left(\theta\right)",
                    r"\cos\left(x\right)", r"\log\left(x\right)"]
        outcomes = render_batch(formulas)
        self.assertEqual(set(outcomes), set(formulas))
        for tex, (output, reason) in outcomes.items():
            with self.subTest(tex=tex):
                self.assertIsNone(reason)
                raw = base64.b64decode(output["payload_base64"])
                self.assertEqual(png_dimensions(raw), (output["width"], output["height"]))
                with Image.open(io.BytesIO(raw)) as image:
                    image.load()
                    self.assertEqual(image.mode, "RGBA")
                    self.assertEqual(image.getextrema()[3][0], 0)
                    self.assertGreater(image.getextrema()[3][1], 0)
                    self.assertTrue(any(a > 200 and min(r, g, b) >= 235 for r, g, b, a in image.getdata()))

    def test_real_renderer_retains_complete_distinct_equations(self):
        formulas = ["4", "4+3+3+2=12", "a^{2}", "a^{2}=2b^{2}", "a^{2}+b^{2}=c^{2}",
                    "A+S", "A-S", "t=0", "t=1", "t=2", "x-y", "x+y=b", "E=mc^{2}",
                    r"s=\frac{\pi}{4}", r"x=\cos\left(t\right)"]
        outcomes = render_batch(formulas)
        for tex, (image, reason) in outcomes.items():
            with self.subTest(tex=tex):
                self.assertIsNone(reason)
                self.assertIsNotNone(image)
        self.assertTrue(all(output is not None for output, _ in outcomes.values()),
                        "At least one equation failed to render; see subtest diagnostics")
        images = {tex: output for tex, (output, _) in outcomes.items()}
        self.assertEqual(len({output["png_sha256"] for output in images.values()}), len(formulas))
        self.assertGreater(images["4+3+3+2=12"]["width"], 4 * images["4"]["width"])
        self.assertGreater(images["a^{2}+b^{2}=c^{2}"]["width"], 3 * images["a^{2}"]["width"])
        self.assertGreater(images["a^{2}=2b^{2}"]["width"], 2 * images["a^{2}"]["width"])
        self.assertGreater(images["x+y=b"]["width"], images["x-y"]["width"])

    def test_ambiguous_image_identity_withholds_all_conflicting_expressions(self):
        source = TranscriptWindow(IDENTITY, 0, 3000, (
            Cue(0, 1000, "x equals 1."),
            Cue(1100, 2000, "x equals 2."),
            Cue(2100, 3000, "x equals 1."),
        ))
        image = fixture_png()
        with patch("stem.notation_artifact.renderer_identity", return_value=RENDERER), \
                patch("stem.notation_artifact.render_batch", return_value={
                    "x=1": (image, None), "x=2": (image, None)}):
            artifact = build_artifact(IDENTITY, PROFILE, 3000, [source])
        self.assertEqual(artifact["summary"]["recognized_count"], 3)
        self.assertEqual(artifact["summary"]["withheld_reasons"], {"ambiguous_png_identity": 3})
        self.assertEqual(artifact["annotations"], [])
        self.assertEqual(artifact["pngs"], [])

    def test_sanitizer_rejects_active_markup(self):
        with self.assertRaises(ValueError):
            transparent_svg(b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><script/></svg>')

    def test_exact_provenance_deduplication_and_reuse(self):
        source = window()
        raw = canonical(source.to_json())
        image = fixture_png()
        with tempfile.TemporaryDirectory() as temp, \
                patch("stem.notation_artifact.renderer_identity", return_value=RENDERER), \
                patch("stem.notation_artifact.render_batch", return_value={"E=mc^{2}": (image, None)}) as render:
            root = Path(temp)
            directory = checkpoint_directory(root, IDENTITY, PROFILE)
            directory.mkdir(parents=True)
            path = directory / "0.json"
            path.write_bytes(raw)
            result = prepare(root, IDENTITY, PROFILE, 3000)
            render.assert_called_once_with(["E=mc^{2}"])
            self.assertEqual(result["candidate_count"], 2)
            self.assertEqual(result["unique_png_count"], 1)
            stored = (root / "notation" / (result["artifact_id"] + ".json")).read_bytes()
            self.assertEqual(hashlib.sha256(stored).hexdigest(), result["artifact_id"])
            artifact = json.loads(stored)
            self.assertEqual(artifact["schema"], SCHEMA)
            self.assertEqual(artifact["identity"]["transcript_sha256"], hashlib.sha256(raw + b"\n").hexdigest())
            self.assertFalse(artifact["playback_qualified"])
            first, second = artifact["annotations"]
            self.assertEqual(first["png_sha256"], second["png_sha256"])
            self.assertEqual((first["start_ms"], first["end_ms"]), (0, 2000))
            for row in artifact["annotations"]:
                self.assertEqual(row["window_sha256"], hashlib.sha256(raw).hexdigest())
                for span in row["spans"]:
                    cue = source.cues[span["cue_index"]]
                    self.assertEqual(cue.text[span["start"]:span["end"]], span["source_text"])
            self.assertTrue(prepare(root, IDENTITY, PROFILE, 3000)["reused"])
            self.assertEqual(path.read_bytes(), raw)

    def test_artifact_withholds_arithmetic_continuation_at_window_edge(self):
        first = TranscriptWindow(IDENTITY, 0, 300000, (
            Cue(290000, 294000, "x squared."),
            Cue(295000, 300000, "the quantity of 1 plus o squared"),
        ))
        second = TranscriptWindow(IDENTITY, 300000, 301000, (
            Cue(300000, 301000, "minus 1, all divided by O."),
        ))
        with patch("stem.notation_artifact.renderer_identity", return_value=RENDERER), \
                patch("stem.notation_artifact.render_batch", return_value={"x^{2}": (fixture_png(), None)}) as render:
            artifact = build_artifact(IDENTITY, PROFILE, 301000, iter((first, second)))
        render.assert_called_once_with(["x^{2}"])
        self.assertEqual(artifact["summary"]["candidate_count"], 1)
        self.assertEqual(artifact["summary"]["window_count"], 2)

    def test_artifact_uses_one_window_lookahead_without_joining_source_spans(self):
        first = TranscriptWindow(IDENTITY, 0, 300000, (
            Cue(290000, 294000, "x squared."),
            Cue(295000, 300000, "48,597 is approximately equal to 10 to the power of 1."),
        ))
        second = TranscriptWindow(IDENTITY, 300000, 301000, (
            Cue(300000, 301000, "power of 4.6866."),
        ))
        with patch("stem.notation_artifact.renderer_identity", return_value=RENDERER), \
                patch("stem.notation_artifact.render_batch", return_value={"x^{2}": (fixture_png(), None)}) as render:
            artifact = build_artifact(IDENTITY, PROFILE, 301000, iter((first, second)))
        render.assert_called_once_with(["x^{2}"])
        self.assertEqual(artifact["summary"]["candidate_count"], 1)
        self.assertEqual(artifact["summary"]["window_count"], 2)
        self.assertEqual(artifact["identity"]["transcript_sha256"],
                         hashlib.sha256(canonical(first.to_json()) + b"\n" +
                                        canonical(second.to_json()) + b"\n").hexdigest())

    def test_render_rejection_preserves_plain_narration_fallback(self):
        with patch("stem.notation_artifact.renderer_identity", return_value=RENDERER), \
                patch("stem.notation_artifact.render_batch", return_value={"E=mc^{2}": (None, "svg_rejected")}):
            artifact = build_artifact(IDENTITY, PROFILE, 3000, [window()])
        self.assertEqual(artifact["annotations"], [])
        self.assertEqual(artifact["pngs"], [])
        self.assertEqual(artifact["summary"]["withheld_reasons"], {"svg_rejected": 2})

    def test_reject_incomplete_or_stale_sources_before_rendering(self):
        with patch("stem.notation_artifact.render_batch") as render:
            for windows, duration in (([], 3000), ([window()], 3001), ([window(), window()], 3000)):
                with self.assertRaises(ValueError):
                    build_artifact(IDENTITY, PROFILE, duration, windows)
            with self.assertRaises(ValueError):
                build_artifact(AudioIdentity("home", "other", "a" * 64), PROFILE, 3000, [window()])
            render.assert_not_called()

    def test_publish_revalidates_local_checkpoints_and_acknowledgement(self):
        source = window()
        raw = canonical(source.to_json())
        image = fixture_png()
        with tempfile.TemporaryDirectory() as temp, \
                patch("stem.notation_artifact.renderer_identity", return_value=RENDERER), \
                patch("stem.notation_artifact.render_batch", return_value={"E=mc^{2}": (image, None)}):
            root = Path(temp)
            directory = checkpoint_directory(root, IDENTITY, PROFILE)
            directory.mkdir(parents=True)
            path = directory / "0.json"
            path.write_bytes(raw)
            candidate = prepare(root, IDENTITY, PROFILE, 3000)
            key = candidate["artifact_id"]
            artifact = (root / "notation" / (key + ".json")).read_bytes()
            parent = ["fitbaus-background-v1", "home", "book", "a" * 64, PROFILE, 0, 3000]
            job_id = hashlib.sha256(json.dumps(parent, separators=(",", ":")).encode("ascii")).hexdigest()
            ack = {"state": "staged", "candidate_id": key, "job_id": job_id,
                   "audio_revision": "a" * 64, "candidate_count": 2, "reused": False,
                   "playback_qualified": False}
            server = TranscriberServer("server", "/srv/transcriber")
            with patch.object(server, "call", return_value=ack) as call:
                self.assertEqual(publish(root, key, server, "secret"), ack)
                call.assert_called_once_with("python -m transcriber stage-notation --token-stdin --candidate-id " + key,
                                             b"secret\n" + artifact, timeout=300)
                call.return_value = {**ack, "candidate_count": 1}
                with self.assertRaisesRegex(WorkbenchError, "acknowledgement"):
                    publish(root, key, server, "secret")
                call.reset_mock()
                changed = source.to_json()
                changed["cues"][0]["text"] = "Different words"
                path.write_bytes(canonical(changed))
                with self.assertRaisesRegex(ValueError, "no longer matches"):
                    publish(root, key, server, "secret")
                call.assert_not_called()
                path.write_bytes(raw)
                for change in ("obsolete", "collision"):
                    value = json.loads(artifact)
                    if change == "obsolete":
                        value["policy"]["renderer"]["worker_sha256"] = "09e1d15b6b528a5c1163c40b77e55decf4275596bfa0a59d3c05124489c03c80"
                    else:
                        value["annotations"][1]["latex"] = "x=1"
                    rejected = canonical(value)
                    rejected_id = hashlib.sha256(rejected).hexdigest()
                    (root / "notation" / (rejected_id + ".json")).write_bytes(rejected)
                    with self.assertRaisesRegex(ValueError, "regenerate candidate"):
                        publish(root, rejected_id, server, "secret")
                    call.assert_not_called()
                (root / "notation" / (key + ".json")).write_bytes(artifact + b" ")
                with self.assertRaisesRegex(ValueError, "digest"):
                    publish(root, key, server, "secret")
                call.assert_not_called()

    def test_renderer_change_and_png_budget_fail_closed(self):
        output = fixture_png()
        with patch("stem.notation_artifact.render_batch", return_value={"E=mc^{2}": (output, None)}):
            with patch("stem.notation_artifact.renderer_identity", side_effect=[RENDERER, {}]):
                with self.assertRaisesRegex(RuntimeError, "changed"):
                    build_artifact(IDENTITY, PROFILE, 3000, [window()])
            with patch("stem.notation_artifact.renderer_identity", return_value=RENDERER), \
                    patch("stem.notation_artifact.MAX_TOTAL_PNG", 1):
                with self.assertRaisesRegex(ValueError, "PNG budget"):
                    build_artifact(IDENTITY, PROFILE, 3000, [window()])


if __name__ == "__main__":
    unittest.main()
