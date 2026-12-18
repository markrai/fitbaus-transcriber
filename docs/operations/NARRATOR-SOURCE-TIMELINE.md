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
