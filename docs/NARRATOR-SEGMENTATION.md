# N4D.1: catalogue segmentation experiment

Use the exact catalogue segment from the retained Clockmaker fixture, not edited source. S0 is the original span; S1/S2 use maximum 400/200 characters with paragraph or sentence preference; S3 uses isolated page-number boundaries and requires two/three blocks for the initial partial entry and three for subsequent entries. This is a deliberately narrow fixture-specific policy, not a general catalogue classifier. Exact offsets and hashes are preserved; synthesis applies the same outer whitespace stripping and fixed seed as the current renderer.

Run each precision (bf16, q8, b4d8, b8d4) separately on Bobby with the corresponding completed N4C experiment as baseline; use the Q8 experiment for BF16. S0 must reproduce the prior WAV exactly or the run stops. Each run loads fresh BF16 weights and optionally quantizes the same transformer scope; no requantization, production checkpoints, settings or model files change. Stop Workbench, verify GPU availability, use a new local output directory and copy completed evidence to private shared storage.

    python -m transcriber.narrator_segmentation render --job <job> --index 4 --precision b8d4 --baseline-experiment <local-n4c-b8d4> --output <new-local-directory>

On TITAN use the existing offline CUDA ASR runtime and exact sealed plan:

    python -m transcriber.narrator_segmentation score --plan <sealed-plan> --experiment <shared-n4d-output> --output <new-report-directory>

The score command reconstructs and verifies each joined WAV from its original pieces, and transcribes each whole strategy recording against the same original source, not the individual pieces. Joined audio uses exact PCM concatenation without added silence or mastering, bounded to four minutes. Compare WER/CER, edit types, final words, actual narration, total render time, peak MLX allocation and audible joins. Raw per-piece and joined WAVs remain available. No ASR score automatically qualifies a candidate. S0 replay parity is strict; investigate divergence rather than treating a failed run as evidence. A fixture-specific improvement is not yet general prose or full-book qualification. Model load/quantize timings are separate from per-strategy render timings.
