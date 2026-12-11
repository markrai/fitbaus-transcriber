# N4B: Mixed Q4 Breeze experiment

Q8 is the accepted experimental fallback, pinned at commit `c67e960ecf50f1ce5bd1837041343ab62f500a6d` on `checkpoint/mlx-q8-n4a`. Do not change that checkpoint or its private output. Q4 is not a production default.

With the Workbench stopped and GPU reservation released, use the same original BF16 model and Python environment in a separate worktree:

```sh
python -m transcriber.narrator_mlx_quantize --bits 4 --job <job identity> --indices 3 5 23 --output "$HOME/fitbaus-private/mlx-n4b-q4"
```

The output directory must be new. Q4 uses the same affine group size 64 and same eligible transformer linear layers as Q8, with only the weight bit width changed. The model is loaded fresh from BF16, not requantized from Q8. Existing invocations without --bits retain the Q8 default, report schema and filenames. The experiment checks the original model, runtime, B1 and retained checkpoints, replays BF16 for matched timings, and fails on BF16 waveform mismatch. It writes separate Q4 and BF16 WAVs and atomically persists each sample. The production adapter, CUDA backend and existing jobs are unchanged.

Compare the Q4 report against the fresh matched BF16 baseline and the previous Q8 report. Check that the same indices, original model/runtime/plan/reference identities and quantized layer paths match. Compare wall time, audio-normalized throughput, peak and steady MLX memory, audio duration, and listening quality against both prior Q8 and BF16. Cross-run comparison is subject to thermal/cache/order effects. Quantization time is separate from render time. Neither a changed WAV hash nor a similar audio duration establishes text fidelity.

Proposed decision gate: prefer Q4 only if it provides a worthwhile performance or memory benefit over Q8 without meaningful degradation in voice identity, pronunciation, pacing, or text fidelity. Otherwise retain Q8. Neither candidate has completed full-book, recovery or production isolation qualification.
