# Narrator N5: versioned generation policies and checkpoints

N5 integrates the N4 qualification result (B8D4 primary candidate, Q8 fallback, BF16 reference) on Apple Silicon macOS. It does not change the production default or TITAN's CUDA path. New behaviour applies only to jobs created under an explicit versioned policy. Production promotion needs owner approval after full-book and recovery qualification.

## Compatibility rules

- Existing jobs keep the `fitbaus.narrator-research-job/v1` format. Its BF16 adapter identity hashes the bytes of `narrator_mlx.py` and the Breeze venv package inventory, so N5 leaves that file byte-identical and installs nothing into the production Breeze environment.
- A v1 job is resumed only by the original adapter (`transcriber.narrator_mlx research-run`). Its checkpoints are read with the original v1 rules and are never rewritten, migrated or reinterpreted.
- Each plan has at most one job. A new versioned job is refused while any other job exists for that plan, so legacy and versioned checkpoints for one book never mix. Resume the existing job with its original settings, or remove it explicitly through storage cleanup.
- A v2 directory containing a v1 checkpoint marker, or a v1 directory containing v2 attempt, review or policy files, is reported as an identity error and nothing is changed.

## Generation policy (`transcriber/narrator_policy.py`)

A policy is canonical JSON (`fitbaus.narrator-generation-policy/v1`) that names a version of each component:

| Component | Bound values |
|---|---|
| precision | `bf16`, `q8` or `b8d4` (affine, group size 64, transformer linear layers) |
| presentation | `pause-v1` |
| segmentation | `sentence-cap-v1`: 60 s continuous-generation cap. Planned with 10 letters/s for prose and 5 letters/s for structured text (digits count 4), and enforced on actual audio by re-layout. Structured entries are grouped in threes |
| classification | `structured-blocks-v1` |
| generation | per content class: prose temperature 0.9, structured temperature 0.6; top-k 50, top-p 1.0, repetition penalty 1.1, 1500 tokens |
| seeds | `derived-v1`: attempt *k* uses seed 7 + 1000·*k*; at most 3 attempts |
| decode | `bounded-chunked-v1`: 300-frame chunks, 25-frame left context, evaluated chunk by chunk |
| runtime | 1 GB MLX buffer-cache limit; compilation refused |
| verification | `risk-v1`: local mlx-whisper turbo; structural check for prose, strict check for structured text; duration guard |
| fallback | `q8-then-review-v1` (prose re-rendered with Q8, then human review) or `review-only-v1` |

The policy identity is the SHA-256 of its canonical JSON. Registered policies are `mlx-b8d4-pause-v1-r1` (candidate), `mlx-q8-pause-v1-r1` and `mlx-bf16-pause-v1-r1`. Their identities are pinned in `tests/test_narrator_jobs.py`. Once a policy has been used for qualification, any change needs a new revision.

A build runs a policy only if it implements every named component version (`require_runnable`). Otherwise it refuses and lists the missing components. A job therefore never runs with a partially implemented policy.

## Versioned job (`fitbaus.narrator-job/v2`)

`job_id` seals the plan, the B1 reference profile, the adapter identity (model, runtime, adapter source), the policy identity and key, and the checkpoint schema. The job directory stores `job.json` and the exact `policy.json`. On resume, both must match the computed identity. A different model, voice, runtime or policy stops with "resume refused" and does not start a second job.

## Transactional checkpoints

Files are flat, in the existing `narrator-research/<job_id>/` directory, and every write is atomic (temporary file, fsync, rename):

| File | Meaning | Commit point |
|---|---|---|
| `NNNNNN.lL.pPP.aKK.wav` / `.json` | attempt *K* of piece *P* under layout level *L*: seed, route (primary or fallback), precision, piece span and class, audio hash, render facts, completed verification verdict and outcome | the `.json` record; a WAV without a record is an unfinished attempt and is rendered again |
| `NNNNNN.wav` / `.json` | accepted segment (`fitbaus.narrator-segment-checkpoint/v2`): exact piece layout and its level, the chosen attempt per piece, the hash history of every attempt, decision `verified` or `human-accepted` with a note | the `.json` marker, written after the WAV |
| `NNNNNN.review.json` | fail-closed segment needing human review, with reasons and attempt hashes | the file itself |

Guarantees:

- Accepted segments are reused and never regenerated.
- Only persisted attempts can be committed.
- `verified` requires every chosen attempt to have passed verification, and `human-accepted` requires an explicit note.
- Tampering with any attempt record, attempt audio, the layout or the joined audio is detected on load.
- A verifier failure writes no attempt record, so it can never appear as a passed verification.
- A segment awaiting review blocks assembly.
- Later segments may continue, so a book can render fully and then be reviewed passage by passage.

## Rollback

N5.1 adds readers for v2 jobs to cleanup, the collection inventory, saved-progress discovery and audio verification. A build without those readers treats any v2 job directory as an invalid checkpoint identity. Before rolling back, finish or remove v2 jobs. v1 jobs are unaffected either way.

A layout level greater than 0 is a tighter re-layout of the same segment. One example is an accepted piece whose actual audio exceeded the continuous-generation cap. Attempts made under earlier levels stay on disk as evidence.

## Presentation, classification and the generation cap (`transcriber/narrator_presentation.py`)

- **`pause-v1`** is byte-for-byte the qualified lab presentation. A line break becomes `. `, or a space after existing punctuation, and a terminal period is added. Every edit is recorded, and a check refuses any change to source words.
- **`structured-blocks-v1`** is a generic line-structure classifier, not a fixture rule:
  - a run of at least six non-sentence lines with at least two locator lines (a bare page number, or a short line ending in a page reference) is structured;
  - everything else is prose, including verse;
  - a segment may contain both.

  The rule detects the Clockmaker catalogue and the holdout index, which the earlier catalogue detector missed because of the index heading. On the three retained books (1,461 segments) it marks only 4 segments as structured: the anthology's title page and contents list. The short title-page lines join the contents run, which is acceptable because they get the same strict treatment.
- **Layout.**
  - Structured regions are split into entries ending at locator lines, and grouped in threes.
  - Prose regions stay whole unless the estimate exceeds 60 s. They are then split with the fewest, most balanced cuts: at sentence boundaries first, then clause boundaries, then whitespace.
  - The layout is always lossless: the pieces concatenate exactly to the segment.
- **Calibration.**
  - The prose rate of 10 letters/s separates exactly the 6 of 98 N4 prose pieces that ran over 60 s.
  - On the complete 544-segment BF16 book, 84 segments (15 %) ran over 60 s, with a maximum of 68 s. At 10 letters/s the plan splits 247 segments and leaves 4 overruns, none above 66 s.
  - The text estimate cannot be exact, so the cap is enforced on actual audio. An attempt longer than 60 s is rejected as `over-cap`, and its segment is laid out again at the next level, up to level 3. At level *L* every prose region over the cap is cut into at least *L* + 1 pieces, and structured groups shrink to 3 − *L* entries, with a minimum of 1. Earlier attempts are kept. A piece that is still over the cap at level 3 uses up its attempts and goes to review.

## Verification, retries and fallback (`transcriber/narrator_verifier.py`, `transcriber/narrator_n5.py`)

Verification runs locally on the same machine, after each attempt and never at the same time as rendering. It uses `mlx-whisper` with `whisper-large-v3-turbo` in a separate Python environment: nothing is installed into the narrator's environment. The verifier is a JSON-lines subprocess. It is started for each verification and closed straight afterwards. The renderer clears its MLX buffer cache after rendering, but retains its loaded model; therefore Breeze and Whisper may still have overlapping allocations even though their inference calls are sequential. On BOBBY, keeping the verifier resident caused 3.8 GB of swap-out across 8 segments while long prose rendered. Starting it costs about 1.3 s. The verifier works offline, and its identity (model weights hash, package versions, decoding options) is bound into the policy adapter identity, so a different verifier means a different job. A verifier whose identity changes during a run stops the run.

