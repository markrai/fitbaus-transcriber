import importlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch


class PackageBoundaryTests(unittest.TestCase):
    def test_optional_packages_import_without_gpu_or_workbench(self):
        root = Path(__file__).resolve().parents[1]
        script = """
import importlib
import json
import sys
for name in ('companions', 'epub_inventory', 'epub_alignment', 'epub_assets',
             'epub_timing', 'epub_enrichment', 'epub_delivery', 'epub_vector'):
    importlib.import_module('transcriber.enrichment.' + name)
from transcriber.backends.cuda import GpuEngine
engine = GpuEngine('auto')
assert engine.language is None and engine.model is None
assert not any(name in sys.modules for name in
               ('numpy', 'ctranslate2', 'faster_whisper', 'huggingface_hub',
                'PIL', 'heavy', 'stem', 'shared_checkout'))
print(json.dumps({'isolated': True}))
"""
        result = subprocess.run([sys.executable, "-S", "-c", script], cwd=root,
                                capture_output=True, text=True, check=True, timeout=20)
        self.assertEqual(json.loads(result.stdout), {"isolated": True})

    def test_cuda_is_lazy_and_has_no_cpu_fallback(self):
        from transcriber.backends.cuda import GpuEngine
        fake = {"numpy": MagicMock(),
                "ctranslate2": SimpleNamespace(get_cuda_device_count=lambda: 0),
                "faster_whisper": SimpleNamespace(WhisperModel=MagicMock()),
                "huggingface_hub": SimpleNamespace(snapshot_download=MagicMock())}
        with patch.dict(sys.modules, fake):
            engine = GpuEngine("auto")
            self.assertIsNone(engine.model)
            with self.assertRaisesRegex(RuntimeError, "CUDA FP16 unavailable"):
                engine.transcribe(b"\x00\x00", 0, 1)
            fake["huggingface_hub"].snapshot_download.assert_not_called()
            fake["faster_whisper"].WhisperModel.assert_not_called()

    def test_cuda_retains_model_revision_and_inference_arguments(self):
        from transcriber.backends import cuda
        model = MagicMock()
        segments = [object()]
        model.transcribe.return_value = (segments, None)
        numpy = MagicMock()
        audio = numpy.frombuffer.return_value.astype.return_value.__truediv__.return_value
        load = MagicMock(return_value=model)
        download = MagicMock(return_value="local-model")
        fake = {"numpy": numpy,
                "ctranslate2": SimpleNamespace(get_cuda_device_count=lambda: 1,
                                                get_supported_compute_types=lambda device: {"float16"}),
                "faster_whisper": SimpleNamespace(WhisperModel=load),
                "huggingface_hub": SimpleNamespace(snapshot_download=download)}
        with patch.dict(sys.modules, fake), patch.object(cuda, "normalize_segments", return_value=()) as normalize:
            engine = cuda.GpuEngine("en")
            self.assertEqual(engine.transcribe(b"\x00" * 32, 100, 101), ())
            self.assertEqual(engine.transcribe(b"\x00" * 32, 101, 102), ())
        self.assertEqual(cuda.REVISION, "edaa852ec7e145841d8ffdb056a99866b5f0a478")
        self.assertEqual(cuda.PROFILE_PREFIX,
                         "faster-whisper-1.2.1-large-v3-fp16-" + cuda.REVISION + "-beam5-segments-v1:")
        download.assert_called_once_with("Systran/faster-whisper-large-v3", revision=cuda.REVISION,
                                         allow_patterns=["config.json", "model.bin", "tokenizer.json",
                                                         "vocabulary.json", "preprocessor_config.json"])
        load.assert_called_once_with("local-model", device="cuda", compute_type="float16",
                                     num_workers=1, local_files_only=True)
        self.assertEqual(model.transcribe.call_count, 2)
        model.transcribe.assert_called_with(audio, language="en", task="transcribe", beam_size=5,
                                            temperature=0.0, condition_on_previous_text=False, vad_filter=True)
        normalize.assert_called_with(segments, 101, 102, audio_duration_ms=1)

    def test_canonical_delivery_cli_requires_explicit_work_root(self):
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        from transcriber.enrichment import epub_delivery
        with patch.object(epub_delivery, "prepare_delivery", return_value={"ok": True}) as prepare:
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                epub_delivery.main(["a" * 64])
            self.assertEqual(error.exception.code, 2)
            prepare.assert_not_called()
            with redirect_stdout(StringIO()):
                self.assertEqual(epub_delivery.main(["a" * 64, "--work-dir", "fixture-work"]), 0)
            prepare.assert_called_once_with(Path("fixture-work"), "a" * 64)

    def test_workbench_import_and_static_assets_without_optional_dependencies(self):
        root = Path(__file__).resolve().parents[1]
        script = """
import sys
from transcriber.workbench.server import load_static_assets
assets = load_static_assets()
assert set(assets) == {'/', '/app.js', '/style.css', '/review', '/review.js',
                       '/narrator', '/narrator.js', '/workbench.js', '/narrator-index.mjs'}
assert all(raw for _, raw in assets.values())
assert not any(name in sys.modules for name in
               ('numpy', 'ctranslate2', 'faster_whisper', 'huggingface_hub',
                'PIL', 'heavy', 'stem', 'shared_checkout', 'torch', 'transcriber.narrator_breeze',
                'transcriber.narrator_cuda_job', 'transcriber.narrator_cuda_generation',
                'transcriber.narrator_cuda_verifier', 'transcriber.narrator_cuda_execution',
                'transcriber.narrator_cuda_completion', 'transcriber.narrator_cuda_mastering',
                'transcriber.narrator_cuda_workbench'))
"""
        subprocess.run([sys.executable, "-S", "-c", script], cwd=root,
                       capture_output=True, text=True, check=True, timeout=20)

    def test_canonical_workbench_requires_explicit_work_directory(self):
        from transcriber.workbench import server
        from contextlib import redirect_stderr
        from io import StringIO
        with patch.object(server, "require_ffmpeg") as ffmpeg, redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
            server.main(["--abs-url", "https://example.test", "--ssh-host", "fixture",
                         "--remote-dir", "/fixture"], default_work_dir=None)
        self.assertEqual(error.exception.code, 2)
        ffmpeg.assert_not_called()
