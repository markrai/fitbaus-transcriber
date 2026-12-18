# FR.4A: sealed-parent recovery planning and independent acoustic evidence

This phase is read-only. It produces a deterministic recovery candidate manifest, not a production job or checkpoint. The original job remains immutable; there is no automatic acceptance, mastering, delivery or synthesis.

## Plan the recovery

Use the exact original job directory and its saved plan JSON, while the parent runner is idle.

```sh
python -m transcriber.narrator_recovery_plan --job /path/to/narrator-research/JOB_ID --plan /path/to/plan.json --out recovery.json
```

The planner checks the sealed parent job, plan, policy and contract, then verifies accepted checkpoint audio and attempt histories using the original production validators. It lists reviewed pieces with every retained attempt at the current layout and checks review-marker record digests. The candidate presentation is compared with the original spoken representation. The plan marks accepted audio as re-verification candidates, records pending work and recommends repair actions. A deterministic sample of up to 12 accepted passages provides positive controls. The manifest includes private source text and must stay local.

Output must be outside the parent directory and must not already exist. A before/after metadata inventory detects concurrent changes but is not a locking protocol: run only against an idle parent or a verified isolated copy. Older job schemas and non-risk-v3 parents are intentionally unsupported.

## Separate acoustic evidence

The optional runner supports Vosk/Kaldi with a local English model and Vosk 0.3.45 (0.3.44 on macOS, where 0.3.45 is not published) in an isolated environment that already has faster-whisper for audio decoding. It never downloads a model, installs a package or sends expected text to the recognizer. Model digest is a SHA-256 over relative file paths, sorted case-sensitively component by component on every platform (FR.4B: Windows previously sorted case-insensitively and produced a different digest for the same model), and per-file SHA-256 digests; independently obtain and verify the model and explicitly pin that digest before use.

```sh
python -m transcriber.narrator_acoustic_evidence --model /path/to/vosk-model --print-model-sha256
python -m transcriber.narrator_acoustic_evidence --job /path/to/narrator-research/JOB_ID --recovery recovery.json --model /path/to/vosk-model --model-sha256 DIGEST --out evidence.json
```

Vosk output is not bit-reproducible: in FR.4B, repeated 0.3.45 runs over 200 labelled clips changed 6 transcripts (and most word confidences) but no comparison status; 0.3.44 and 0.3.45 differed in 1 of 200 statuses. Evidence records the exact version, so readings from different versions are never mixed under one identity. Use --limit for a bounded smoke run, not qualification. Each WAV and attempt record is validated against the recovery manifest before probing. Evidence includes transcript, recognizer word timings, comparison edits and recognizer identity. Distinct recognizer identity is necessary but does not establish statistical independence or acoustic truth. Vosk is not yet qualified for B1 or British literary English; the synthetic tests do not run real inference. No production dependencies are added.

## Next gate

Replay #242 against the complete retained evidence; review control and flagged acoustic outcomes, measure false acceptance/rejection, then qualify a real derived-job contract with explicit parent references, per-piece target-policy verification, restart-safe commits and mastering/source-binding compatibility. No result from this phase grants production acceptance. The actual derived-job writer and retry execution remain pending.

## Recovery triage

Accepted checkpoints now include a comparison with the proposed presentation, distinguishing identical source-coordinate spoken text from changed or unresolved preparation. A read-only ledger joins acoustic evidence by exact request identity, reports control disagreements and unprobed requests, and identifies candidates for target re-verification without authorizing acceptance.

```sh
python -m transcriber.narrator_recovery_triage --job /path/to/narrator-research/JOB_ID --recovery recovery.json --evidence evidence.json --out triage.json
```

## LR.2 CI findings

PR #244's completed pull-request CI run 50356853479 evaluated all 2,364 cases. Both equivalence versions detected all 116 local negative controls at the text-comparison level. NeMo: 310 no-edits, 4 variant-only, 191 differences, 4 unscorable for each version. Whisper: v2 1,427 no-edits, 283 variant-only, 29 differences; v3 1,449 no-edits, 264 variant-only, 26 differences. Spoken-v4 and the v5 candidate each had 9 exact reference-text matches, 498 different-text and 2 unscorable. The strict presentation metric does not account for Breeze verbalizing raw text. This is evidence against premature promotion, not a measured narration defect rate. Full NeMo grammar integration remains an open research/qualification task.

## Resumable execution trial (strict-dual-text-trial-v1)

Run only against an idle or isolated parent, with the exact recovery manifest generated by this checkout. On Apple Silicon, use the prepared Vosk environment and existing local MLX verifier Python. The trial acquires the existing narrator GPU reservation. It independently re-reads retained audio with both recognizers and checks physical limits; only zero-edit agreement yields a candidate. This is deliberately stricter than risk-v3c and is not a qualified policy. Parent-accepted audio is never regenerated; changed or ambiguous presentation, resegmentation and pending layouts hold. Two matching recognizer texts are not proof of audio fidelity.

```sh
python -m transcriber.narrator_recovery_trial --job /path/to/JOB_ID --plan /path/to/plan.json --recovery recovery.json --workspace /separate/recovery-trials --verifier-python /absolute/verifier/python --vosk-model /path/to/model --vosk-model-sha256 DIGEST --accept-research-license --preview
```

Optional same-layout repair trials: provide --model, --profile, --reference-audio, --reference-text and --max-new N (0–512 per invocation). The parent model, reference profile and full existing synthesis contract must match. At most two new renders per reviewed piece, and only after shared content differences or measurable short/silent audio. Reservations are persisted before rendering; interrupted slots count against the bound. Retry slots use the parent policy's subsequent routes. No automatic resegmentation, note-policy promotion or delivery is implemented. The renderer is released before new acoustic checks.

Each trial has a separate identity binding parent/recovery, implementation, recognizers and renderer. Receipts and candidate WAVs are hash checked on resume. The workspace must be outside the parent job store; keep it private. A complete trial may assemble an experimental WAV using the existing mastering-input assembler, but no M4B or ABS delivery record is created. Production-derived checkpoints, final mastering, target-policy qualification and authenticated publication are separate gates.

Retry cap, interrupted reservation consumption and the precedence of physical cap failures are covered by fixture regressions. Workbench review progress has a browserless JavaScript regression test.