### Exclusive verification lifecycle (Phase 5C.1, experimental primitives)

The renderer now provides explicit release and exclusive-verification operations. Release synchronizes MLX, drops the loaded renderer and precision references, collects unreachable Python objects (including codec closure cycles), clears the MLX cache and synchronizes again. It records release latency and remaining MLX active/cache allocations. These counters do not prove all unified memory has been returned to the operating system.

The verifier can open one bounded exclusive session for 1–64 transcription requests, including contextual corroboration requests. It releases Breeze before launching the identity-checked subprocess, prevents renderer loads during the session, and stops the subprocess before allowing another render. Nested sessions, over-budget requests, changed identities, failed or restarted sessions are refused. Exceptions close the subprocess; if teardown itself fails, the renderer is not unblocked.

The default per-attempt orchestration remains unchanged. The opt-in CLI batch route described below connects durable staging with ordered verification and exclusive model lifecycles. No batch size or performance improvement has been physically qualified; the request limit is a safety ceiling, not a recommended batch size. Changed bound implementation digests require a compatible runtime for continuation.

### Durable unverified attempts (Phase 5C.2, experimental storage primitive)

`narrator_staging.StagedAttempts` operates within an already-open versioned narration job, under the existing job lock. It publishes a single private, fsynced envelope containing canonical sealed JSON and the exact rendered WAV, using a temporary file followed by an atomic rename. Its distinct `.unverified-<attempt stem>.stage` filename cannot be consumed by the verified-attempt, segment-checkpoint, review, mastering or delivery readers. Staging does not change accepted counts, authorize a retry, or imply a verification verdict.

Each envelope binds the job, plan, policy, segment, exact layout and spoken hash, full deterministic route (including precision, generation options and seed), regeneration round count, original worker context, render measurements, and WAV hash/frames/size. Readers rebuild the layout and route and check the envelope against the current sealed job and matching model/verifier identities. A restart can use the original rendering provenance even if the current implementation's informational revision differs under the same compatible runtime contract. No transcript or verdict is invented.

The safety ceilings are 16 outstanding attempts and 64 MiB of published staging files per job, with at most one outstanding attempt per segment. These are not qualified batch sizes. The caller must recover interrupted staging temporaries under the job lock before admitting new work. Recovery removes only the dedicated bounded temporary-file namespace; malformed published envelopes and unfamiliar storage fail closed and are retained. These are private trusted workspace records, not signatures against an adversary who can rewrite all local files.

After verification, use the existing attempt writer with the original staged rendering context. Retirement checks that the committed attempt (passed or rejected) exactly matches the staged route, WAV, render measurements and reconstructed provenance. If interrupted after committing verification but before retirement, reconcile the matching committed attempt on restart rather than render again. A missing or mismatching verdict refuses retirement. The existing segment commit still requires the full verified layout or explicit human review.

### Ordered exclusive batch scheduler (Phase 5C.3, experimental)

Use the existing native MLX `policy-run` CLI with the additional option `--batch-size N` (integer 1–7). Omitting the option keeps serial execution. Batch size is an experimental scheduling control, not a generation policy or a qualified throughput recommendation. Use a separate private research workspace for each comparison; the worker refuses to continue serial jobs as batch jobs or vice versa. Batch execution uses a separate runtime contract schema `fitbaus.narrator-synthesis-contract/v3` that binds the scheduler, staging, provenance, checkpoint and source/plan logic. Earlier contract schemas remain readable with their original manifests. Changes to shared orchestration source still change the previous runtime digests; an existing job needs its original compatible checkout to continue.

The scheduler discovers the next policy-eligible piece attempt for each of the earliest pending segments in its bounded cohort. It stages at most one outstanding attempt per segment, with a conservative seven-segment ceiling so even maximum-sized envelopes fit under the 64 MiB staging budget. It releases Breeze before opening a bounded verifier session, reserving at most two requests per staged attempt (ordinary transcription and contextual corroboration). Verification advances in source order. If a segment needs another attempt, layout or piece, the session stops before verifying a later segment; later staged WAVs remain available. Terminal accepted/review outcomes use the existing shared retry and checkpoint rules. Source-order verification is intentional even where skipping ahead could be faster: later contextual evidence must not change merely because a batch is larger.

On restart, reconcile a staged envelope against any matching committed verification before selecting more work. Reuse intact staged WAVs with original rendering provenance. Recheck the exact next route and regeneration round before verification. Pause/stop requests are checked between render and verification operations, never count a staged attempt as a completed segment, and leave staged WAVs available for the next invocation. The normal segment budget bounds terminal outcomes; a smaller budget on resume leaves later envelopes untouched. A failure in verifier startup, transcription or retirement is not permission to synthesize another attempt or accept audio.

Batch reports add `batch` metrics for newly rendered, retained/resumed, reconciled, remaining and peak staged attempts, staging bytes, verification windows and new render time. Physical worker performance reports include Breeze release count/time, last observed MLX allocation after release, and verifier batch count. The existing attempt/retry counters describe newly committed verification records (including retained renders); they are not necessarily counts of newly rendered WAVs. Render time in batch mode measures newly rendered work, not retained work. These metrics are not proof of a performance improvement.

A re-layout is counted once, by the run that commits the over-cap attempt causing it. Like the attempt and retry counters, it describes verification records committed by that run, so a resumed run does not count an earlier run's re-layout again.

Phase 5C.4 measured this scheduler on BOBBY. Audio and verdicts were identical to serial execution, but every batch size was slower, so **serial execution is the selected route** for subsequent qualification. Batching remains an opt-in CLI research capability and is not offered by the Workbench.

Workbench remains on its existing serial route for now. It refuses new synthesis or regeneration of a batch-contract job instead of silently changing execution mode. CLI batch testing, physical memory and throughput qualification, and any later Workbench opt-in must precede production promotion. No existing audio or checkpoint is migrated.

`risk-v1` rejects an attempt for any of these reasons:

| Reason | Check |
|---|---|
| `omission` | an empty transcript, or 3 or more consecutive source words missing |
| `repetition` | 3 or more consecutive inserted words (generation loops, repeated stretches) |
| `mismatch` | structured text only: any material edit under the strict lab judge |
| `duration-short` / `duration-long` | audio length outside 0.5–2.5× the length expected from the text (truncation, runaway generation) |
| `token-limit` | generation stopped at the token limit |
| `silence` | more than 1 s of leading silence, or more than 2.5 s inside or at the end (−45 dBFS, 20 ms windows) |
| `unscorable` | a transcript too long to align (over 2,000 words) |
| `over-cap` | more than 60 s of continuous audio; triggers a re-layout instead of a retry |

Prose is checked structurally, so name spellings and small recognition differences do not cause retries. Thresholds were set against the N4 evidence: the longest internal pause across 274 N4 attempts was 3.98 s and the 99th percentile was 1.69 s.

Each piece gets up to 3 primary attempts, with seeds 7, 1007 and 2007. Under `q8-then-review-v1`, prose that still fails gets up to 3 further attempts at Q8 precision, with the same seeds. Structured text never falls back: it uses temperature 0.6 at the primary precision only. When the attempts run out, the segment is written to `NNNNNN.review.json` with every attempt and every reason. No audio is accepted for it, and the run continues with the next segment. The least-bad attempt is never chosen automatically.

Recovery:

- Every attempt is written to disk (WAV, then record) before the next one starts. A restart reuses passed attempts and continues the attempt count, so seeds are never reused and accepted audio is never rendered again.
- If the verifier fails to start, stops, times out or returns an error, the run stops with exit code 3 and the message *Local verification unavailable; narration paused and accepted audio retained*. No attempt record is written for the unverified audio, so it cannot be taken for a verified result. It is rendered and verified again on resume.
- A stop request or the segment budget ends the run between segments. The result reports `paused`, `needs_review` or `research_complete`, along with attempt, retry, fallback, re-layout and rejection-reason counts and timings for loading, rendering and verification.

