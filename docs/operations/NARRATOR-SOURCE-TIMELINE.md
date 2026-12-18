# Narrator-derived source timeline (E.C.1)

Newly mastered Narrator books retain a private `source-timeline.json` beside the sealed book record and M4B. The normal assembly pass captures the exact 24 kHz PCM sample ranges of each segment, including the existing chapter pauses. The record binds the reviewed plan, original source digest, source text and offsets, checkpoint WAV digests, mastered book ID and M4B digest and byte count. It is sealed and size-bounded. Mastering validates segment order, complete coverage and agreement with the program duration and chapter boundaries before installing the output.

This is intended source text, not an observed speech transcript. Even an accepted checkpoint can contain mispronounced or omitted words. The ranges describe pre-encode PCM, not independently measured AAC playback positions. The artifact explicitly remains playback-unqualified. E.C.2 must qualify encoded playback timing, handle encoder delay and rounding, and convert to bounded transcript windows with explicit provenance. E.C.3 must validate remote audiobook identity and authorized publication before exposing the result to Read Along. Existing ASR model selection and precedence remain unchanged.

No additional synthesis, ASR, model loading, network delivery or audio format change occurs in E.C.1. The existing experimental preview route does not create a source timeline. Existing mastered books are not retroactively marked qualified and are not remastered automatically. A later reader must verify the timeline seal, exact plan and book identity, and actual M4B hash before use; mismatched or missing artifacts must not be used. Separate files are atomically written, not a multi-file transaction: an interrupted finalization can leave a partial output, so the book record and identity checks are still required.

Keep BOBBY's current narration workspace and running checkout unchanged. Physical playback qualification remains outstanding.

## E.C.2A: encoded timing and window candidates

On an idle Narrator host with the original configuration, FFmpeg/FFprobe on PATH and local mastered M4B, retained source/review/plan and timeline available:

```powershell
python -m transcriber.workbench.narrator_timing --job-id JOB_SHA256 > source-window-candidate.json
```

Run in a private directory and choose a new output filename (shell redirection replaces an existing file). The candidate contains private source text. The command reads the full M4B twice for integrity, rebuilds the reviewed plan and timeline, probes the single AAC-LC mono 24 kHz stream and first packet, requires a zero playback origin, 1024 priming samples marked to skip, and encoded duration within 24 frames (1 ms) of the PCM program. Unrecognized encoding or metadata is refused, not corrected by guessing. This checks container metadata and initial priming, not every packet, decoded alignment or device seek behavior. It uses integer half-up millisecond rounding and clips only the final rounding discrepancy; it never stretches the timeline. Five-minute candidate windows preserve chapter gaps and repeat the original segment text/identity across a window boundary rather than inventing word timing. Cues are not independently observed speech. Candidate schema is distinct from the ready ASR transcript; no ABS item/revision identity, publication authorization or playback qualification is claimed. No inference or network request occurs. Legacy mastered books without a retained source timeline are refused; do not remaster automatically.

E.C.2B remains physical qualification of encoded playback and seek alignment, including chapter transitions, first/last segment and window boundaries. E.C.3 must bind authenticated source/item/audio revision and content before converting any candidate into a served transcript. Keep the active BOBBY checkout unchanged.

## E.C.2B: reported physical timing qualification (2026-12-17)

The operator rebuilt the Harbour at Dunmore fixture (18 segments, seven chapters, 792 seconds) from retained TITAN checkpoints; its M4B was byte-identical to the original. Reported offsets were below 0.03 samples in measured decoded alignment, including chapter gaps and five-minute boundaries. Sixty accurate FFmpeg seeks were within 0.022 samples. Chrome's reported position matched captured audio within 5.3 ms; nine of 46 seeks appeared 3–19 ms late by the capture method, with cause unresolved. Alice's existing 2.9-hour M4B was compared read-only against its checkpoints (maximum reported offset 0.018 samples). Twenty inconsistent-identity cases were rejected; three deliberately consistently resealed cases (changed segment boundary, changed checkpoint fingerprint, delayed audio) passed the older metadata-only validator. The tested TITAN route passes the reported timing gate; BOBBY, ABS players, Trainer, Roku and other playback speeds remain unqualified. These results are operator-reported, not independently reproduced here.

