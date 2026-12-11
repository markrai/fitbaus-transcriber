import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from transcriber import narrator_mlx_quantize as experiment


class Linear:
    def __init__(self, shape):
        self.weight = SimpleNamespace(shape=shape)


class MlxQuantizeTests(unittest.TestCase):
    def test_only_group_aligned_linear_weights_are_eligible(self):
        self.assertTrue(experiment.eligible_linear(Linear((128, 64)), Linear))
        self.assertFalse(experiment.eligible_linear(Linear((128, 63)), Linear))
        self.assertFalse(experiment.eligible_linear(Linear((2, 128, 64)), Linear))
        self.assertFalse(experiment.eligible_linear(SimpleNamespace(weight=Linear((64, 64)).weight), Linear))

    def test_quantization_targets_only_transformer_blocks(self):
        blocks = [object(), object()]
        untouched = object()
        model = SimpleNamespace(backbone_model=SimpleNamespace(layers=[blocks[0]], embed_tokens=untouched),
                                depth_decoder=SimpleNamespace(model=SimpleNamespace(layers=[blocks[1]])),
                                audio_tokenizer=untouched)
        calls = []
        requested_bits = 8
        class Block:
            def parameters(self):
                return {}
        for group in (model.backbone_model, model.depth_decoder.model):
            group.layers = [Block()]
        def quantize(block, **kwargs):
            calls.append(block)
            self.assertEqual(kwargs["bits"], requested_bits)
            self.assertEqual(kwargs["group_size"], 64)
            self.assertTrue(kwargs["class_predicate"]("linear", Linear((64, 64))))
        nn = SimpleNamespace(Linear=Linear, quantize=quantize)
        mx = SimpleNamespace(eval=lambda *args: None, clear_cache=lambda: None)
        result = experiment.quantize_transformers(model, nn, mx)
        self.assertEqual(calls, [model.backbone_model.layers[0], model.depth_decoder.model.layers[0]])
        self.assertEqual(result, {"backbone": ["0.linear"], "depth_decoder": ["0.linear"]})
        self.assertIs(model.audio_tokenizer, untouched)
        self.assertIs(model.backbone_model.embed_tokens, untouched)
        calls.clear()
        requested_bits = 4
        self.assertEqual(experiment.quantize_transformers(model, nn, mx, 4), result)
        self.assertEqual(calls, [model.backbone_model.layers[0], model.depth_decoder.model.layers[0]])
        with self.assertRaises(ValueError):
            experiment.quantize_transformers(model, nn, mx, 3)

    def test_comparison_accounts_for_changed_audio_duration(self):
        baseline = {"index": 3, "render_s": 100, "audio_seconds": 50,
                    "audio_realtime_factor": 0.5, "peak_mlx_bytes": 1000}
        candidate = {"index": 3, "render_s": 50, "audio_seconds": 40,
                     "audio_realtime_factor": 0.8, "peak_mlx_bytes": 700}
        report = experiment.compare(baseline, candidate)
        self.assertEqual(report["wall_speedup"], 2.0)
        self.assertEqual(report["audio_throughput_speedup"], 1.6)
        self.assertEqual(report["duration_ratio"], 0.8)
        self.assertEqual(report["peak_mlx_bytes_q8"], 700)
        q4 = experiment.compare(baseline, candidate, 4)
        self.assertEqual(q4["peak_mlx_bytes_q4"], 700)
        self.assertNotIn("peak_mlx_bytes_q8", q4)
        self.assertEqual(q4["wall_speedup"], 2.0)

    def test_supervisor_forwards_selected_bits_and_defaults_to_q8(self):
        for extra, expected in (([], "8"), (["--bits", "4"], "4")):
            with patch.object(experiment.gpu_ownership, "supervise", return_value=0) as supervise:
                self.assertEqual(experiment.main(["--job", "job", "--indices", "3", "--output", "/tmp/experiment", *extra]), 0)
                command = supervise.call_args.args[1]
                self.assertEqual(command[command.index("--bits") + 1], expected)
                self.assertIn("--worker", command)

    def test_experiment_output_is_new_and_outside_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = root / "workspace"
            workspace.mkdir()
            with self.assertRaises(ValueError):
                experiment.private_output(workspace / "unsafe", workspace)
            output = experiment.private_output(root / "experiment", workspace)
            self.assertTrue(output.is_dir())
            with self.assertRaises(FileExistsError):
                experiment.private_output(output, workspace)


if __name__ == "__main__":
    unittest.main()