The worker runs under the existing GPU reservation (`gpu_worker narrator mlx-policy …`). The production `mlx` route and `narrator_mlx.py` are unchanged.

## Workbench opt-in (macOS)

The production default is unchanged. The workbench uses a verified policy only when the private macOS `narrator.json` names one, and both keys must be present:

```json
"policy": "mlx-b8d4-pause-v1-r1",
"verifier_python": "/Users/<you>/.venvs/narrator-verify/bin/python"
```

The verifier Python must be absolute, with `mlx-whisper` and the `mlx-community/whisper-large-v3-turbo` model available offline. Windows/WSL (CUDA) configurations do not accept these keys.

How a book is routed:

| Saved narration for this selection | Route |
|---|---|
| none, policy not configured | legacy BF16 (`narrator_mlx`), as before |
| none, policy configured | the configured policy, as a new v2 job |
| a v1 job | legacy BF16, always: v1 jobs resume with their original adapter and settings |
| a v2 job | that job's own policy, whatever is configured now. The verifier must be configured, otherwise the run stops with an actionable message and nothing is changed |

Workbench states:
- **Needs passage review**: no passages are pending, and at least one passage has exhausted its attempts. The book panel lists each such passage with its section, an excerpt and the reasons in plain words. No audio is accepted for these passages, and the audiobook is not mastered, because assembly refuses gaps. All attempts are kept. Reopening the project shows the same state without rendering anything again.
- **Local verification unavailable**: the run paused because the verifier failed. Accepted audio is retained.

Progress is verified as it happens: each accepted passage is checked against its transactional checkpoint as it is reported, and the run's final report must match a full re-verification of the job's checkpoints.

Completed-chapter recovery (copying chapters from an earlier job into a new selection) still supports only v1 jobs.

## Passage review and regeneration

When a book stops in **Needs passage review**, each flagged passage has a **Review** button. The review panel shows:
- every piece of the passage with its text;
- every saved attempt with its precision, length and plain-language reasons, plus what the verifier heard;
- a **Listen** control for each attempt. The audio is served only after its record and hash are verified.

For each passage the operator can do one of two things:
- **Accept selected attempts.** Choose one attempt per piece and write a note describing what was checked. The note is required. The passage is committed as `human-accepted` with the note and the full attempt history, and `listening_qualified` stays `false`. Choosing a rejected attempt is allowed, because this is an explicit, recorded human decision and never automatic.
- **Regenerate.** The review record is archived (renamed atomically to `NNNNNN.review.rN.json`, so nothing is lost), and the passage gets one more full round of attempts. Each round uses fresh seeds: round *r* uses seeds 7 + 1000·(3*r* + *k*), with the same primary and fallback precisions as the first round. Each passage gets at most 3 extra rounds, and after that the only remaining action is acceptance.

**Continue narration** resumes the same job. Regenerated passages are rendered and verified, and once every passage is accepted the book is mastered. Review actions are available only while narration is stopped, and they take the job lock, so they cannot race a worker.

Excluding content is not a review action. A section the operator does not want narrated must be left out when the selection is prepared, where the exclusion is recorded in the sealed plan.

## Synthesis runtime contract (`fitbaus.narrator-job/v3`)

**v2 jobs.** A v2 job seals a whole-file adapter identity. It covers:
- ten source files;
- every installed package;
- the full platform string;
- the verifier.

So an edit that cannot change a sample still strands the job, and so does a package install or an OS update.

**v3 jobs.** New verified-policy jobs are sealed instead under an explicit runtime contract (`transcriber/narrator_contract.py`, schema `fitbaus.narrator-synthesis-contract/v2`). The job's `adapter_sha256` holds the contract's identity, and `contract.json` keeps the contract itself. The contract binds three parts:

| Part | Bound content |
|---|---|
| synthesis | `narrator_mlx.py`, `narrator_mlx_quantize.py` and `narrator_presentation.py`, each as a whole; in `narrator_mlx_runtime.py`: the renderer, the decode binding and the qualified decode pin; in `narrator_policy.py`: precision, generation, seed and route derivation; in `narrator_segmentation.py`: `join_wavs`; in `narrator_n5.py`: `PolicyRun`; plus the model and the synthesis packages |
| verification | the verdict, edge, silence and equivalence code, planner v2's sentence detector (used by the edge checks), the verifier service, and the verifier's identity (model hash, packages, options) |
| runtime | Python major.minor, operating system and major release, machine |

Contract v2 expands the original dependency manifest: audio format and join limits, policy validation and retry bounds, reference/model identity helpers, worker orchestration, checkpoint acceptance and history readers, verifier client, model lookup and digest helpers. Symbol-bound modules also bind their top-level imports to detect changed imported aliases. The explicit manifest is intentionally conservative: changes to bound orchestration or import statements may require a fresh job even if a particular edit would not affect audio. This is not a general Python dependency analyzer or a hash of all third-party package contents.

**How code is bound.** Bound code is hashed as its normalised syntax tree. Comments, docstrings, formatting and line endings do not count. A bound symbol that disappears fails closed.

**What is not bound.** The planner and presentation policy are also bound through the job's plan and policy hashes. Workbench, UI, unrelated storage helpers, provenance reporting and standalone progress reporting are excluded. Changes to the explicit binding manifest require a new contract schema. Each attempt's provenance records which implementation produced it.

**What a change permits.**

| What changed | Effect |
|---|---|
| Application code only | Synthesis continues in the same job; each attempt's provenance records the new implementation |
| Verification part only | Synthesis in the job is refused (verdicts must stay homogeneous). The audio stays valid and could be re-verified under the new verifier without regeneration (not implemented yet) |
| Synthesis or runtime part, the plan (including its planner), the voice or the policy | A new job is required |
| Different contract schema | Refused; use the original qualified checkout and environment, or create a separate job while retaining the existing audio |
| Anything that cannot be established as compatible (missing or invalid contract, a symbol that cannot be found, a tampered `contract.json`) | Refused |

A refusal names the part that changed. Existing audio is always retained.

**Existing v3 jobs with contract v1.** Their original manifest, digest, job identity and checkpoint format are preserved. Readers continue to validate their sealed v1 contract using the v1 manifest. New workers compute v2 contracts, so continuing synthesis in a v1-contract job is refused rather than inventing historical dependency hashes. Completed audio remains readable; resume with the original qualified checkout and environment. No automatic migration or continuation record is introduced.

**Jobs made before contracts.** A v2 job made before this change keeps its whole-file adapter identity. It is resumed only under that identity, exactly as before, and it is never migrated. Continuation records for existing v2 jobs are a separate, unimplemented decision.

## Historical job continuity

Reviewing existing audio is distinct from continuing synthesis. When a saved book has no pending passages and one or more passages await review, the Workbench can reopen its passage review using the sealed plan, saved policy and saved contract (where present). It does not start a synthesis or verifier worker merely to display or play these attempts. A current verifier configuration is not required for this review-only operation on macOS. Accepting a passage remains an explicit human decision with a note; it does not qualify the book or change its sealed job identity.

The Workbench validates the retained policy and, for contract-bearing jobs, the saved contract against the job identity before opening versioned checkpoints or review. A changed, missing or invalid record is refused. Regeneration under an older contract schema is refused before a regeneration round is archived. A missing local verifier configuration also prevents a regeneration request. For compatible-schema jobs, the worker still enforces the exact runtime identity before rendering.