## E.C.2C: checkpoint reconstruction and decoded integrity

The timing CLI now emits a v2 private candidate. It requires intact retained checkpoint audio and job metadata as well as the reviewed source/plan and local mastered M4B. Reconstruct all ranges from verified checkpoint sample counts and hashes; if a captured timeline exists, require exact equality. For a legacy mastered audiobook lacking the timeline, use `--reconstruct` explicitly:

```powershell
python -m transcriber.workbench.narrator_timing --job-id JOB_SHA256 --reconstruct > source-window-candidate-v2.json
```

This builds the timeline in memory; it never writes or replaces the original timeline, audiobook, checkpoint or project. A conflicting or corrupt existing timeline is refused, even with `--reconstruct`. A local M4B released from the workspace, missing retained checkpoints or missing source/plan cannot be reconstructed by this command. Run only against an idle workspace and write the candidate to a new private filename. No TTS, ASR, GPU, remote delivery or database modification is involved.

The additional decoded-audio gate makes a bounded temporary PCM decode (up to the existing approximately 4 GiB program limit, with bounded AAC tail allowance). It compares each one-second checkpoint block against the corresponding decoded samples using stride-four normalized waveform correlation (minimum 0.90 for nonquiet blocks), and checks quiet reference blocks and chapter pauses against a conservative decoded RMS ceiling. It tolerates at most 24 missing end frames or 1048 extra tail frames, never time-stretches or shifts the program. The report retains block counts and minimum correlation. This is a lossy-codec compatibility heuristic, not a cryptographic proof of acoustic alignment or word accuracy; repetitive or quiet signals may be ambiguous, and genuine speech can fail the threshold. A failed check blocks candidate generation; do not relax thresholds without physical evidence. Retained inputs, checkpoint identities and local audio are rechecked after decoding. Consistently rewriting every trusted record and audio is outside this integrity model. The new gate still needs physical qualification on retained real narration before publication.

E.C.2D will investigate retained verifier timing or measured sentence alignment and silence handling. Do not infer word timings from character counts. E.C.3 remains separately gated on authenticated source/item/revision and actual Read Along playback qualification.

## E.C.2D.1: retained piece timing

The existing narrator verifier retains recognized text, but discards the Whisper timing result. Accepted versioned synthesis checkpoints do retain their exact piece layouts, chosen attempt records and WAVs. Their verified sample counts permit deterministic piece boundaries without invoking inference. Legacy jobs and single-piece segments retain segment granularity. A piece is not necessarily a sentence.

Opt in to the private v3 candidate using `--piece-timing` (add `--reconstruct` for a missing timeline):

```powershell
python -m transcriber.workbench.narrator_timing --job-id JOB_SHA256 --reconstruct --piece-timing > source-window-candidate-v3.json
```

The v2 segment path remains the default. The v3 path preserves the E.C.2C decoded-audio gate, rechecks the accepted checkpoint and exact chosen attempt identities, verifies that the joined piece WAVs reproduce the committed WAV, and verifies complete contiguous source spans and untrimmed frame coverage. It keeps the original intended source text, not the recognized or presented text. Leading or trailing runs of at least 200 ms of exactly zero PCM samples are shortened only in the cue interval, leaving a 100 ms guard adjacent to nonzero samples. No audio is edited; low-amplitude nonzero samples are not classified as silence, and internal pauses are not removed. Piece ranges preserve the original untrimmed intervals and audio/source digests. Crossing a five-minute boundary repeats the cue text and preserves segment and piece identity. All candidate ranges and the candidate seal remain private; no device or word-level qualification is implied.

