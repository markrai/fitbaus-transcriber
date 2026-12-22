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


## CP.2: isolated CUDA generation adapter

The repository-side implementation is `transcriber.narrator_cuda_generation`. It is a research-only, single-passage probe, not a registered Narrator job policy. Neither existing adapter nor MLX policy registry is modified. It accepts already prepared spoken text: the subsequent pipeline integration must call the shared presentation/layout functions, not treat this probe as a source planner.

Source mapping reviewed against [pinned Breeze inference commit](https://github.com/breezeblue-ai/breeze-tts/tree/a43d19e718b322e1cb3b2aa66f6d37d7945f4b21):

| Item | Pinned source evidence and CP.2 behavior |
| --- | --- |
| BF16/eager | breeze_infer/runtime.py load_runtime loads BF16 and eager attention. Probe requires native BF16 on the resolved device, disables all fast stages, and checks the streaming runtime dtype/device. |
| Sampling | update_generation_config_for_breeze sets both configurations; models/fast_streaming.py _sampling_params applies explicit overrides to both backbone and depth. Set 0.9 / 50 / 1.0 and sampling enabled for both classes. |
| Guidance and repetition | iter_audio_chunks and _build_branch_batch select the CFG branch; repetition penalty applies to the backbone sampling history, not depth. Bind guidance 1.0 and repetition penalty 1.1; cross-backend numerical equivalence is not claimed. |
| Seeds | set_all_seeds resets Python, NumPy and Torch; iter_audio_chunks resets Torch again after lazy setup. Both receive the existing shared policy's derived attempt seed. |
| Context | iter_audio_chunks enforces max_new_tokens and prefill_len + step_idx < max_seq_len - 1. Reuse legacy prompt-width budget and reject at its limit in the token observer, even if audio has not yet been emitted. Require a nonempty valid WAV. This is conservative, not a direct EOS attestation. |
| Codec | FastBreezeStreamingRuntime uses two-frame chunks on the eager path and its own streaming state; _codec creates a single active request and iter_audio_chunks closes it in finally. This is deliberately distinct from the MLX 300-frame/25-frame-left-context decoder. No MLX patch is transplanted; check duration, tail completeness and decoder behavior physically. |
| Ownership | The CLI uses existing GPU supervisor and worker-token validation, then exits after one passage. No verifier is launched. |
| Identity | Separate probe schema and content identity bind model, B1 profile, target policy, attempt settings, runtime and adapter/helper source. No MLX or legacy job resume, no checkpoint migration, no Workbench or delivery registration. |

### Physical qualification on TITAN

Complete the Phase 1 inventory first. Use the original operator-bound model digest and the B1 profile digest from retained BOBBY evidence, not a newly chosen reference. Use an isolated checkout of the reviewed CP.2 commit and the existing WSL Breeze Python. Freeze a short previously prepared spoken passage and its content class before inference. The output directory must not exist.

```sh
/path/to/existing/breeze/python -B -m transcriber.narrator_cuda_generation \
  --breeze-checkout /private/existing/breeze-checkout \
  --model /private/existing/model \
  --model-sha256 EXISTING_OPERATOR_BOUND_SHA256 \
  --profile /private/existing/B1-profile.json \
  --reference-audio /private/existing/B1.wav \
  --reference-text /private/existing/B1.txt \
  --reference-profile-sha256 RETAINED_BOBBY_PROFILE_SHA256 \
  --spoken-text /private/evidence/frozen-spoken.txt \
  --content-class prose --attempt 0 --accept-research-license \
  --output /private/evidence/cp2-attempt0
```

Use a new directory for every probe. A successful probe writes passage.wav and then receipt.json; a directory without a complete receipt is not evidence of success. Compare the receipt's hashes, PCM format, duration, token count and runtime settings. For a minimal repeatability check repeat attempt 0 once and run attempt 1 once on the same short passage; record exact byte equality or differences, timing, peak VRAM, and GPU reservation cleanup. Do not expand into a model or parameter sweep. Stop on a genuine mismatch. The probe does not verify the speech content, prove EOS in all upstream paths, qualify the codec equivalence or accept the audio for a book.

CP.2 code review and CI do not replace physical qualification. Remaining gates include B1 asset match, native GPU execution, codec tail/completeness, deterministic behavior, and the independent Turbo verifier identity. CP.3 must integrate the established shared presentation, verification, retry and recovery contracts under a distinct CUDA job identity. No production enablement or deployment.


## CP.3A: independent CUDA Turbo verification

The existing risk-v3 verdict and corroboration implementation is reused without changes. The CUDA probe uses a separate faster-whisper/CTranslate2 runtime, CUDA FP16 and an operator-bound local Whisper Large-v3 Turbo checkpoint. A Large-v3 checkpoint is not a substitute. The operator must establish the actual Turbo model family from the original model/conversion provenance before confirming it; a directory name or digest alone cannot prove the family. The probe does not independently attest it. Missing assets, incompatible packages or absent CUDA FP16 support are blockers; no downloads, CPU fallback or alternate verifier selection are performed.

Decode explicitly uses English, 16 kHz input, temperature zero, greedy beam size one, no preceding-text conditioning and no VAD. This binds the intended greedy decoding configuration, not numerical equivalence with MLX Whisper. Recognition differences can change risk-v3 dispositions even when the shared decision logic is identical.

After the CP.2 physical probe completes and releases its reservation, run in the existing separate verifier environment:

```sh
/path/to/existing/verifier/python -B -m transcriber.narrator_cuda_verifier \
  --generation /private/evidence/cp2-attempt0 \
  --spoken-text /private/evidence/frozen-spoken.txt \
  --verifier-model /private/existing/turbo-ct2 \
  --verifier-sha256 EXISTING_OPERATOR_BOUND_TURBO_DIRECTORY_SHA256 \
  --confirm-turbo-checkpoint \
  --output /private/evidence/cp3a-attempt0
```

The model digest uses the existing narrator_verifier.directory_digest algorithm. The CLI checks the CP.2 receipt's target route, audio and spoken-text hashes before loading the verifier and acquires the same exclusive GPU reservation. Primary and padded corroborating recognition run in one process; the reservation remains held until process exit. No Breeze renderer is started. A new verification.json stores the verdict, verifier identity, and source evidence hashes; the input receipt and audio remain unchanged. The private receipt includes transcripts. It is a local evidence artifact, not a signed attestation or a book checkpoint.

Use the same frozen passages as CP.2. Compare the primary and corroborated readings, dispositions, wall time, peak VRAM and reservation cleanup. The isolated passage uses silence rather than a preceding accepted piece; contextual cross-piece verification remains an integration gate.

### Remaining CP.3 integration

The existing MLX job policy and provenance explicitly encode MLX decoder/runtime settings. Passing the CUDA renderer into that job unchanged would mislabel the attempt, and modifying bound MLX symbols could invalidate saved BOBBY jobs. Introduce a distinct CUDA job/contract identity and truthful runtime metadata before wiring in shared presentation, context-aware verification, retry, relayout, checkpoint and recovery orchestration. Do not register CUDA as an MLX policy or write CUDA results to the existing production job store. The CP.3A probe makes no checkpoint, recovery or production acceptance claim.


## CP.3B: bounded CUDA policy job

The new `transcriber.narrator_cuda_job` runner connects the CP.2 generation worker to the CP.3A Turbo verifier. It accepts an exact reviewed source, review and sentence-chunks-v2 plan, with at most eight segments. It is not a Workbench route or a production audiobook job.

The runner reuses the existing layout, spoken-v4 presentation, content classification, retry seed/budget, edge-context, risk-v3 and WAV-join functions. The CUDA-specific orchestration follows the existing serial retry/relayout decisions: accept a passing take, stop a piece on a review disposition, retry rejected takes within the policy budget, relayout on over-cap when permitted, and continue to later segments even when one requires review. A renderer failure, including a CP.2 hard context/token-limit refusal, stops the research run rather than creating an unverified attempt or relaxing a limit. There are no human approvals, manual regeneration rounds, targeted repairs, mastering or publication in this bounded runner.

CUDA uses a distinct `fitbaus.narrator-cuda-policy-job/v1` identity in `cuda-parity-research/<job_id>`, not the MLX or legacy CUDA job store. The contract binds the exact reviewed plan, model, B1 profile, Turbo checkpoint, target policy digest, CUDA codec and verifier engine, both worker interpreter/package inventories and a conservative whole-source digest of Narrator modules and linguistic resources. This deliberately means even unrelated Narrator code edits may require a new research job. The MLX policy is the source of shared decision parameters only; no MLX runtime/decode claims are written into the CUDA job. Observed generation runtime and verifier identities must remain stable across attempts.

Each generation and contextual verification uses a separate supervised process in its configured existing Python environment. The parent orchestrator waits for each process to exit before launching the next; GPU ownership is released between them, so another workload may win the reservation and cause the next stage to refuse. No simultaneous renderer and verifier residency, no forced reservation takeover, no persistent model loading. Repeated model loading is intentionally conservative and not a throughput benchmark.

A generated passage is validated and moved from a temporary directory into its attempt directory before verification. An interrupted verifier can reuse the saved generation. A verification record binds the generation receipt, exact audio, preceding accepted context (or silence) and actual verifier identity. Segment markers bind the chosen attempts and joined audio digest; on restart completed markers are reconstructed from retained evidence and must match. Missing or changed completed evidence is refused rather than regenerated. Partial scratch directories from an abrupt interruption are not committed attempts. On Ctrl-C the orchestrator waits for the current stage to exit rather than killing it, because the stage's supervisor releases the GPU reservation only after its worker exits; a reservation left in the same system start cannot be recovered automatically. The store is local research evidence, not tamper-proof attestation. No accepted or reviewed result is promoted as production verified.

### Bounded qualification command

Use a small frozen reviewed fixture, not a full book. Finish the CP.1/2/3A physical gates, then run using the existing isolated environments and previously established digests:

```sh
/path/to/existing/breeze/python -B -m transcriber.narrator_cuda_job run \
  --source /private/evidence/source.json --review /private/evidence/review.json \
  --plan /private/evidence/plan.json --work-dir /private/evidence/cuda-job \
  --breeze-python /path/to/existing/breeze/python \
  --verifier-python /path/to/existing/verifier/python \
  --breeze-checkout /private/existing/breeze-checkout \
  --model /private/existing/model --model-sha256 EXISTING_OPERATOR_BOUND_SHA256 \
  --profile /private/existing/B1-profile.json \
  --reference-audio /private/existing/B1.wav --reference-text /private/existing/B1.txt \
  --reference-profile-sha256 RETAINED_BOBBY_PROFILE_SHA256 \
  --verifier-model /private/existing/turbo-ct2 \
  --verifier-sha256 EXISTING_OPERATOR_BOUND_TURBO_DIRECTORY_SHA256 \
  --accept-research-license --confirm-turbo-checkpoint
```

The first JSON line contains the job ID before execution. On an interrupted run, repeat with `--expected-job <original-job-id>` and the same inputs, runtime and source revision. Intermediate worker output is diagnostic; the final run summary is not a production acceptance record. Changing code, assets or environments requires a separate explicitly identified research job.

CP.4 must physically qualify the small fixture, both accepted/review outcomes, real retry and context behavior, interruption/replay and GPU reservation cleanup, and establish the remaining completion/recovery and performance requirements before any Workbench admission. No deployment or changes to BOBBY's contract.


## CP.5A: private durable CUDA execution

The CP.4 physical fixture passed on the pinned 05a2e00 checkout with the separately installed CTranslate2 FP16 Turbo verifier. The two independent runs agreed on every attempt disposition; retained WAV replay was byte-identical even though fresh CUDA waveform realizations were not. PR #276 fixes graceful stage shutdown when Ctrl-C reaches a slow GPU supervisor. The following execution runner reuses the same serial generation/verification workers and decision functions. No change to model, sampling, decoder, verifier, ownership or MLX implementation is intended. Cross-segment context and over-cap relayout still need physical exercise; CP.4 did not cover those paths. Do not resume the original research stores using a changed checkout.

The private entry point is `transcriber.narrator_cuda_execution`. It accepts a complete reviewed sentence-chunks-v2 plan up to the existing planner maximum (100,000 segments), not just the eight-segment research fixture. The default invocation processes at most 32 new segments; `--max-new` allows 1–512. This bounds new segments, not wall time or individual model loading time. The optional absolute `--stop-file` is checked before starting each new segment; an active segment can finish. Ctrl-C continues to use the merged supervisor-wait behavior. Completion of every segment does not mean all segments passed verification: terminal status is either `all_accepted` or `needs_review`. Neither status authorizes publication.

The distinct execution schema seals source manifest, review, plan, B1, model, verifier, target policy, worker environments, exact execution module dependency digests and retained-WAV authority. Under an operator-owned, canonical absolute private workspace outside the checkout, `cuda-narrator-execution/<plan_sha256>` contains the sealed inputs, job identity and stage/segment markers. There is one execution identity per plan in this workspace; mismatches refuse resume rather than opening another job silently. Restore the original checkout and environments for existing execution jobs if any bound source changes; no automatic migration. Adding an unrelated module does not change this execution dependency list. Research identities still bind the broader research module set.

Each invocation validates the reviewed plan and replays the completed contiguous prefix with no GPU work. It verifies the retained attempt evidence and reconstructs accepted context; it does not rewrite completed markers. This deliberately favors integrity over replay speed, which will need measurement on a larger fixture. Generation saved before an interrupted verification is reused. Missing completed evidence, changed input/identity and noncontiguous markers are errors. A missing last marker without later evidence is treated as an interrupted segment, not proof of completion. The storage check uses a conservative per-stage reservation and the existing 64 GiB retained-job limit, plus 64 MiB free-space headroom; actual usage is rescanned at invocation start. This is a job-local budget, not a global quota across workspaces or a guarantee against other processes consuming free disk space. Private workspace access and enough temporary-directory space remain operator responsibilities.

The same arguments as CP.3B run are used, except invoke `python -B -m transcriber.narrator_cuda_execution` without the `run` subcommand, with a **new** absolute private work directory. Add `--max-new 32` (or a smaller qualification batch). First JSON line is the job identity, subsequent progress lines begin `FITBAUS_CUDA_EXECUTION_PROGRESS`, and final JSON reports accepted, needs_review, processed, remaining and new_segments. Repeat with the same arguments and `--expected-job <original-id>`. Do not use a research directory or a legacy job directory as an execution store.

This is an execution foundation only: stage receipts remain the existing research-only receipts, `workbench_admitted` and `synthesis_qualified` remain false, and the explicit upstream research-license acknowledgement is retained. Manual regeneration/review completion, mastering, delivery and native Workbench admission are separate phases. Before admission, qualify the new execution path on a short reviewed fixture spanning multiple invocation batches, including the unexercised cross-segment context path. Measure replay overhead. No full audiobook is needed for this first gate. Do not download or change any model.



## CP.5B: resolve review passages without editing execution evidence

The private CLI `python -B -m transcriber.narrator_cuda_completion` works on a fully processed CP.5A job, including jobs that ended in needs_review. Every command requires `--work-dir <original-private-root> --plan-sha256 <plan-digest> --expected-job <job-id>`. Restore the exact CP.5A execution code and assets. The command holds the original job lock and replays the complete original execution prefix without GPU work before making a decision. Original accepted segments and original attempt WAVs, receipts and segment markers are not rewritten.

- `inspect`: list unresolved segment indices; add `--segment N` for the exact unresolved pieces, retained candidate paths, audio and verification hashes, verdict reasons and any interrupted operation.
- `regenerate --segment N`: process only unresolved pieces in the original final layout. Supply the same eight worker paths as CP.5A and both explicit license and Turbo acknowledgements. Asset digests come from the original job and worker environment identities must match. At most three additional rounds per segment; each round uses the existing policy's distinct attempt seeds and bounds. Already accepted pieces are never rerendered. Stop each unresolved piece on accept, review or over-cap. Recovery does not introduce another layout or change text.
- `approve --segment N --piece P --audio-sha256 DIGEST --verification-sha256 DIGEST --confirm-listened`: explicitly accept one exact retained candidate after listening. No blanket approval, no GPU work and no bypass of token, duration, silence or cap failures. Content-related rejections may be overridden by the operator, and the ledger distinguishes these from risk-v3 acceptance. Candidate paths in inspect are relative to base_directory if scope is base, otherwise recovery_directory/scope.
- `seal`: reconstruct every selected segment in source order, require every piece resolved and write an immutable completion ledger containing the selected exact candidate identities, acceptance authority, joined audio hash and frame count. This is not a mastered file or permission to publish.

Recovery lives under `cuda-narrator-completion/<plan_sha256>/<segment-index>/<operation-index>`, separate from the execution store. Each operation seals its request before work and stores the result last. Repeat an interrupted command exactly; its retained generation is reused and a different decision is refused until the operation finishes. Completed operations replay without model loading. The original execution plus recovery evidence share the conservative 64 GiB job-local budget. The completion module's code digest is bound to recovery requests and the final ledger. No automatic migration or cleanup.

Context for new pieces uses the accepted immediate preceding piece when the prefix is intact, otherwise the original policy's silence behavior. At a segment boundary it uses the original execution's retained preceding-segment context, not a newly repaired prior segment. Existing accepted evidence is never reverified against changed context. This is a deliberate retention contract; a full re-verification experiment would be a separate phase. The final joined WAV is reconstructed only in memory, not persisted as a duplicate. CP.5C will consume the sealed ledger for mastering. Over-cap recovery beyond the original final layout, cross-segment re-verification, Workbench review controls and publication admission are not included here.

Portable tests use fake generation/verification workers to exercise a review outcome, seed advancement, interrupted verification, exact listened approval, immutable original bytes, sealed ledger replay and missing recovery evidence. No actual model inference is required for CI. Physical qualification must use a short CP.5A job with a naturally occurring review passage, confirm targeted recovery and original store integrity, and verify the completion ledger before mastering. Do not modify the pinned CP.4 evidence or run a full audiobook for this gate.


## CP.5C: local mastering and delivery handoff

Use `python -B -m transcriber.narrator_cuda_mastering --work-dir <original-private-root> --plan-sha256 <plan-digest> --expected-job <job-id> --epub <original.epub>` after CP.5B has sealed the fully resolved completion. FFmpeg must already be available in WSL. The original EPUB is required and must match the sealed source hash and size; PDF execution is not admitted by this EPUB delivery handoff.

The original job lock is held throughout. The adapter replays completion and verifies the selected candidate identities, joined WAV hashes and sample counts before using the existing Workbench chapter assembly and limited M4B mastering policy. Existing bitrate, chapter pauses, loudness target, encoded true-peak limit, title/author/cover extraction and source timeline format are reused. The existing PCM program and timeline limits apply, including 120 seconds per joined segment; oversized programs or segments fail closed. A conservative free-space check precedes assembly. Temporary PCM is removed on normal exit or handled failure; abrupt process termination may leave a private staging directory for operator inspection.

The atomic output directory is `cuda-narrator-mastered/<plan_sha256>`. It contains standard Workbench-format `projects/<project-id>/source.epub` and project metadata, `audiobooks/<job-id>/book.m4b`, book metadata and source timeline, and a sealed `handoff.json` binding the execution job, completion, original EPUB, project, mastered audio and timeline identities. This is a private delivery-compatible workspace, **not** the live Workbench library. Repeating the command verifies the completed bundle and reuses it without encoding again. A changed bundle fails rather than being overwritten. No original execution or recovery bytes are modified.

The handoff has `workbench_admitted=false` and `publication_authorized=false`. CP.5D must explicitly validate and admit the handoff into the native Workbench lifecycle and use the existing account/destination approval, receipt, upload and indexing machinery. No new uploader, credentials, network requests or publication receipt are introduced here; an actual Audiobookshelf delivery is not qualified by CP.5C. The shared mastering limits and loudness measurement behavior are unchanged, including a reported target miss when the true-peak constraint is met.

Portable regression tests exercise a two-chapter program, exact EPUB and sealed completion admission, standard local book/project records, immutable input stores, replay, corrupted output refusal and failed-encode cleanup. The test encoder is mocked; physical FFmpeg/M4B and Audiobookshelf qualification remain outstanding. Use a short reviewed fixture on TITAN for the subsequent integrated gate, not a full audiobook.



## CP.5D.1: native Windows library admission

The private CP.5C bundle is now eligible for explicit local admission into the native Windows Workbench library. Close Workbench and ensure no other process is operating on either workspace. From the Windows Python environment used for Workbench, run:

```powershell
python -B -m transcriber.workbench.narrator_cuda_admission --cuda-work-dir <shared-private-root> --plan-sha256 <plan-digest> --expected-job <job-id> --handoff-sha256 <handoff-digest> --confirm-workbench-closed
```

The root must be accessible to Windows and the configured WSL distribution, outside the native Workbench workspace and the repository. The existing Narrator configuration supplies WSL distribution and Python. The source, execution, completion and mastering identities must still verify against the original implementation. WSL replays the sealed ledger and checks the existing M4B, project and timeline with `--verify-only`; this cannot encode or synthesize a missing output. Native admission compares the exact returned handoff, validates the existing library inventory and refuses legacy/MLX checkpoint ownership or a different mastered output for the same plan.

The native adapter copies the source EPUB, ordinary project record, book metadata, timeline and hash-checked M4B, retaining an explicit local-only admission record. The book directory appears only after its files are staged and verified. If interrupted between project and book installation, the matching project may remain; repeat the same admission to finish. A completed identical admission is idempotent, and changed evidence is refused. Original private CUDA evidence is retained. Workbench must be closed for this operator-only command; the flag is an explicit operator assertion, not automatic enforcement of exclusive process ownership.

After restarting Workbench, the book is visible through the normal Library. Its existing Audiobookshelf delivery action still requires explicit approval and a valid authenticated destination, and respects any existing saved destination intent. Admission does not create a delivery receipt, send network requests, or change an existing intent. There is no automatic backend selection or CUDA live-job UI in this increment. CP.5D.2 will connect native execution/review controls, progress and mastering to the Workbench lifecycle; the existing Windows legacy and macOS MLX routes remain unchanged.

Portable tests exercise verification-only, native record admission, immutable private source bundle, exact repeat admission, wrong digest and audio corruption refusal. Actual Windows/WSL shared-filesystem admission and Audiobookshelf delivery remain to be physically qualified. No full audiobook, model changes or new dependencies are required.


## CP.5D.2: native Workbench CUDA routing

On Windows, add the following four fields to the existing private Narrator JSON (retain all existing Breeze settings, paths and model digest):

```json
{
  "verifier_python": "<absolute WSL verifier Python>",
  "verifier_model": "<absolute WSL CTranslate2 Turbo directory>",
  "verifier_sha256": "<full retained Turbo directory digest>",
  "reference_profile_sha256": "<full retained B1 profile digest>"
}
```

These are additional fields, not a replacement configuration. Use the actual full pinned values and paths from CP.4 evidence. All four are required together; partial or malformed settings refuse configuration. No model download, installation or guessed checkpoint identity occurs. Windows configurations without these fields retain the existing legacy route, and native macOS continues to use its existing MLX configuration. There is no cross-host remote scheduling. Once configured, ordinary section preview and Create Audiobook select CUDA and sentence-chunks-v2 automatically. Note-aware plans and legacy completed-chapter recovery are not ported. Saved legacy plans/checkpoints are not automatically migrated or replaced.

The Windows UI launches the existing WSL runner using the configured distribution and interpreter. The separate CUDA workspace is `fitbaus-cuda-workbench` alongside the native `fitbaus-narrator-preview` directory. It must be private, Windows/WSL-accessible and have adequate storage; native and WSL paths refer to the same files. The native inputs and stop request remain under the normal Workbench workspace. Progress uses bounded batches and the existing pause/cancel controls, with interruption handled at segment boundaries; a running recovery round may finish before cancellation. Every batch replays the retained prefix and a WSL status scan validates exact checkpoint evidence. This is intentionally conservative; replay overhead on long books and shared-filesystem behavior need physical measurement. Live counts advance on checkpoint events, while accepted audio duration is refreshed after each validated batch. CUDA ETA is estimated from newly processed checkpoints after at least three samples; see the post-qualification refinement below.

The existing passage review panel shows unresolved CUDA pieces and retained takes. Listen through the same audio controls; the selected attempt is bound to its exact WAV and verification digests. Hard audio failures cannot be approved. Manual choices apply piece by piece; if an operation is interrupted, reopen review to see the remaining choices and complete the pending operation. The existing review note is required as UI confirmation but is not persisted by the CUDA completion contract. Regeneration is queued and runs on Continue; interrupted regeneration can resume. No already accepted pieces are regenerated. Recovery still uses the original layout and preceding-segment evidence. Experimental MLX local editions and preview snapshots are not exposed on CUDA.

Once every piece is resolved, Workbench seals the completion, masters or verifies the private M4B, and admits the exact bundle while the native job is active. It uses the same native completion/delivery code as the existing routes: local output by default or the previously explicitly approved destination. No new upload implementation or credential path. The standalone CP.5D.1 operator bridge still requires Workbench closed; the integrated route runs inside Workbench's own lifecycle. The post-qualification refinement below extends the existing deletion and verified local-release controls to the managed CUDA evidence stores.

CP.5D.2 repository tests use fake workers and native orchestration mocks, not actual WSL GPU launches. CP.5E must physically qualify the exact Windows configuration, Windows/WSL shared paths and stop markers, preview playback, a short ordinary book across batches/restart, review approval or regeneration if a natural review occurs, sealed mastering and native Library visibility, and explicit Audiobookshelf delivery/indexing. Keep the original CP.4 evidence pinned and unchanged; no full-length run or alternative model is required for the first integrated gate. Do not claim numerical waveform equivalence or production qualification from CI alone.


## Post-CP.5E: measured ETA and managed CUDA storage cleanup

CUDA reports narration ETA after at least three newly processed segments in the current Workbench session. The rate includes ordinary retries, review outcomes and batch overhead, but does not count replayed checkpoints as new work. Paused, stopped and review-blocked jobs do not present an active ETA. The estimate becomes unavailable when the last progress sample is stale. The audio real-time factor is calculated from verified accepted audio frames after a batch scan, so it may appear later than the segment rate. It describes narration throughput, not the time needed for listening review, regeneration, mastering or delivery. A restart starts a fresh timing sample without invalidating saved audio.

Delete version and Delete source now include the exact matching managed CUDA execution, completion and mastered stores alongside native project, input and output records. The normal confirmation shows the total reviewed byte count and checkpoint job count. Only the fixed sibling `fitbaus-cuda-workbench` of the configured native `fitbaus-narrator-preview` is eligible; arbitrary CLI workspaces, pinned CP.4/CP.5E evidence, models and other projects are not swept. Ownership is checked using the sealed source, plan, job, recovery request, completion, handoff and native admission identities as applicable. Unsealed or ambiguous ownership, nested symlinks, junctions, hardlinks and special files fail closed. No automatic garbage collection is introduced.

The native Workbench retains its existing busy/delivery and GPU reservation checks. For CUDA targets, deletion is executed by the configured WSL interpreter under the owning execution job lock. The Windows review token must match the WSL inventory and is rechecked while locked. A platform/filesystem disagreement refuses deletion rather than weakening the confirmation. The v3 cleanup journal stages the exact targets in the existing native cleanup trash and supports rollback of incomplete staging and completion of committed cleanup. Use the existing Recover cleanup control if interrupted. Keep independent CLI runners out of the managed Workbench workspace. An abandoned, unsealed or otherwise ambiguous directory requires operator inspection rather than automatic removal.

Published or pending delivery records still prevent ordinary destructive deletion. Release local audio still requires a confirmed API transfer, fresh verification of the remote M4B and EPUB and a retained release proof. For an admitted CUDA output the confirmed release also includes its duplicate private master and execution/recovery stores; source EPUB, native book metadata, timeline and publication records remain. This removes local playback and regeneration evidence by explicit confirmation without changing Audiobookshelf. A missing remote item or unreachable test server does not authorize release. Existing legacy/MLX journal formats and inference contracts are unchanged.

Regression tests cover ETA sample thresholds and staleness, nested CUDA deletion, unrelated evidence retention, busy-job refusal, changed review tokens, nested symlink/hardlink refusal, interrupted staging rollback and remote verification before release. CI uses fake workers and a fake encoder. Physical Windows/WSL validation remains required for shared-filesystem fingerprint agreement, lock-held moves and interruption recovery. Use a disposable local-only version and an explicitly verified test-server delivery; never use the sealed CP.4 evidence or a valuable book as the first cleanup fixture.