| Retained job | Safe operation | To generate more audio |
|---|---|---|
| Legacy BF16/CUDA job (job v1) | Inspect verified checkpoints; master complete audio; existing delivery remains unchanged | Use the original adapter, voice, plan and environment |
| Whole-file adapter job (job v2) | Inspect retained checkpoints and terminal passage review with its stored policy | Original whole-file adapter identity and verifier |
| Contract-v1 job (job v3) | Inspect retained checkpoints and terminal passage review with its stored contract and policy | Original qualified checkout and environment; do not rewrite the contract |
| Contract-v2 job (job v3) | Inspect retained checkpoints and terminal passage review | Matching contract, policy and verifier |

For research artifacts kept outside the Workbench workspace, keep the original workspace, plan, source, review, job, policy, contract (if applicable), and audio together. Use the original research checkout to inspect or resume them; do not copy isolated checkpoint files into another identity. A partial job with pending synthesis still requires the original compatible runtime. The Workbench does not provide a new continuation bridge or automatically import independent research workspaces.

Before touching a historical job, record its actual job ID, plan hash, adapter/contract hash, policy, reference hash, workspace and accepted/review/pending counts. Compare these with the retained qualification report. Keep all prior attempts and the original environment available. If the historical layout cannot be reproduced, stop; use the original checkout rather than relabeling the audio. These rules describe repository behavior, not a physical qualification of any particular retained book.

## Per-attempt provenance (`fitbaus.narrator-piece-attempt/v2`)

Every new attempt record carries a `provenance` block, `transcriber/narrator_provenance.py`, covering:
- the implementation: the worker's sealed identity, the commit (or `unavailable`, never guessed), digests of the package modules actually loaded, Python and platform, and the package set;
- the plan and its planner;
- the reference profile;
- the policy, its presentation, segmentation and classification;
- the model, voice, precision, sampling, route, attempt and seed;
- the input text, spoken text and layout identities;
- the audio identity;
- the verification policy hash, the verifier identity and the transcript hash.

Provenance is cross-checked against its own record, job and source text on every read. Historical v1 attempt records carry no provenance, stay valid exactly as written, and are never backfilled.

## Planner v2 (`sentence-chunks-v2`, experimental)

`transcriber/narrator_planner.py` is selected explicitly with `python -m transcriber.narrator_synthesis --planner sentence-chunks-v2`. Plans record their planner (`fitbaus.narrator-plan/v2`), and each segment records how it starts.

**Where it cuts.**
- It cuts only at paragraph and sentence boundaries while every sentence fits the 800-character limit.
- Abbreviations, initials, dotted abbreviations and dates such as `(r. 579` or `(d. 390` are not sentence ends, and neither are decimals, lowercase continuations or dialogue tags.
- A longer sentence is split at a line, then a clause, then a word boundary, preferring at least 120 characters of the sentence on each side.

**Compatibility.**
- Planner v1 is unchanged and remains the default; a golden test pins its output.
- `verify_plan` rebuilds a plan with its own recorded planner, but only for planners the caller accepts. The default is v1 alone; the TITAN CUDA and legacy MLX workers remain v1-only.
- The verified N5 policy worker accepts both. The macOS Workbench may explicitly select v2 for new plans through its private configuration:

```json
{
  "policy": "mlx-b8d4-pause-v1-r4",
  "verifier_python": "/Users/<you>/.venvs/narrator-verify/bin/python",
  "planner": "sentence-chunks-v2"
}
```

These are optional additions to the existing private narrator configuration, not a complete configuration file. Neither r4 nor planner v2 is promoted by this change. Without `planner`, new selections default to v1. The planner key requires both verified-policy settings and is not accepted on CUDA.

The Workbench checks both exact plan identities for a selection before choosing a new plan. An existing project or job keeps its original planner regardless of the configured preference; if both versions exist, restore the intended project explicitly. A restored project is reconstructed against its sealed plan hash and segment count, rather than replanned according to current configuration. No existing project records or checkpoints are migrated. Preview jobs likewise retain a matching existing plan. Completed-chapter recovery remains v1-only.

## Spoken-text presentation (`spoken-v1`, policy `mlx-b8d4-spoken-v1-r1`, experimental)

This opt-in candidate builds on r4 and requires `sentence-chunks-v2`, `sentence-cap-v2` and `risk-v2`. It is not a default or a qualified replacement. In addition to pause punctuation, it expands lowercase `r.`, `ca.` and `fl.` immediately after an opening parenthesis (optionally spaced) when followed by a three- or four-digit integer date: reigned, circa, flourished. It spells explicit chapter-heading numerals 1–99, including canonical uppercase Roman numerals and a chapter label separated from its numeral by line breaks. Other numbers, ambiguous abbreviations, bracketed references and footnote content are preserved. No general number normalization or omission is authorized.

The extracted source and sealed plan are unchanged. The piece layout hashes the actual transformed text; the renderer checks that hash and the verifier compares against the same spoken text rather than treating the expansion as an omission or insertion. Contextual corroboration uses the spoken presentation of the previous accepted piece or segment. Piece sizing accounts for the expanded text, retains the existing generation length limit and refuses a split through a recognized heading or date expression within a segment.

Attempt verification evidence records the presentation name, source and spoken hashes, exact spoken text and ordered edits (source offsets relative to the piece, original text, replacement and rule). Readers validate this evidence against the source and sealed layout. Existing pause-v1 attempt records, generation policies and their policy hashes are unchanged. New behavior changes bound implementation digests, so an old sealed contract must still use its original compatible runtime for synthesis.

Footnote reference suppression is intentionally deferred: the existing EPUB/PDF extraction loses structural reference identity, and a numeric pattern alone cannot establish that it is a footnote marker. A future source-metadata revision must preserve exact reference spans, distinguish note bodies, and support explicit omission provenance before any marker can be skipped. Historical book plans must not be rewritten.

For a fresh experimental macOS job, select `"policy": "mlx-b8d4-spoken-v1-r1"` and `"planner": "sentence-chunks-v2"` in the private configuration alongside the existing verifier configuration. Existing jobs retain their own policies. Text and fake-worker regression tests are not listening or ASR qualification.

## EPUB note reference evidence (Phase 5B.2A, experimental)

```powershell
python -m transcriber.narrator_source book.epub --note-references
```

This opt-in source preparation mode adds `extraction.note_references` to the sealed manifest. All extracted text, section hashes, findings and reading order are identical to the ordinary extractor. The default manifest and Workbench preparation remain unchanged, so old plans keep their identities.

Evidence is limited to explicit EPUB `epub:type="noteref"` or accessibility `role="doc-noteref"` anchors containing a simple one-to-four-digit marker, optionally bracketed. A resolved reference has exact character offsets into the normalized section text, the original marker, the reference semantics, and the target's member, ID, section, exact note-body offsets and footnote/endnote type. The target must be a uniquely identified, explicitly typed, visible block in the linear reading order with an unambiguous extracted body. Both same-document and local cross-document targets are supported. References within note bodies, generic links, external links, missing/duplicate/hidden targets and unsupported markup are not eligible. The unresolved count includes supported numeric local reference candidates whose targets cannot be established; it is not a count of every possible footnote.

The offset mapping is verified by reconstructing the exact ordinary extraction after an internal marker-tagged extraction pass. Manifest validation checks reference ordering, text, target boundaries, consistency and overlap. Evidence is bounded to 4096 references; base overrides and conflicting marker sentinels disable evidence collection for the affected document. CSS visibility remains an extraction limitation. A valid manifest seal alone is not proof of authentic markup: any future omission policy must rederive evidence from the original EPUB bytes and check that the actual note body remains in the selected reading order.

**No text is suppressed by this phase.** PDF and unstructured source markers remain untouched. Phase 5B.2B will need an explicitly versioned plan/presentation integration, selection-aware note-body retention, auditable omission records and verification of the resulting spoken text. Evidence-only manifests are currently CLI research artifacts, not a new Workbench default.

## Selection-aware note presentation (Phase 5B.2B, experimental)