The candidate reports cue count, mean and maximum cue duration, count exceeding 15 s, and trimmed frames. Compare these metrics on retained jobs before choosing a finer alignment method. For remaining long pieces, E.C.2D.2 must measure sentence boundaries acoustically rather than allocate time proportionally to text. Do not change the existing verifier or BOBBY's active narration runtime just to collect timestamps. Real-speech qualification of the E.C.2C decoded-integrity gate remains outstanding.

## E.C.2D.2A: bounded offline sentence alignment pilot

The existing verifier did not persist timestamped words. Rather than alter the active Narrator runtime or require full-book ASR, test a bounded sample of remaining long multi-sentence pieces using an already prepared local Faster-Whisper model. Run only on an idle host, with the existing Faster-Whisper 1.2.1 environment, FFmpeg and FFprobe, and an existing prepared model directory containing the four files specified by `transcriber.model.MODEL_FILES`. No new package or model download is initiated. For example (PowerShell):

```powershell
python -m transcriber.workbench.narrator_sentence_timing --job-id JOB_SHA256 --model-directory PATH_TO_PREPARED_MODEL --sample-count 8 > sentence-timing-pilot.json
```

Choose a new filename in a private output directory. The report contains private recognized words and source sentences. The pilot first generates and verifies the existing private v3 candidate (including the full decoded-integrity gate), then selects up to 12 pieces longer than 15 seconds with multiple detected sentences, evenly spaced across eligible pieces. It uses the exact untrimmed retained checkpoint PCM slice, not a seek into the M4B. The local model is inventoried and hashed; package versions and inference settings are recorded. Recognition runs on CPU INT8, two threads, English, no VAD and no prior-text conditioning, with word timestamps. This is additional bounded ASR work, not a no-inference method; inference is never automatically run for the whole book. The model must already be present; the existing CPU engine and narration verifier contracts are unchanged.

A refined piece is a private measured candidate only if all normalized words match the original text in order, all probabilities meet the initial conservative 0.60 floor, all timestamp intervals are finite, ordered and contained in the exact piece, and sentence spans preserve source text. Source cuts use the existing sentence-aware planner; each interval uses the first and last recognized word timestamps, not character proportions. Recognition errors, spoken transformations, omissions, extra words and ambiguous timing retain the original whole-piece cue. The report includes per-piece evidence, measured/fallback counts, inference elapsed time, sampled audio duration and before/after cue duration statistics; timestamps are model estimates, not independently qualified sample-accurate boundaries. Original inputs, local audio, model identity and retained ranges are checked again. Nothing is published, and the existing v2/v3 candidates remain unchanged. The sample cap bounds audio work, not wall-clock execution time.

A separate physical pilot on TITAN must establish feasibility, compare retained-piece coverage, count refusals, review sampled acoustic boundaries and calculate CPU cost before deciding on production refinement. The strict matching/probability thresholds are pilot policy, not proven quality thresholds. BOBBY remains untouched. E.C.2C real-speech gate validation and device playback qualification are still outstanding. The `--piece-timing` argument registration bug in #234 is also corrected before parsing.

## E.C.3A: private authenticated revision binding

This read-only operator step can proceed independently of the sentence-refinement pilot. It generates a fresh private v3 accepted-piece source candidate from intact checkpoints and local mastered M4B, including the E.C.2C decoded integrity checks. It resolves the original delivery receipt/destination using the existing audit procedure, requires one explicitly identified Audiobookshelf item, and verifies the exact delivered M4B and original primary EPUB bytes using the authenticated audit. The ordinary canonical `abs-manifest-v1` playback revision is parsed from the same expanded item metadata; exactly one playback track must match the audited audio inode, byte count and zero offset. A difference of at most 1 ms between candidate and ABS duration is recorded, never silently retimed. Item metadata, playback manifest, destination and local M4B are checked again after the audit.

On the idle original Narrator host, use the same operator-configured source ID that the transcriber uses for this ABS server. For example (PowerShell):

