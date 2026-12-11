# N4C: Hybrid precision qualification

The uniform Q4 experiment showed an approximately 0.41 duration ratio on one catalogue segment, and acoustic comparison suggested premature termination. It is fidelity-blocked, not a production candidate. Q8 remains the accepted experimental fallback. Test two independent hybrids: B8D4 (8-bit backbone, 4-bit depth decoder), followed by B4D8. Neither assumes a particular component caused the defect.

Use a completed, small BF16 narration job with measured timing reports and retained checkpoints. Stop the Workbench and verify GPU release. Each run reloads the original BF16 model, validates baseline identity and exact replay parity, and converts only the same aligned transformer linear layers with affine group size 64. Existing uniform Q8/Q4 invocations retain their report schema. Hybrid outputs use distinct names and per-stack precision fields.

```sh
python -m transcriber.narrator_mlx_quantize --job <fixture job identity> --all-segments --bits 8 --depth-bits 4 --output "$HOME/fitbaus-private/mlx-n4c-b8d4"
python -m transcriber.narrator_mlx_quantize --job <fixture job identity> --all-segments --bits 4 --depth-bits 8 --output "$HOME/fitbaus-private/mlx-n4c-b4d8"
```

Run sequentially, never concurrently. Each output directory must be new. Whole-fixture mode supports at most sixteen segments and requires measured evidence for every index; otherwise use explicit --indices (one to three per run). Both runs repeat the BF16 timing baseline. Keep the original Q8 experiment and audio untouched. To compare the new fixture to Q8 directly, repeat the same fixture with --bits 8 and a third distinct output directory. Different source jobs cannot establish a paired speedup against Q8.

Hybrid comparisons flag duration ratios outside 0.8 to 1.2 for additional review. This is a diagnostic heuristic, not a text-fidelity test. Compare actual words and final entries for every segment, including catalogue material, and listen for voice and pronunciation differences. A short recording, missed ending, repeated text or other fidelity issue blocks promotion even when throughput improves. Full-book/recovery and platform-specific production integration remain separate gates. No production defaults, CUDA settings, model files or checkpoint identities change.