The CLI research candidate `mlx-b8d4-spoken-notes-v1-r1` uses `sentence-notes-v1` (plan schema v3) and `spoken-notes-v1`. It builds on the existing spoken presentation without changing old policy identities. Prepare the source with `--note-references`, explicitly review the sections, and create the plan with `--planner sentence-notes-v1`. Each segment preserves its original source text and hashes and records an explicit `note_omissions` list.

Only structurally resolved markers whose target note body is in an included section may be suppressed. A marker that crosses a segment boundary, overlaps another recognized presentation transformation, or would leave a segment without words stays in the text. Piece layout refuses splits through authorized markers and cannot produce an empty spoken piece. Ordinary bracketed numbers, unresolved references and note bodies remain. The intended spoken text, exact omission spans, reference semantics and target identities are recorded in the attempt's verification evidence. Verification and contextual corroboration use the same intended spoken text as synthesis.

For `policy-run`, supply the original EPUB with `--original-epub <path>` in addition to the existing source, review, plan and model/voice options. The worker checks the EPUB identity, re-extracts the structural evidence and rebuilds the exact reviewed plan before opening the synthesis job. A forged or merely resealed manifest cannot authorize an omission. Retained attempt evidence is reconstructed on read; checkpoints cannot be reused under changed source, plan or policy identity.

### Workbench integration (Phase 5B.3)

The macOS Workbench can now opt into this candidate using both settings in its private narrator configuration:

```json
{
  "policy": "mlx-b8d4-spoken-notes-v1-r1",
  "verifier_python": "/Users/<you>/.venvs/narrator-verify/bin/python",
  "planner": "sentence-notes-v1"
}
```

Upload and source review continue to use the ordinary extraction. When the note planner is selected, the Workbench re-extracts structural evidence from the original EPUB and requires the sections, text and findings to match exactly before sealing the corresponding reviewed note plan. Existing ordinary plans take precedence over the configured preference; ambiguous matching versions require explicit project restoration. Restore saved note projects from the project collection, including after changing the configured planner. Their sealed manifest and plan hashes determine reconstruction, not current defaults.

Before each synthesis invocation, the Workbench validates the original EPUB identity and retains an exact private copy under the plan-specific input directory. The worker receives that file through `--original-epub` and independently re-derives the reviewed plan. A changed retained copy is refused rather than overwritten. A preview cannot suppress a reference whose note body is outside its selected section. Completed-chapter recovery remains restricted to the original planner. No existing project, plan or checkpoint is migrated.

No production default is changed. The opt-in policy's actual corpus coverage, pronunciation, verification accuracy and GPU behavior remain to be qualified.

## Boundary-aware verification (`risk-v2`, policy `mlx-b8d4-pause-v1-r2`, experimental)

`risk-v2` keeps every `risk-v1` check. It adds opening and closing checks on prose pieces (`transcriber/narrator_edges.py`) that count missing words apart from misrecognised ones.

**What raises a flag.**
- **Opening:** two or more missing leading words. When the piece starts inside a sentence, any leading edit is enough.
  Whether a piece starts inside a sentence is taken from the planner v2 boundary recorded in the plan. Planner v1 plans and sub-segment pieces record nothing, so the planner v2 sentence detector judges it from the surrounding source text. An abbreviation, initial or date before the piece ("(d. 390", "J. Smith") is therefore not mistaken for a sentence end.
- **Closing:** two or more missing trailing words.

**What happens after a flag.** A flag never rejects on its own. The piece is transcribed again with the preceding accepted audio (or silence) before it and silence after it. There are three outcomes:

| Outcome | When | Effect |
|---|---|---|
| Accept | The second reading has the words | The attempt passes |
| Reject (`edge-omission`) | Both readings lack the same words | The normal bounded retries apply |
| Review (`edge-uncertain`) | The words are misrecognised, or the readings disagree | The current round ends without regeneration and without acceptance |

The r1 policies and their verdicts are unchanged.

## Sentence-aware piece layout (`sentence-cap-v2`, policy `mlx-b8d4-pause-v1-r3`, experimental)

A segment whose estimated audio exceeds the 60 s generation cap is split into pieces. `sentence-cap-v1` cuts after any `.`, `!` or `?` followed by whitespace. That includes "(r. 610–641)", "Adam H. Becker" and "Jan. 1840". The `risk-v2` replay of the qualification book found pieces that start after such a cut and lose their first words in both readings ("610–641", "645–715", "Becker").

`sentence-cap-v2` cuts at the sentence and paragraph starts found by planner v2's detector. If a sentence is still too long, it falls back to clause and then word boundaries, exactly as before.

Policy `mlx-b8d4-pause-v1-r3` is `r2` with this layout. `sentence-cap-v1` layouts are byte-identical to before on every retained plan.

Measured on the retained plans, counting later pieces that start inside a sentence:

| Book | Planner | v1 layout | v2 layout |
|---|---|---|---|
| Qualification book | v1 | 5 | 0 |
| Qualification book | v2 | 6 | 0 |
| Independent book | v1 | 8 | 3 (all clause cuts in over-long sentences) |
| Independent book | v2 | 6 | 1 (a clause cut) |

The planner module is bound in the runtime contract, so a planner change requires a new job.

## Single-word edge review (policy `mlx-b8d4-pause-v1-r4`, experimental)

Policy `mlx-b8d4-pause-v1-r3` accepts one missing word at a sentence-aligned opening or at a closing, because the rejection floor is two words. Policy `mlx-b8d4-pause-v1-r4` is `r3` plus `word_review_deletions: 1` in the edge checks:

- A single missing leading or trailing word now raises a flag and gets the second reading.
- If the second reading hears the word, the attempt is accepted.
- If both readings lack it, the attempt goes to review as `edge-word-missing`. It is neither accepted nor regenerated.
- Two or more words missing in both readings are still rejected (`edge-omission`) and regenerated.
- Inside a sentence, `r3` rejected a single confirmed missing word. `r4` reviews it instead, so the rejection floor of two words applies everywhere.
- Misrecognised words (substitutions) are not counted as missing. They keep `edge-uncertain`.

`edge-word-missing` means the words are probably missing. `edge-uncertain` means they are probably misrecognised. Neither covers pronunciation, which needs a listener.

`word_review_deletions` must stay below both rejection floors, so it can never reject. The r1 to r3 identities are unchanged.

The Phase 4A research records hold the offline measurements. They include a fixture authored and frozen before the rule was run. The main cost is review volume on books with footnote markers and chapter numerals. The ASR does not read those, so a reviewer will see them flagged.

## Spoken equivalence v2 (`spoken-equivalence-v2`, experimental)

`transcriber/narrator_equivalence.py` compares narration text with a transcript by what would be said aloud. No registered policy uses it yet. `spoken-equivalence-v1` (`narrator_lab_text.py`) and every policy that uses it are unchanged.

Phase 5D showed two faults of v1. It reports formatting as error ("everyone" and "every one", "4 thousand" and "4,000", "M." and "Monsieur"), which rejected 8 of 12 correctly read structured passages. It also joins "5:33" into 533, so the two numbers of a reference are never checked separately.

**Rule.** Every written token gets the set of ways it can be spoken. Two stretches of text are equivalent only if they share a spoken form. The same rule accepts formats and refuses values:

| Agree | Stay different |
| --- | --- |
| 1,914 / one thousand nine hundred and fourteen | 1564 / 1578, 320 / 3220, 15 / 50 |
| 1564–1578 / 1564 to 1578 | 1914–18 / 1914–80 |
| Chapter XXXVIII / Chapter 38 | Chapter 7 / Chapter 8 |
| 3 June 1914 / the third of June 1914 | the 7th / the 7 |
| 5 km / five kilometres | 5 km / 5 miles, $5 / £5, 5% / 5 |
| −5 / minus five | −5 / 5 |
| cannot / can't, it's / it is | can / can't, not / now |
| their / there | four / for (a number is never excused as a homophone) |

