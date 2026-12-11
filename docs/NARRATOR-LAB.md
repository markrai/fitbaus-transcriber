# N4D.2: narrator lab experiments

`transcriber.narrator_lab` is an isolated research harness for controlled presentation, segmentation, seed, sampling and verification experiments on Apple Silicon. It never changes production settings, checkpoints, the adapter source or the B1 voice: it loads the same BF16 checkpoint, optionally quantizes the same transformer scope as N4C, checks model, adapter and reference identity against an existing research job, and writes only to a new private output directory outside the checkout and Narrator workspace. Run it from a separate worktree so the production checkout stays on `main`.

A specification (`fitbaus.narrator-lab-spec/v1`) names one precision, the plan segment indices and up to 24 uniquely named variants. Each variant records:

- `segmentation`: `whole`; `balanced` (`limit`, `boundary` `sentence` or `entries`): the fewest lossless pieces under the limit with the most even lengths; `entries` (`group`): catalogue entries grouped evenly; `auto` (`group`): grouped entries when the fixture-specific catalogue structure is detected, otherwise whole.
- `presentation`: `raw` (the renderer's existing strip) or `pause-v1` (whitespace runs containing a newline become `. `, or a space after existing punctuation, plus a terminal period; every other character is preserved and each edit is recorded against source offsets).
- `seed` and optional `generation` overrides (`temperature`, `top_k`, `top_p`, `repetition_penalty`, `max_tokens`).
- optional `guard`: duration ratio bounds (`max_duration_ratio`, optional `min_duration_ratio`) against an expected spoken length, with explicit `retry_seeds`. Every attempt is retained. When the budget is exhausted the lab keeps the closest attempt for analysis and counts a guard failure; a production policy must fail closed instead.

`replay_controls` maps `variant/index` to an expected joined-audio hash; a mismatch aborts the run, proving the default path reproduces retained evidence.

    python -m transcriber.narrator_lab render --job <job> --spec <spec.json> --output <new-private-directory> [--plan-dir <reviewed-holdout>]
    python -m transcriber.narrator_lab score --plan <sealed-plan> --experiment <published-experiment> --output <new-report-directory> --pieces
    python -m transcriber.narrator_lab verify --plan <sealed-plan> --experiment <local-experiment> --engine mlx-whisper|faster-whisper-cpu --model <model> --output <new-directory>

`--plan-dir` renders a reviewed external plan (`plan.json`, `source.json`, `review.json`, verified together) while identities are still checked against the job. `score` keeps the primary protocol unchanged (whole recording against the original source, existing normalization and Whisper settings) and adds supplementary `spoken-equivalence-v1` scoring (page-number readings such as `3-16` or `three sixteen` for 316, `thee` for the, `œ` as oe) and, with `--pieces`, per-piece ASR. `verify` transcribes every retained attempt with a local recognizer in a separate environment and records the `name-equivalence-v1` verdict (only explicitly listed proper-name spellings are tolerated), latency and peak RSS. Use it to simulate verify-and-retry policies offline.

Render holds the narrator GPU reservation, score the heavy reservation. No lab result qualifies a configuration for production; listening review and owner approval remain required.
