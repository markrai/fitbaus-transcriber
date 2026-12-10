import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import wave
from contextlib import redirect_stderr
from unittest.mock import patch

from transcriber import gpu_ownership, gpu_worker, narrator_mlx
from transcriber.narrator_synthesis import SynthesisError
from transcriber.workbench import narrator


class MlxNarratorTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "Native macOS paths are POSIX")
    def test_native_configuration_and_command(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "narrator.json"
            config = {"backend": "mlx", "model_sha256": "a" * 64,
                      **{key: str(root / key) for key in narrator.MLX_PATHS | {"work_dir"}}}
            config_path.write_text(json.dumps(config), encoding="utf-8")
            with patch.object(narrator.sys, "platform", "darwin"), patch.dict(os.environ, {"FITBAUS_NARRATOR_CONFIG": str(config_path)}):
                result = narrator.read_config()
            directory = Path(result["work_dir"]) / "inputs" / ("b" * 64)
            args = narrator.command_for({**result, "expected_job_id": "c" * 64}, directory, 8, True)
            self.assertIn("transcriber.narrator_mlx", args)
            self.assertNotIn("wsl.exe", args)
            self.assertIn("FITBAUS_NARRATOR_STOP_FILE=" + str(directory / "stop-request"), args)
            self.assertIn("FITBAUS_NARRATOR_EXPECTED_JOB=" + "c" * 64, args)
            self.assertIn("--accept-research-license", args)
            self.assertEqual(args[args.index("--work-dir") + 1], result["work_dir"])
            config["backend"] = "cuda"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            with patch.object(narrator.sys, "platform", "darwin"), patch.dict(os.environ, {"FITBAUS_NARRATOR_CONFIG": str(config_path)}):
                with self.assertRaises(narrator.NarratorUIError):
                    narrator.read_config()

    @unittest.skipIf(os.name == "nt", "Native macOS paths are POSIX")
    def test_native_reservation(self):
        with patch.object(gpu_ownership.sys, "platform", "darwin"), patch.object(Path, "home", return_value=Path("/private/user")):
            self.assertEqual(gpu_ownership.reservation_root(),
                             Path("/private/user/Library/Application Support/FitBaus/gpu"))

    def test_supervised_dispatch(self):
        with patch.object(gpu_worker, "verify_worker") as verify, patch.object(narrator_mlx, "main", return_value=0) as run:
            self.assertEqual(gpu_worker.main(["narrator", "mlx", "research-run"]), 0)
            verify.assert_called_once_with("narrator")
            run.assert_called_once_with(["research-run"])
        with patch.object(gpu_ownership, "launch", return_value=0) as launch:
            self.assertEqual(narrator_mlx.launch_cli(["research-run"]), 0)
            launch.assert_called_once_with("narrator", ["mlx", "research-run"])

    def test_reject_quantized_model(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / "config.json"
            config.write_text(json.dumps({"model_type": "breeze_tts", "quantization": {"bits": 4}}))
            with self.assertRaises(SynthesisError):
                narrator_mlx.checked_model(root)

    def test_unsupported_platform(self):
        with patch.object(narrator_mlx.sys, "platform", "linux"):
            with self.assertRaises(SynthesisError):
                narrator_mlx.require_platform()


    def test_default_repository_voice_paths(self):
        args = SimpleNamespace(profile=None, reference_audio=None, reference_text=None)
        directory = narrator_mlx.ROOT / "assets" / "narrator" / "b1"
        self.assertEqual(narrator_mlx.reference_paths(args),
                         (directory / "B1-profile.json", directory / "B1_mature_british_male.wav",
                          directory / "B1-reference.txt"))

    def test_explicit_voice_paths_are_all_or_none(self):
        paths = (Path("profile.json"), Path("voice.wav"), Path("spoken.txt"))
        args = SimpleNamespace(profile=paths[0], reference_audio=paths[1], reference_text=paths[2])
        self.assertEqual(narrator_mlx.reference_paths(args), paths)
        args.reference_text = None
        with self.assertRaises(SynthesisError):
            narrator_mlx.reference_paths(args)


    def test_worker_failure_reports_exception_in_private_diagnostic(self):
        args = ["research-run", "--model", "model", "--work-dir", "work",
                "--profile", "profile", "--reference-audio", "voice", "--reference-text", "text",
                "--source", "source", "--review", "review", "--plan", "plan",
                "--model-sha256", "a" * 64, "--max-new", "1", "--accept-research-license"]
        output = io.StringIO()
        with patch.object(narrator_mlx, "research_run", side_effect=ImportError("test missing dependency")), redirect_stderr(output):
            self.assertEqual(narrator_mlx.main(args), 1)
        self.assertIn("Traceback", output.getvalue())
        self.assertIn("ImportError: test missing dependency", output.getvalue())

    def test_encode_audio_pcm16(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("NumPy is not installed in the CPU test environment")
        raw = narrator_mlx.encode_audio(np.array([-2.0, -0.5, 0.0, 0.5, 2.0], dtype=np.float32))
        with wave.open(io.BytesIO(raw), "rb") as stream:
            self.assertEqual((stream.getnchannels(), stream.getsampwidth(), stream.getframerate()), (1, 2, 24000))
            self.assertEqual(stream.readframes(5), b"\x00\x80\x00\xc0\x00\x00\x00\x40\xff\x7f")
        with self.assertRaises(SynthesisError):
            narrator_mlx.encode_audio(np.array([np.nan]))


    def test_mlx_performance_report_is_separate_from_checkpoint(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            result = {"job_id": "a" * 64, "generated_segments": 8, "completed_segments": 16,
                      "mlx_performance": {key: 1.0 for key in narrator.MLX_PERFORMANCE_KEYS}}
            narrator.save_mlx_performance(directory, result, 12.0)
            files = list(directory.iterdir())
            self.assertEqual(len(files), 1)
            report = json.loads(files[0].read_text())
            self.assertEqual((report["first_segment"], report["completed_segments"]), (8, 16))
            self.assertEqual(report["subprocess_s"], 12.0)
            result["mlx_performance"]["model_load_s"] = float("nan")
            result["completed_segments"] = 24
            narrator.save_mlx_performance(directory, result, 12.0)
            self.assertEqual(len(list(directory.iterdir())), 1)
            result["mlx_performance"]["model_load_s"] = 1.0
            with patch.object(narrator, "atomic_bytes", side_effect=OSError("diagnostic write failed")):
                narrator.save_mlx_performance(directory, result, 12.0)
            self.assertEqual(len(list(directory.iterdir())), 1)