Abbreviations are expanded only where their context fixes the meaning: units after a number, "d." or "ca." before one, Roman numerals after a heading word or a capitalised name.

**Result.** `compare` returns located edits. `missing`, `extra`, `number` and `substitution` change what was said. `variant` is a similar-sounding spelling of a word that is not ordinary English, such as "Khusro" for "Khosrow". `narrator_lexicon.py` decides what is ordinary English: 13,660 words that 45 public-domain books write in lower case in at least 8 of them. An ordinary word heard as a similar one ("east" and "west") is always a substitution. The module decides nothing about acceptance.

**Known limits.** An inflected ending that speech hides ("claim the", "claimed the") is reported as a substitution. A name heard as a similar real name is a variant. "Often" heard as "off ten" is reported.

## Spoken-text presentation v2 (`spoken-v2` and `spoken-notes-v2`, experimental)

Policies `mlx-b8d4-spoken-v2-r1` and `mlx-b8d4-spoken-notes-v2-r1` differ from their v1 counterparts only in the presentation. They need the same planners, and the same note rules apply. No earlier policy identity, spoken text or plan changes.

| Source | Spoken | Condition |
| --- | --- | --- |
| `3` alone on the first line of a section | Three, (followed by the title or text) | 1–99 or a canonical Roman numeral; the planner must record the segment as a section start; text must follow |
| `1564–1578`, `1914–18`, `2:62–64` | 1564 to 1578, 1914 to 18, 2:62 to 64 | an en or em dash between ascending numbers, or a year shortened to its last digits |
| `1899-1902`, `4:131-137` | 1899 to 1902, 4:131 to 137 | a hyphen only between years or inside a verse reference, so scores, codes and telephone numbers stay |
| `(d. 664)`, `(b. 1203, d. 1256)`, `(c. 645–715)` | died, born, circa | inside parentheses, before a year; also `r.`, `ca.` and `fl.` |

**Bare section numbers.** Only the printed number is spoken. The plan records that a section starts, not whether it is a chapter, a part, a letter or a poem, so no such word is added. "Chapter" is spoken where the source prints it.

Breeze often drops a short opening number. In development renders of 12 openings the recogniser heard "1." never, "One." 7 times, "One…" 7, "One:" 9 and "One," 10 times. Adding the word "Chapter" was heard 12 times, but that is not what the book says. A dropped number is therefore still possible. The word-by-word checks (`risk-v3` and later) reject it and render again; `risk-v1` and `risk-v2` can miss it. Saying "Chapter" safely would need the EPUB's own structural markup in the sealed plan, which no plan schema carries yet.

**Safeguards.** A piece boundary never falls inside a changed expression, and a heading always stays with the paragraph after it. Sealed note markers are blanked before the rules run, so `1914–19183` with marker `3` is spoken "1914 to 1918". Every change is recorded with its source text and rule, and is checked again when a checkpoint is read.

**Limits.** Breeze can still misread a number that is presented well: "993 to 1002" failed in one of 12 development renders. Finding that is the verifier's task. Ranges with decimals, thousands separators or currency signs are left as printed.

## Literary parentheses (`spoken-v3` and `spoken-notes-v3`, experimental)

Breeze documents `(laugh)`, `(cough)`, `(clears throat)` and `(sigh)` as vocal commands. A short literary aside has the same form, and in the retained B8D4 book 2 of 15 single lower-case words in round brackets were not spoken. The third presentation keeps every `spoken-v2` rule and adds one, `literary-parenthesis`: the brackets become punctuation and the words stay.

| Source | Spoken |
| --- | --- |
| `full submission (islam) but had not` | full submission, islam, but had not |
| `he replied (sighing).` | he replied, sighing. |
| `(Laughs) You came back.` | Laughs. You came back. |

**What it changes.** A bracket on one line that holds one to three words, all in lower case, or a documented vocal command or a form of it ("Laughs", "clearing her throat") in any capitalisation.

**What it leaves alone.** Anything with a capital, a digit or inner punctuation: `(3:155)`, `(Success 48:4)`, `(circa 1538 to 1574)`, `(PBUH)`. Also longer phrases, list labels such as `(a)` and `(iv)`, brackets inside a word such as `person(s)`, and square brackets.

**Safeguards.**
- The sealed source, its hashes and its offsets do not change. Each edit covers a bracket, the spaces beside it and a full stop inside it, never a letter or digit, and is recorded with its source text and rule.
- A piece boundary never separates an aside from the word before it. Sealed note markers keep their own rule.
- Text that still contains a bracketed vocal command is refused before rendering. This happens only with nested brackets such as `((laughs))`.
- Earlier presentations are unchanged, and text without such a bracket is spoken exactly as under `spoken-v2`. In the retained book the rule touches 23 places in 22 of 544 segments and moves no piece boundary.

A deliberate vocal instruction would be a separate, sealed concept. It is not implemented, and no source text is ever read as one.

## BF16 quality profile (experimental, opt-in)

`mlx-bf16-spoken-v3-r1`, and `mlx-bf16-spoken-notes-v3-r1` for note-aware plans, put sound quality before speed. They run only when selected by name. The production route and every earlier policy stay as they are.

| Setting | Value |
| --- | --- |
| Precision | BF16 for every attempt and every regeneration round. There is no quantized fallback |
| Voice and sampling | B1 and the official Breeze values for prose and structured text: temperature 0.9, top-k 50, top-p 1.0, repetition penalty 1.1, guidance 1.0 |
| Presentation | `spoken-v3` or `spoken-notes-v3` |
| Layout and decode | `sentence-cap-v2` with the 60 s cap, `bounded-chunked-v1`, 1 GB buffer cache, no compilation |
| Sequence | at most 2,048 positions for prompt and output together |
| Retries | 3 attempts with seeds 7, 1007 and 2007, then review. Serial only |
| Verification | `risk-v3` |

**Verification is not qualified.** `risk-v3` met 5 of 8 criteria in Phase 5D.3 and made the same decisions on correct passages as `risk-v4`, which also failed, in Phase 5D.6. The owner allows it for this trial only. It misses many repetitions, and it sends correct passages to review. A finished job is therefore an experimental result, not a qualified audiobook.

**Sequence limit.** The official implementation stops at 2,048 positions. The installed MLX wrapper has no such check, and B1 alone takes 864 positions (164 for its text, 699 codec frames and one end frame). With the longest segments of the retained book that leaves 971 frames, about 78 s, which is more than the 60 s cap but less than the 1,500-token limit. The renderer now measures each prompt and lowers the token limit to what is left. Speech that reaches it is marked `token_limited`, which the verifier rejects. The attempt record keeps `prompt_positions` and `max_tokens`. Earlier policies are not limited, so their renders do not change.

**Physical check on BOBBY (16 GB), 2026-12-16.** Two very small books written for the test, plus one forced worst case. This shows that the profile runs and recovers. It does not qualify it for a full book.

| Measure | Result |
| --- | --- |
| Peak MLX memory, 53 s passage | 12.3 GB |
| Peak MLX memory, full 2,048-position sequence (end token suppressed for the test) | 12.3 GB, 82 s of audio, stopped at the limit and rejected |
| Breeze kept loaded during verification, plus the verifier | 7.6 GB plus 2.5 GB |
| Swap written | 0.02 GB in the uninterrupted run. 0.6 to 1.3 GB in the first render of the two other sessions |
| Time per second of audio | 2.1 s rendering and 0.4 s verifying |
| Killed while rendering, while verifying and after a saved attempt, then stopped on request | all resumed. Accepted passages, reviews and every audio file are identical to the uninterrupted run. No saved attempt was rendered again |
| Regeneration of the one passage in review | BF16 only, at most 3 attempts per round, no seed repeated, earlier attempts kept |

A regeneration round continues the attempt numbers. If the first round ended in review after one attempt, its two unused attempts come first in the next round.

