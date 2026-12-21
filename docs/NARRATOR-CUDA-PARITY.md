# CUDA Narrator parity: Phase 1 baseline

## Scope

Bring TITAN's existing WSL2 Breeze TTS 2 BF16 route to feature parity with BOBBY's `mlx-bf16-spoken-v4-r1` / sentence-chunks-v2 route. This is a port, not model selection or acoustic research. The reference voice, source presentation, segmentation, risk-v3 decisions, retry bounds, literary repair and mastering policy remain fixed. The target policy remains research-only; parity does not establish production acceptance or change the model license.

Phase 1 is read-only. No product route, checkpoint, dependency, registered policy, MLX contract or delivery behavior changes. No model download, model loading, synthesis, FFmpeg, remote publication or credential use is necessary. Do not start while TITAN has an active GPU workload: even capability queries can initialize a CUDA context. Do not clear a reservation or stop an existing job.

## Inventory on TITAN

Use the existing isolated Breeze WSL2 environment and the exact existing private narrator configuration. Do not substitute the Heavy Transcriber Whisper environment. Use an isolated checkout of the reviewed commit; do not update the production checkout or modify the pinned upstream Breeze checkout. Resolve the paths from the existing private Windows Narrator config, not from invented defaults. Run with the configured WSL Python, from the isolated FitBaus checkout:

```sh
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 /path/to/existing/breeze/python -B -m transcriber.narrator_cuda_baseline \
  --breeze-checkout /private/existing/breeze-checkout \
  --model /private/existing/model \
  --model-sha256 EXISTING_OPERATOR_BOUND_SHA256 \
  --profile /private/existing/B1-profile.json \
  --reference-audio /private/existing/B1.wav \
  --reference-text /private/existing/B1.txt > /private/evidence/cuda-phase1-inventory.json
```

A successful inventory verifies the existing model content binding, clean pinned inference checkout, B1 profile and native BF16 capability of the actual selected NVIDIA device. It records the policy identity and target generation settings, legacy adapter settings, runtime/package versions, and unresolved mapping items. It is not proof of weight revision or actual generation behavior. The CLI does not write to the checkpoint store, start a verifier or include private paths/reference text in its JSON. Use the original configured hash, never silently rebind changed assets. If anything fails, report the blocker rather than updating the environment.

## Mapping review (no inference)

Inspect the pinned upstream `breeze_infer.runtime`, `breeze_infer.templates`, and `models.fast_streaming` implementation, and the existing FitBaus CUDA and MLX adapters. Record the actual upstream source file/symbol and value for each row. Do not infer a default merely because an option has a similar name. Classify each as DIRECT, ADAPTER_REQUIRED or BLOCKED, with a short reason.

| Target | Existing CUDA evidence / question |
| --- | --- |
| Same B1 reference | Compare reference audio/text/profile digests with retained BOBBY qualification evidence. Model byte hashes are format-specific. |
| BF16, eager, no compilation or quantization | Legacy adapter requests eager and disables fast stages; confirm effective dtype and supported native hardware from source/runtime. |
| Temperature 0.9, top_k 50, top_p 1.0 for both classes | Legacy adapter does not explicitly bind all sampler parameters. Identify the real backbone and depth sampler settings and any non-equivalence. |
| Guidance 1.0, repetition penalty 1.1 | Existing explicit CUDA values match nominal target. Confirm application semantics. |
| Derived seed, bounded attempts and rounds | Legacy CUDA uses fixed seed 7; map route-specific seed into both global and runtime generators. |
| Max 1,500 generated tokens, 2,048 total positions | Existing legacy budget uses longest conditional/negative prompt, subtracts one position. Confirm token observer and termination semantics; report adapter change required if needed. |
| 24 kHz mono PCM16, bounded codec decoding | Inspect CUDA chunk/context/finalization; do not assume the MLX decoder patch maps directly. |
| Sentence-chunks-v2, spoken-v4, risk-v3 | Shared policy logic exists; identify platform-specific admission, schema and runner boundaries. No changes in Phase 1. |
| Whisper Large-v3 Turbo | Inventory any existing local compatible checkpoint and verifier environment separately (package/version and checkpoint hash). Existing Large-v3 transcription weights are not Turbo. Do not download or select a different model. Same model family/options do not guarantee identical transcripts. |
| Exclusive GPU residency | Inspect existing Windows/WSL ownership and CUDA renderer lifetime. Phase 2/3 must bind cleanup and verifier scheduling; no contention experiment now. |
| Versioned checkpoint identity | Identify MLX-bound policy, contract, provenance and regeneration gates. New CUDA identities must be distinct. Do not alter existing contract-bound symbols or resume MLX checkpoints on CUDA. |

## Phase 1 exit

Produce one concise private report and the inventory JSON, with hashes, exact FitBaus and upstream commits, mapping table and concrete blockers. Record whether the existing GPU runtime is usable and whether the target mapping is understood. Use retained evidence if available; no full-book runs, new audio, model comparisons, quantization trials or listening exercise. Missing physical evidence is not a failure to be concealed.

Verdicts:

- **CUDA_P1_BASELINE_READY:** inventory passed, B1 binding matches, every mapping row has source evidence and a concrete implementation path; any verifier acquisition or runtime gap is explicitly scoped for the next phase.
- **CUDA_P1_BASELINE_BLOCKED:** missing or mismatched assets, native BF16 unavailable, unknown essential generation semantics, or missing evidence that prevents a bounded adapter design.

The baseline is not feature parity and is not qualification of CUDA synthesis. Later phases implement a separately identified CUDA adapter and contract, share the existing policy/verification/repair behavior, use a small frozen regression set and one short end-to-end fixture, then enable the Workbench route only after passing. Preserve BOBBY and legacy TITAN jobs byte-for-byte. No production deployment in Phase 1.