```powershell
python -m transcriber.workbench.narrator_source_binding --job-id JOB_SHA256 --item-id ABS_ITEM_ID --source-id CONFIGURED_SOURCE_ID --abs-url http://ABS_HOST:PORT > private-bound-candidate.json
```

Choose a new output file outside the repository and delivery library. Authentication prompts are routed to stderr; stdout contains the JSON result only on success. The output contains private source text and must not be placed in a shared public directory. The sealed binding includes exact source/item/revision/track, book, project, plan, timeline and candidate identities, the remote byte-verification observations, source-address digest and observation time. The source ID still requires verification against the receiving transcriber's actual source configuration; an operator-supplied ID is not independent evidence of that mapping. The nested private candidate remains intended-source-text with accepted-piece timing. The binding is an observation, not permanent authorization: any eventual receiver must revalidate the authenticated source mapping, permissions, current revision and exact remote bytes. Neither the binding nor the candidate claims playback qualification or publication authorization. No server state, receipts, prepared transcription profiles or playback history is changed.

This step requires a full local decode and remote M4B/EPUB readback, with no ASR or GPU synthesis. Existing local audio released from the workspace, missing checkpoints, unindexed deliveries and missing/different/non-primary EPUBs remain blocked. Do not weaken the earlier gates, write to VEGA or modify BOBBY's active checkout. E.C.2C real-speech gate validation, E.C.2D.2B refinement decision, authenticated physical ABS verification and Read Along device qualification remain outstanding; E.C.3B publication remains disabled until the relevant evidence is established.

## E.C.2D.2B: reported physical results (2026-12-17)

The operator reports both retained TITAN books passed the decoded integrity gate (11,251 blocks, minimum correlation 0.964 vs 0.90), and the three previously consistently resealed cases were refused. Retrospective reconstruction reproduced the captured Harbour timeline exactly. This qualification is limited to current 64 kbit/s mastering. At 32 kbit/s or less genuine audio failed; the +12 dB gain limit approached the quiet-block ceiling. Keep the thresholds unchanged. A future gain-aware quiet check must separately protect intentional silence. All retained TITAN jobs were v1 single-piece, so v3 did not materially shorten cues. The strict sentence pilot refined 0/16 pieces despite reported 98.9% word agreement. An offline development alternative reduced average cues from 46.5 s to 10.8 s and accepted 64% of boundaries, with measured recognition wall time about 9 min per audiobook hour on two CPU threads. These are operator-reported development results, not qualification of the implementation below. The private original report and words remain on the operator host.

## E.C.2D.2C: frozen independent pause-boundary pilot

The new policy `unique-local-anchors-pause-v1` is a separate implementation of the reported boundary-level approach, not a reproduction of the operator's offline script. It requires a unique contiguous six-word normalized anchor (three words on each side), in both source and observed words, all six with finite ordered intervals and probability at least 0.60. The adjacent word gap must be no greater than two seconds. Search within 650 ms of the midpoint of the adjacent word timestamps, bounded by the outer anchor and the existing piece cue. Require exactly one interior quiet run of at least six consecutive 20 ms blocks with PCM16 RMS at most 184, entirely inside the outer anchor. Use the midpoint of the measured quiet run. Conflicting or nonmonotonic cuts, uncertain anchors and ambiguous/missing pauses are withheld. Retain all original text and the whole piece interval; accepted cuts split it into contiguous cues, while uncertain boundaries remain merged. A quiet run is acoustic evidence, not proof of a semantic sentence boundary. Model recognition mistakes away from a boundary do not invalidate the cut. No audio or synthesis settings change.

On idle TITAN, use the original sealed Alice development pilot report and the same local Small model and package versions. Freeze this revision before examining the fresh sample. Run exactly eight fresh eligible pieces, excluding the development report's piece identities, from the same retained book. Do not use the public text-free summary in place of the private original JSON:

```powershell
python -m transcriber.workbench.narrator_sentence_timing --job-id ALICE_JOB_SHA256 --model-directory PATH_TO_PREPARED_SMALL --sample-count 8 --exclude-pilot PATH_TO_ORIGINAL_ALICE_PILOT_JSON > alice-fresh-pause-pilot.json
```

