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
  - The text estimate cannot be exact, so the cap is enforced on actual audio. An accepted piece longer than 60 s causes a re-layout of its segment at the next level, where each level multiplies the rates by 0.85. Earlier attempts are kept.
