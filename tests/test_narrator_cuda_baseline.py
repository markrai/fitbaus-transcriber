import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from transcriber import narrator_cuda_baseline as baseline, narrator_policy
from transcriber.narrator_synthesis import SynthesisError


class CudaBaselineTests(unittest.TestCase):
    def test_mapping_uses_registered_policy_without_mutating_it(self):
        before = narrator_policy.policy_identity(narrator_policy.registered(baseline.TARGET))
        mapping = baseline.target_mapping()
        self.assertEqual(mapping["target_policy_sha256"], before)
        self.assertEqual(mapping["target_max_positions"], 2048)
        self.assertEqual(mapping["target"]["generation"]["prose"]["temperature"], 0.9)
        self.assertEqual(mapping["target"]["verification"]["name"], "risk-v3")
        self.assertEqual(mapping["legacy_cuda_settings"]["seed"], 7)
        mapping["target"]["generation"]["prose"]["temperature"] = 0
        self.assertEqual(narrator_policy.policy_identity(narrator_policy.registered(baseline.TARGET)), before)

    def test_probe_rejects_cpu_and_emulated_bf16(self):
        torch = Mock()
        torch.version.cuda = "12.8"
        with patch.object(baseline.sys, "platform", "linux"), patch.dict("sys.modules", {"torch": torch}):
            torch.cuda.is_available.return_value = False
            with self.assertRaisesRegex(SynthesisError, "CUDA is unavailable"):
                baseline.probe_cuda()
            torch.cuda.is_available.return_value = True
            torch.cuda.is_bf16_supported.return_value = False
            with self.assertRaisesRegex(SynthesisError, "Native CUDA BF16"):
                baseline.probe_cuda()
            torch.cuda.is_bf16_supported.assert_called_once_with(including_emulation=False)

    def test_probe_records_actual_device_without_loading_model(self):
        torch = Mock()
        torch.version.cuda = "12.8"
        torch.__version__ = "2.8"
        torch.cuda.is_available.return_value = True
        torch.cuda.is_bf16_supported.return_value = True
        torch.cuda.current_device.return_value = 1
        torch.cuda.get_device_properties.return_value = SimpleNamespace(total_memory=16 << 30)
        torch.cuda.get_device_name.return_value = "fixture GPU"
        torch.cuda.get_device_capability.return_value = (8, 9)
        with patch.object(baseline.sys, "platform", "linux"), patch.dict("sys.modules", {"torch": torch}), \
                patch.object(baseline, "package_versions", return_value={"torch": "2.8"}):
            report = baseline.probe_cuda()
        self.assertTrue(report["native_bf16"])
        self.assertEqual(report["total_vram_bytes"], 16 << 30)
        self.assertEqual(report["compute_capability"], [8, 9])
        torch.cuda.get_device_properties.assert_called_once_with(1)
        torch.load.assert_not_called()

    def test_baseline_binds_assets_and_never_claims_qualification(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "breeze_infer").mkdir()
            (root / "breeze_infer" / "runtime.py").write_text("fixture", encoding="utf-8")
            args = SimpleNamespace(breeze_checkout=root, model=root, model_sha256="a" * 64,
                                   profile=root, reference_audio=root, reference_text=root)
            reference = {"reference_audio_sha256": "b" * 64, "reference_text_sha256": "c" * 64,
                         "reference_frames": 24000}
            with patch.object(baseline.narrator_breeze, "verify_checkout", return_value=root), \
                    patch.object(baseline.narrator_breeze, "model_identity", return_value="a" * 64), \
                    patch.object(baseline, "verify_reference", return_value=reference), \
                    patch.object(baseline, "probe_cuda", return_value={"native_bf16": True}):
                report = baseline.baseline(args)
                args.model_sha256 = "d" * 64
                with self.assertRaisesRegex(SynthesisError, "model identity"):
                    baseline.baseline(args)
            self.assertEqual(report["status"], "inventory_complete_mapping_unverified")
            self.assertFalse(report["synthesis_qualified"])
            self.assertFalse(report["physical_generation_tested"])
            self.assertFalse(report["model_revision_attested"])
            self.assertNotIn(str(root), json.dumps(report))

    def test_cli_failure_does_not_publish_partial_inventory(self):
        argv = []
        for name in ("breeze-checkout", "model", "profile", "reference-audio", "reference-text"):
            argv.extend(["--" + name, "/private/fixture"])
        argv.extend(["--model-sha256", "invalid"])
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(baseline.main(argv), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("operator-bound", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