Use a new private output filename; the report includes private words/text. The command validates the sealed development report's book, timeline, source-piece identity and sample inventory, excludes those pieces before deterministic distributed sampling and requires the same model and package versions. If eight fresh eligible pieces are unavailable it refuses rather than reusing development material. The original strict mode remains unchanged when the option is omitted. The new report includes policy constants, prior report digest, excluded pieces, accepted/withheld boundary evidence, cue durations and wall time. This is a bounded CPU pilot only; no full-book ASR or automatic publication. Verify every accepted boundary against the actual sentence transition, including the quiet run and adjacent speech, not just the existence of silence. Proposed frozen decision gate: zero observed incorrect accepted cuts on the eight fresh pieces, at least 50% reduction in mean cue duration including fallbacks, and reported runtime and coverage. A failed gate is not permission to silently tune on this sample or to mark the policy qualified. Record results separately; leave BOBBY, VEGA, existing audio and the 64 kbit/s integrity thresholds unchanged. E.C.3A is merged; E.C.3B still requires the qualification and explicit publication controls.

## E.C.2D.2C corrective retest

The operator reports that the frozen #237 qualification on eight fresh Alice pieces accepted 0/58 boundaries, yielding no reduction in average cue duration (48.66 s). This is a failed gate, not a pass. The observed Faster-Whisper word timings/confidences were NumPy float64 scalars, rejected by the exact Python type check. Diagnostic replay of the already examined report's JSON-native floats accepted 28/58 cuts, with average cues 10.81 s and all 28 reported correct under the predeclared physical checks; the 400 ms shifted negative controls were all reported caught. These are diagnostic results on exposed data and do not qualify the policy. Reported wall cost was 8.5 min per audio hour on two CPU threads. No thresholds were changed.

The corrective patch normalizes finite real numeric scalars (including NumPy floating scalars) to native Python floats, rejects booleans, strings and nonfinite values, and preserves the existing confidence, timing and acoustic thresholds in both strict and pause modes. Invalid live scalar evidence becomes null, never an accepted timestamp. No new runtime dependency is added. NumPy-specific tests require the existing inference environment; do not count skipped NumPy tests as coverage of the live regression.

For the fresh retest, use the original strict pilot and the original sealed failed pause pilot, in chronological order. The latter must reference the former's digest and exact excluded sample set. The command validates both reports, model/runtime identity and disjoint sample history, and records the cumulative exclusions and report digests. For any subsequent retest, include every prior examined pause report in chronological order. Never substitute a diagnostic replay for the original run report.

```powershell
python -m transcriber.workbench.narrator_sentence_timing --job-id ALICE_JOB_SHA256 --model-directory PATH_TO_PREPARED_SMALL --sample-count 8 --exclude-pilot PATH_TO_ORIGINAL_STRICT_JSON --exclude-pilot PATH_TO_ORIGINAL_FAILED_PAUSE_JSON > alice-fresh-pause-retest.json
```

Before inference, run the regression suite in the existing Heavy Transcriber environment with NumPy available and confirm the NumPy-specific tests actually run. Confirm 16 prior pieces are excluded and 179 eligible pieces remain, then freeze the corrective revision and the new eight-piece selection before inspecting results. Preserve the exact earlier criteria: zero incorrect accepted boundaries, at least 50% mean cue-duration reduction including fallback, actual adjacent-speech/pause verification for every accepted cut, and runtime/coverage reporting. Do not adjust the policy. Original files, model, VEGA and BOBBY must remain unchanged. Publication is still gated on qualification.

## E.C.2D.2C: reported corrective retest pass