**Brackets under BF16.** 36 sentences written for the test, 3 takes each way, read twice by the production verifier. A bracket counts if both readings show it lost or wrong.

| Bracket | As printed | Between commas |
| --- | --- | --- |
| Vocal words, `(sighing)` | 18 of 18 | 0 of 18 |
| Short asides, `(covenant)` | 9 of 36 | 1 of 36 |
| Scripture references, `(2:282)`, `(Luke 8:15)` | 25 of 27 | 6 of 27 |
| Dates, `(died 735)` | 6 of 27 | 5 of 27 |

`spoken-v3` covers the first two rows. Dates gain nothing from commas. The reference findings support a separate versioned presentation rule, not a change to earlier presentations.

`spoken-v4` and `spoken-notes-v4` add the approved punctuation-only rule for bounded parenthesized chapter:verse-shaped references, optionally preceded by a short capitalized title and optionally followed by a verse range. For example, `submission (3:155) but` becomes `submission, 3:155, but`. The rule does not identify the source as scripture, add words, or rewrite numbers. Existing range presentation still applies. Ambiguous forms, nested brackets, dates and authenticated note markers inside the reference are left to existing rules. The source and exact edit provenance are retained, and layout protects the reference. Select `mlx-bf16-spoken-v4-r1` with `sentence-chunks-v2`, or `mlx-bf16-spoken-notes-v4-r1` with `sentence-notes-v1`. The BF16 profile, risk-v3 and retry limits are otherwise unchanged. These remain experimental opt-in policies; previous policy identities and production defaults are unchanged. As with prior presentation changes, unfinished contract jobs need their creating checkout.

## Experimental listening preview (`transcriber/narrator_preview.py`)

A verified job can finish with dozens of passages awaiting review, and the normal route then refuses to assemble a book. That rule stays. The preview makes a separate file for listening, so nobody has to judge passages first.

```bash
python -m transcriber.narrator_preview --work-dir WORK --source source.json --plan plan.json --out NEW_FOLDER \
    --original-epub book.epub --ffmpeg /opt/homebrew/bin/ffmpeg
```

It needs a job in which every passage has been narrated, under a `risk-v3` policy. It writes three files to a new folder:

| File | Content |
| --- | --- |
| `EXPERIMENTAL-PREVIEW.m4b`, or `.wav` without `--ffmpeg` | the whole book, titled "EXPERIMENTAL PREVIEW (not qualified)". Accepted passages use their checkpoint. Each other passage uses a saved attempt, preferring a pass, then review-only, then rejection |
| `LISTENING-NOTES.md` | every unresolved piece with its time, in two lists |
| `preview.json` | the same with all findings, transcripts and hashes of the attempts and the audio |

| List | Meaning |
| --- | --- |
| Verifier-rejected passages | the selected attempt received a rejection disposition from the experimental verifier; this is not proof of a synthesis defect |
| Uncertain discrepancies | the selected attempt received a review disposition; this may be a recogniser error |

**It cannot pass for an accepted book.**
- It only reads the job, under the job's lock. It writes no checkpoint, review decision or marker, so the passages still await review afterwards and can still be regenerated or accepted one by one.
- Its folder must be new and outside the narration workspace, and its record has its own schema, marked `experimental` and not accepted. The library and delivery code do not recognise it.
- Nothing in the Workbench calls it. Mastering and delivery still refuse a book with open passages.
- The recorded verifier disposition determines the list. Full selected-attempt verification evidence is retained; no finding is labelled human-confirmed.
- Audio, notes and the sealed manifest are staged together in a temporary sibling directory, then the completed directory is renamed to the requested destination. Failed assembly does not publish a preview. A hard process kill can leave a hidden `.experimental-preview-*` staging directory, which can be removed after confirming no preview builder is active.
- Choose a destination outside any Audiobookshelf watched library. The CLI does not publish to Audiobookshelf; manually placing files in a watched library is outside its safeguards.

## Word-by-word verification (`risk-v3`, experimental)

Policies `mlx-b8d4-spoken-v1-r2`, `mlx-b8d4-spoken-notes-v1-r2`, `mlx-b8d4-spoken-v2-r2` and `mlx-b8d4-spoken-notes-v2-r2` change only the verification of their r1 counterparts. The code is in `transcriber/narrator_content.py`.

`risk-v1` and `risk-v2` look at runs of three or more words and at the two ends of a piece. A single missing word or a wrong number inside a piece passes, although the transcript shows it. `risk-v3` judges every difference that `spoken-equivalence-v2` reports, with the same recogniser and no new model.

| Verdict | When | What follows |
| --- | --- | --- |
| **accept** | no difference, or only a spelling variant of a name, or a stock phrase such as "Thank you." after the last word | the piece is used |
| **reject** | both readings show words missing, repeated or added, a wrong word or a wrong number; or three or more words in a row are missing or added; or the second reading lacks the first or last word | a new attempt, within the existing retry bound, then review |
| **review** | the readings disagree; a name sounds different; only a word ending differs; a small number printed against a word was not spoken | no new attempt, and never accepted automatically |

**Two readings.** Every piece is also read after the preceding accepted audio and before silence (the `risk-v2` probe). At the start of a clip the recogniser tends to supply a first word that was never spoken; with context it does not. The second reading never clears a difference found in the first: owner listening showed a real extra word that only the first reading contained. A piece whose duration, silence or length already fails is rejected without the second reading.

**Structured text** uses the same rules instead of the strict word match of `risk-v1`. Formats no longer reject it, and a wrong number still does.

**Reasons:** `words-missing`, `words-repeated`, `words-added`, `word-wrong` and `number-wrong` reject. `readings-disagree`, `name-uncertain`, `word-ending` and `reference-mark-missing` go to review. The attempt record keeps every difference, both transcripts and what was set aside.

**Contract.** These jobs use `fitbaus.narrator-synthesis-contract/v4`, which also binds the content, equivalence and word-list modules. Jobs under earlier policies keep v2, and saved v2 contracts stay readable. `risk-v3` is available only with serial execution; a batch size is refused.

**Known limits.**
- The recogniser often leaves out a repetition it hears, so repeated words are still missed in many cases.
- A short word such as "the" can be supplied by the recogniser in both readings.
- A piece goes to review when only one reading is wrong about it. More pieces need a person than under `risk-v2`.

**Held-out result (Phase 5D.3).** Six unused books, 506 recordings and 811 splices, with criteria fixed beforehand. `risk-v3` did not qualify and stays experimental.

| Measure | Result | Target | |
| --- | --- | --- | --- |
| Defective starts inside a sentence, detected | 160 of 160 | 90% | met |
| Correct sentence starts flagged at the first word | 1 of 305 (0.3%) | 0.5% | met |
| Omissions detected | 370 of 382 (96.9%) | 90% | met |
| Wrong numbers detected | 70 of 70 | 90% | met |
| Material substitutions detected | 172 of 180 (95.6%) | 90% | met |
| Repetitions detected | 73 of 150 (48.7%) | 90% | **not met** |
| Correct prose rejected or sent to review | 9 of 124 (7.3%) | 5% | **not met** |
| Correct structured text rejected or sent to review | 13 of 40 (32.5%) | 5% | **not met** |

Most false flags are words that sound the same ("Ink", "Inc"), numbers the recogniser joins ("328,336") and differences in only one reading. Changing the rules for these needs another test on fresh text. Faults already confirmed are kept as tests in `tests/test_narrator_fidelity_regressions.py`.

## Spoken equivalence v3 and same-defect corroboration (`risk-v3c`, Phase FR.3A, offline only)

The first full BF16 book (Frankenstein, 596 passages, `mlx-bf16-spoken-v4-r1`) finished with 537 passages accepted and 59 in review. The forensic audit found that many held passages differ from the text only in how the recogniser spelled a correctly spoken word. Phase FR.3A corrects two faults in the deterministic verifier. It adds no model, changes no existing policy, and is not used by any job.

