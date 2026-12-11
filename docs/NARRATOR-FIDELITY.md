# N4C: independent narrator fidelity review

Keep active MLX/CUDA generation, model files, checkpoints and GPU locks local. Copy completed experiment evidence to the private shared qualification repository, with separate fixtures, experiments and reports. Never edit the original experiment report or WAV files.

On Bobby, export the exact retained plan.json identified by the experiment report's plan_sha256. The plan lives under the configured Narrator work_dir, inputs/<plan_sha256>/plan.json. Keep it next to the test EPUB in fixtures. A human checklist is useful but does not replace the sealed text actually passed to synthesis.

On TITAN, stop other FitBaus GPU workloads and use the existing native CUDA faster-whisper Python runtime. The offline evaluator accepts the shared plan, a completed experiment directory and a new report directory. Default model is the locally cached large-v3; --model can point to an existing local CTranslate2 large-v3 model directory. No network download or CPU fallback is attempted.

    python -m transcriber.narrator_fidelity --plan <plan.json> --experiment <experiment-directory> --output <new-report-directory>

The tool uses the existing GPU reservation, checks plan and report identities, requires exact BF16 replay evidence, verifies every WAV hash, and stages each WAV locally for ASR. Reports retain source, raw ASR transcript, timestamped ASR segments, word substitutions/deletions/insertions, WER/CER and last-eight-word exact comparison. Both modes are scored against the same plan. Each completed pair is persisted; a failed or interrupted report is not a successful run. Use a new report directory to retry.

ASR is a diagnostic, not an oracle. Names, numbers, abbreviations and punctuation may cause false positives. Normalization is deliberately conservative; numeric words are not equated with digits. An insertion is not necessarily a repeated word, an exact ending is not proof of full completeness, and low WER does not guarantee correct speech. Listen to discrepancies in both modes and adjudicate against the source before promotion. Compare the matched candidate and baseline, not unrelated books. Record model location/version and retain the original evidence; the model name and package versions alone do not cryptographically establish the exact ASR weights.

No production inference behavior or default precision is changed. A completed report remains review_required, not a production qualification.

If audio decoding fails with `open() got an unexpected keyword argument 'metadata_errors'`, faster-whisper 1.2.1 is incompatible with PyAV 19 or later. The CPU and heavy requirements constrain PyAV to `>=11,<19`. Repair an existing affected CUDA environment with its own Python executable and `-m pip install "av>=11,<19"`, then run `-m pip check`. Do not change the separate MLX runtime. Preserve any failed report and use a new output directory when retrying. The fidelity report records the installed PyAV version alongside the ASR packages.