On main d71df1b, the operator reports 35 tests passed with no skips, including all three NumPy tests. Both examined reports excluded 16 of 195 eligible Alice passages; eight new passages were frozen before inference. The corrected policy accepted 17/43 boundaries with zero observed incorrect accepted cuts, and mean cue length decreased from 50.36 to 16.12 s (68.0%, including fallback). Six of eight pieces refined; 11 of 25 resulting cues exceed 15 s. One section-break passage and one passage without a qualified boundary fell back. CPU wall time was 6.4 minutes per audio hour on two threads. The shifted negative control caught 16/17; one clipped short word was missed by recognition. All actual cuts reportedly had at least 240 ms of silence on both sides. This qualifies the frozen policy only on the tested Alice/legacy single-piece/Small/TITAN route; it does not guarantee semantic accuracy across books or versioned jobs. Keep thresholds frozen and preserve fallback. No new qualification research is planned. Full-book optional sentence refinement is separate from this bounded pilot and has not been implemented yet.

## E.C.3B.1: authenticated private staging and operator preview

The receiving Transcriber now has a separate, bounded SQLite store `narrator-source-staged.sqlite3` in its configured data directory. An explicit operator CLI stages only the bound v3 accepted-piece candidate generated by E.C.3A. It checks both seals, the operator-selected binding ID, configured source ID and canonical source-address digest, exact manifest/duration, piece ranges and regenerated windows. The receiver streams and hashes the exact remote mastered audio and primary EPUB with the supplied ABS credential, then rechecks the remote metadata before committing. The receiver does not independently reproduce the original local checkpoint/decoded alignment; the candidate is trusted operator input, not a signed attestation. Use a securely transferred bound candidate from the original host; never accept an arbitrary client-supplied artifact. Hashes detect inconsistent identities, not a malicious operator rewriting all evidence.

The receiver is a shell-only operation, not an HTTP upload endpoint. In the configured Transcriber container the CLI accepts the ABS credential on the first line of stdin and the private JSON bundle on the remaining lines:

```text
python -m transcriber stage-narrator-source --token-stdin --binding-id BINDING_SHA256
```

Use the exact original bound candidate and its binding_sha256. Keep credentials out of command arguments, logs and persisted files. The source URL in the binding must match the configured receiving source URL after existing SourceConfig normalization; a different alias is blocked rather than presumed equivalent. This initial receiver requires exact candidate/ABS duration equality; the previously observed allowed 1 ms binding discrepancy is refused, not silently retimed. Byte readback can be substantial; the existing protocol whitelist, bounded metadata and transfer timeout apply. The staging store caps logical retained window/provenance data at 128 MiB and 32 revisions; SQLite overhead is separate. The transaction inserts a complete exact-revision set or no rows, accepts exact retries and refuses conflicting data without overwriting. A newer observation of the same revision is a conflict unless the original bound artifact is identical. No automatic deletion, replacement or retirement is implemented.

For operator inspection of an exact staged window:

```text
python -m transcriber preview-narrator-source --item-id ABS_ITEM_ID --revision AUDIO_REVISION --start-ms 0 --end-ms 300000
```

Use the actual final window end for short books/windows. Existing interactive ABS authentication is the default; `--token-stdin` is supported. Preview checks current authorization/manifest and remote primary EPUB/audio metadata again, verifies stored window digest and contract, and returns an envelope with intended-source provenance and false publication/playback flags. It does not rehash the entire remote book on every preview, so upstream changes hidden from all metadata cannot be detected at that stage. Preview contains private text. No ASR model profile, job IDs, queue, supersession, summary/notation caches, playback history or existing prepared transcripts are touched. No paired-client endpoint or automatic selection is enabled. Physical receiver/ABS verification, production optional sentence refinement, explicit publication controls, and client integration are next. BOBBY and VEGA remain unchanged until operator deployment and qualification.

## E.C.3B.2A: optional full-book refinement