| Module | Identity | Role |
| --- | --- | --- |
| `transcriber/narrator_equivalence_v3.py` | `spoken-equivalence-v3` | `spoken-equivalence-v2` plus five closed rules |
| `transcriber/narrator_content_v3c.py` | `risk-v3c`, corroboration `same-defect-v1` | `risk-v3` with v3 equivalence and same-defect corroboration |
| `transcriber/narrator_replay.py` | — | offline replay of a `risk-v3` job's retained verdict evidence |

**Equivalence v3.** The rules below come from English spelling. None is a list of words from one book. The word rules add forms to v2 units, but changed tokenization and alignment can change reported differences. There is no general monotonicity guarantee. There is no similarity threshold, phonetic key or new homophone group.

1. A standalone "O" (not "O." and not "O'") is the interjection "oh".
2. "Ay" followed by punctuation, the end of the text or another "ay" is "aye". "Ay" heard as "I" stays a difference.
3. "2d" and "3d" are the old spellings of "2nd" and "3rd", but only in explicit month-day or day-of-month date constructions, with adjacent capitalized month names or abbreviations and a valid day. A bare "the" is insufficient: historical currency and other ambiguous uses remain unresolved. The joined token contains ordinal forms only; an ASR transcript written as bare date digits can still be acoustically ambiguous.
4. Spelling variants:
   - a doubled "l" before "-ity" or "-ize" ("tranquillity");
   - the British verbs without a final "l" ("fulfil", "instil");
   - a small table of archaic spellings with an unchanged pronunciation ("nought", "shew", "gaol", "despatch").
5. Inflected homophones: the "-s" forms of a v2 homophone group ("airs" and "heirs") share a form only when every member's "-s" form is in the lexicon. This applies to 21 of 173 groups.

These stay differences: "residence"/"residents", "fishermen"/"fisherman", "assistants"/"assistance", "allusion"/"illusion", "pause"/"pours", and "two" heard for "too".

**Same-defect corroboration.** `risk-v3` rejects a difference of the first reading when any second-reading difference is `near` it. That test has two faults:

- it is inclusive, so spans that only touch count;
- it ignores what the difference is.

As a result, a wrong word was "confirmed" by a missing neighbour, and a missing word by another word heard in its place. `risk-v3c` confirms a first-reading difference only with a second-reading difference that reports the same defect:

- **Missing words:** exact shared reference positions are corroborated, with half-open spans and uncorroborated remainders retained separately. A shared omission can reject while the remainder is recorded as disagreement; second-reading-only remainder spans are evaluated separately.
- **Heard words** (wrong words, wrong numbers, added words): confirmed only when the other reading heard the same words, by spoken equivalence, at the same place. The two readings can describe one heard word differently, for example a junk word after "17" in one and "17" heard as that word in the other. The heard word makes them one defect.

A difference that is confirmed by neither reading goes to review as `readings-disagree`. A second-reading difference that confirms nothing is now always judged by risk-v3's second-reading rule: a missing first or last word rejects. Previously it was skipped whenever it touched an unrelated first-reading difference. Everything else is unchanged from `risk-v3`:

- the categories and thresholds;
- the long-run rule;
- reference marks and stock phrases;
- the rule that the second reading never clears the first.

The checks before the words (duration, silence, cap) are the same as in the production verifier, and a test keeps them equal.

**Scope and contract.** `risk-v3c` is not in `COMPONENTS` and no registered policy names it. `derived_policy` makes an unregistered copy of a `risk-v3` policy, for offline replay only. The new modules are not bound by any contract schema, and no bound module imports them. Every existing job identity and contract is therefore unchanged. Running `risk-v3c` in jobs would need:

- a policy revision;
- verifier dispatch in bound code;
- a contract schema that binds the new modules.

That is a later, separately qualified phase.

**Replay.** `python -m transcriber.narrator_replay --job DIR --plan plan.json --out report.json` reads JSON records only. First, `risk-v3` replayed over the stored transcripts must reproduce every stored verdict, every difference in both readings, every context kind, and the attempts and levels in each passage's checkpoint. Then n5's attempt loop runs over the retained attempts with `risk-v3c`. Each passage is classed as:

- **complete:** every needed second reading was made after the same context audio;
- **screened:** a stored second reading stands in for one that would have been made after other audio;
- **undetermined:** an attempt was never rendered.

**Frankenstein result (original FR.3A development replay, before FR.3A.1 hardening; rerun required).**

Fidelity is exact:

- 945 of 945 attempts reproduce their verdict and differences;
- 911 second-reading contexts were rebuilt with the stored kind (113 silence, 232 previous piece, 566 previous passage);
- all 596 passages reproduce their real outcome, attempts and layout level.

Under `risk-v3c`, 13 of the 59 passages in review would be accepted: 80, 206, 208, 227, 244, 315, 358, 384, 454, 473, 476, 477 and 564.

- Complete: 9 of them.
- Screened: 244, 315, 477 and 564, because a later piece or passage would have been read after other audio.
- No accepted passage changes.

Over all readings, v3 drops these differences and nothing else:

| Pair | Count |
| --- | --- |
| Oh/O | 55 |
| nought/naught | 16 |
| Ay/Aye | 13 |
| fulfil/fulfill | 6 |
| 2d/2nd | 6 |
| tranquillity/tranquility | 5 |
| airs/heirs | 1 |

Corroboration alone changes the verdict of 7 attempts and the outcome of no passage. Two rejections become review: in passages 92 and 105, the two readings heard different junk words.

**Context alignment.** The second reading hears only the last 6 s of the preceding audio, but its context text is the whole preceding piece or passage. Measured as a median, that text is 8.1 times the words that fit in 6 s. Over all 798 second readings made after real context audio, trimming the context text to the words that fit gave identical differences. No changed verdict was observed in that retained sample; this is not proof that other contexts are artifact-free.

The seam itself has a smaller effect: three second-reading substitutions at a piece's first word ("It" for "I", "and" for "When", "Ah" for "Oh"). They decided nothing. Edge verification is unchanged.

**Known false-negative risks, unchanged in `risk-v3c`.** In attempts `risk-v3` accepted:

- **33 second-reading-only differences decided nothing.** Under the second-reading rule, only a missing first or last word, or a repetition, counts. These 33 include 11 interior missing words and inflections ("friend"/"friends" at the end).
- **139 set-asides were rare-word variants.** These are similarity-based, inherited from v2. Most are names ("Safie"/"Safi"), but some are different English words absent from the lexicon ("cottagers"/"cottages", "conformation"/"confirmation", "preyed"/"prayed").
- **42 "Thank you" stock phrases were set aside.** 41 were in second readings.

A listening sample of these is the next step before any rule change.

**Tests:**

- `tests/test_narrator_equivalence_v3.py`: the documented failures, contexts where the rules must not apply, negative controls, and v2's whole equivalence corpus.
- `tests/test_narrator_content_v3c.py`: adjacency and different-content false confirmations, preserved `risk-v3` semantics, negative controls, and scope.
- `tests/test_narrator_replay.py`: a real fixture job, with complete, screened and unfaithful replays.

**Remaining uncertainties:**

- All of the above is replay over stored transcripts. The 4 screened passages and every later passage would be read after other audio.
- No listening has confirmed the 13. FR.2's answers are pending.
- Strict heard-word agreement sends rejections to review when two readings spell one junk word differently.
- The inflected-homophone and archaic-ordinal rules have only development evidence. FR.3A.1 narrows date handling and records partial corroboration; the full replay must be repeated before treating the earlier totals as current.
- Upstream resource integration and independent qualification remain separate work: assess NeMo normalization grammars and fixtures, Whisper spelling mappings, and UK MFA pronunciation data with pinned revisions and licenses. Do not adopt wholesale ASR normalization as a fidelity policy.