The bounded pilot remains unchanged. The original-host binding CLI now accepts an explicit `--refine-model-directory PATH_TO_PREPARED_SMALL` option. Without it, the existing v3 piece-timing operation is unchanged and runs no recognition. With it, the CLI builds the verified v3 base, then processes every eligible piece (longer than 15 s and containing a detected sentence boundary), using the frozen `unique-local-anchors-pause-v1` policy and the existing local-only CPU INT8 Faster-Whisper 1.2.1 adapter. Use the same prepared Small model and environment qualified on TITAN. Model identity and package versions are recorded; the CLI does not establish that a different model is qualified. No model downloads, GPU work, synthesis, remastering or automatic inference. Run on an idle host with intact checkpoints. Example:

```powershell
python -m transcriber.workbench.narrator_source_binding --job-id JOB_SHA256 --item-id ABS_ITEM_ID --source-id CONFIGURED_SOURCE_ID --abs-url http://ABS_HOST:PORT --refine-model-directory PATH_TO_PREPARED_SMALL > private-refined-bound-candidate.json
```

Progress is emitted to stderr, not to the private JSON output. Every eligible piece is attempted; uncertain or unsupported cuts preserve the original piece. A runtime or integrity failure aborts without emitting a completed candidate. This first full-book operation does not persist intermediate progress or resume interrupted inference. It rechecks local book/plan/checkpoints/model before returning the refined candidate. The v4 format retains the exact original piece ranges and base candidate digest, per-piece accepted cut evidence, model identity and frozen policy. Windows are reconstructed from original text slices and contiguous timing, not recognized text. The receiver reproduces the base digest and refined windows, checks ordered cut evidence and coverage, and retains compact provenance with the binding. It does not run inference or independently verify acoustic evidence; the trusted original host does that. Keep the original artifact privately for audit. Both v3 and v4 stage via the same authenticated operator receiver, with no publication or selection change. A different candidate for an already staged exact revision still conflicts: do not stage v3 first if you intend to stage v4 for that revision. No overwrite or automatic migration is introduced. Full-book processing and versioned-job support require physical verification; the prior eight-passage qualification is not proof of full-book correctness. The qualified sample cost suggests 6.4–9 min wall per audio hour on TITAN for eligible audio, excluding decode, verification and remote readback. No new dependencies or threshold changes. E.C.3B.2B adds explicit client publication separately.

## E.C.3B.2B.1: explicit publication and withdrawal

Publication is an operator decision for one staged binding and exact audio revision, not an automatic consequence of generation, staging or refinement. From the configured Transcriber container:

```text
python -m transcriber publish-narrator-source --item-id ABS_ITEM_ID --revision AUDIO_REVISION --binding-id BINDING_SHA256
```

The command uses the existing interactive Audiobookshelf credential flow (or `--token-stdin`). It validates complete contiguous staged windows, stored digests, configured source identity and binding, streams and verifies the current mastered audio and primary EPUB again, and atomically records a publication marker with the exact window digest inventory. An exact retry reuses the marker; conflicts do not overwrite it. A remote metadata change after the final check is not atomically preventable, so each subsequent request checks authorization and metadata again. The operator must review the staged candidate before publishing; the command does not establish physical playback correctness.

Withdraw an exact publication using the local shell, including when Audiobookshelf is down:

```text
python -m transcriber withdraw-narrator-source --item-id ABS_ITEM_ID --revision AUDIO_REVISION --binding-id BINDING_SHA256
```

Withdrawal removes only the publication marker. It does not delete staged windows, existing ASR transcripts, audio, EPUB, derived caches or listening progress. Repeated withdrawal is harmless for the exact staged identity. Concurrent explicit publish and withdraw operations are ordered by their final database transactions; avoid running them simultaneously. An in-flight response can already have been delivered before withdrawal, and client-side cached content must be cleared/rechecked by the client.

The new authenticated read-only API is described in [Transcript contract](../api/TRANSCRIPT-CONTRACT.md). Existing clients continue using their existing ASR path until they explicitly support the new envelope and selection policy. No ASR job is created, cancelled, superseded or relabeled by publication. The publication marker denotes operator authorization, not a playback qualification claim. Physical ABS verification and Trainer/Roku client checks remain pending. The original private preview command still works before or after publication and never implies authorization to serve a client.
