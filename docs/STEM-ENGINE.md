# Shared STEM recognition engine (S.2G.7A.1)

## Ownership and scope

The production deterministic mathematical recognition engine lives in `transcriber.stem`.
It is extracted from fitbaus-heavy-transcriber commit `b94dc789ad9086e3d6096ec4da7a1b9f824fd8f4`.
The production code and its tokenizer, AST, parser, explicit recognition, LaTeX and narration regression tests are carried over unchanged apart from package imports and extraction of the LaTeX command allowlist and validator into `latex_validation.py`. Research dictionaries, corpora and qualification experiments stay outside this package.

This is the first step of an ordered migration: Heavy Transcriber still contains its existing implementation until S.2G.7A.2 updates the pinned upstream checkout and replaces the duplicate modules with compatibility re-exports. During that transition, do not independently change the grammar in either repository. After migration, Transcriber is the sole source of truth.

## Contract

- `recognize_explicit(source)` parses a bounded complete expression.
- `recognize_narration(source)` returns recognized LaTeX and original character offsets.
- `recognize_window(window, following_window=None, preceding_window=None)` accepts validated `transcriber.contract.TranscriptWindow` instances and returns cue-local source spans with original timestamps.

The engine uses only Python's standard library and the existing transcript contract. It does not read audio, load models, query a library, access the network, render images, mutate transcripts, persist annotations or perform any work at import time beyond ordinary module initialization. No transcription profile is required by recognition. A partial-book window can be recognized independently. Optional neighbors preserve existing cross-window completeness safeguards; they do not authorize cross-window joins. A later integration must distinguish missing neighbor evidence from actual boundaries, ensure same-profile provenance, and bind output to the exact transcript digest.

Existing recognition semantics are frozen for this extraction, including deliberate abstention and known limitations. The policy tuple remains `explicit-notation-v9 / explicit-ast-latex-v8 / explicit-narration-v10`. No new annotation format, public API, database schema, rendering dependency, server scheduling, automatic enrichment or playback change is introduced.

## Qualification

Run the ordinary Transcriber test suite. The ported tests exercise the previous production grammar and strict parser, including cue boundaries and source offsets. Additional boundary tests check policy stability, partial-window recognition, validation limits and recognition with site packages disabled. S.2G.7A.2 must demonstrate Heavy Transcriber CLI compatibility and exact full-book annotation parity against the existing Measurement candidate (678 annotations, 411 unique PNGs) with identical renderer identity.

## Later phases

S.2G.7B: renderer ownership and resource isolation. S.2G.7C: bounded asynchronous window enrichment, caching and model-independent delivery. S.2G.7D: physical playback and resource qualification. Existing staged Large-v3 annotations remain unaffected.


## S.2G.7B.1: Renderer foundation

The shared renderer lives in `transcriber.stem.notation_render`, with isolated SVG preflight and raster normalization. The existing notation worker is copied byte-for-byte from Heavy Transcriber revision `da7406edca77ac6f83e21a5f241a78ab45f0ca9f`. The shared PNG structural validator is also used by staged visual and notation delivery. The production worker accepts batches of at most 16 formulas and retains the existing transparent off-white glyph policy. Restricted TeX is validated before Node execution; generated SVG is checked before Resvg rasterization, and PNGs pass isolated Pillow normalization and independent structural checks. At most one batch per Python process can run; a busy renderer rejects rather than queues additional work. Node's JavaScript heap limit is 384 MiB, each Node subprocess has a 60-second timeout, and each raster normalization has a 10-second timeout. These are not process-wide hard native-memory limits or scheduling guarantees.

The Docker image now bundles Node.js 24, the exact direct MathJax/Resvg dependency versions already used in Heavy Transcriber and Pillow 13.0.0. npm generates the dependency lock at image build time; renderer identity binds that lock and the unchanged notation worker bytes. Full transitive dependency pinning and cross-platform image parity remain to be qualified before automatic activation. Runtime rendering needs no network, model or audio. Release CI invokes a synthetic renderer smoke under network isolation, a read-only filesystem, a 768 MiB container cap and one CPU. It tests repeatability, distinct complete mathematical images, transparent backgrounds and expected glyph color. Ordinary host Python unit tests do not need Node or Pillow.

No renderer is started by server startup, transcription, playback requests or the health check. The release image grows, but ordinary service processes do not load Node or Pillow for rendering. S.2G.7B.2 will switch the Heavy Transcriber renderer to this canonical implementation, preserving its EPUB pipeline and explicit publication workflow. Resource measurements on VEGA, full-book parity and safe admission relative to ASR are still needed before automatic window enrichment. Do not loosen existing staged annotation admission or change the wire contract in this phase.


## S.2G.7C.1A: Window preparation and durable cache

Model-independent preparation accepts an exact ready job and same-profile adjacent windows, with book duration from the authorized manifest. The internal content-addressed key binds the source/item/revision, transcription profile, current canonical window digest, coverage, duration, known-empty/missing/boundary neighbor evidence, and recognition/rendering policies and renderer hashes. Missing neighbor evidence conservatively withholds annotations touching the relevant edge cue within one second of the window boundary; it is not equivalent to an empty ready neighbor. Later neighbor availability creates a different key. Source offsets and original timestamps remain exact. No cross-window joins. The local payload is not an imported full-book candidate or a public response.

Preparation recognizes at most 128 expressions per window, renders deduplicated formulas in batches of 16, verifies PNG and source-span provenance, and withholds ambiguous image identities. A 4 MiB canonical payload budget applies per window. Persistent SQLite cache holds up to 512 windows or 64 MiB of logical payload with LRU eviction and a bounded database page count; entries include an integrity digest and exact binding. Empty and deterministic missing-neighbor results may be cached. Render failures are not persisted as successful empty results. Cancellation checks occur between batches and before publication, but do not interrupt a running Node subprocess. No cache is created or worker scheduled during ordinary service use in this slice.

C.1B must integrate authorized ready-job selection and neighbor discovery, prioritize live ASR, run bounded preemptible rendering outside request handlers, and recheck transcript identity and authorization before delivery. It must define failure cooldown, resource admission and process-group cancellation before automatic activation. C.2 will expose profile- and digest-bound annotations to Trainer while retaining staged candidate support. Local cache payloads are never authorization grants. Full-book parity and VEGA resource qualification remain outstanding.


## S.2G.7C.1B.1: Preemptible notation worker

The supervised Linux worker accepts only bounded, exact transcript evidence over anonymous memory-backed input and returns a canonical bounded payload over anonymous memory-backed output. No ABS tokens, source URL, provider credentials, audio, persistent-cache path or model are passed. The worker runs in a private process group, inherits the caller's ASR worker-lock descriptor, installs a parent-death group termination guard and has a 90-second deadline with 100 ms cancellation polling. The parent validates exact binding, source spans and PNG structure again, and commits only under the caller's cancellation gate. The renderer's subprocesses stay in the worker's process group. Failed, cancelled and timed-out work is not persisted as a successful result. The worker uses a 4 MiB regular-file limit and the existing renderer's limits; the 896 MiB available-memory admission floor is provisional (768 MiB smoke container plus 128 MiB reserve), not a hard native-memory cap. Cache hits require no renderer process or memory admission. No service scheduling or request API is activated in this slice. C.1B.2 must acquire the existing shared worker lock, select authorized ready jobs and exact same-profile neighbors, implement bounded demand queue and cooldown, and cancel on foreground work, revocation or shutdown. Actual VEGA resource and preemption latency qualification remain required.


## S.2G.7C.1B.2: Authorized demand scheduling

A successful existing transcript GET offers a ready job and authorized manifest duration to the same dispatcher that owns live ASR. No source credential is retained or sent to the notation worker. The offer is best-effort; the response does not wait for recognition or rendering, and no whole-book or library scan occurs. Live jobs always have priority and cancel active notation. Notation runs before optional qualification and background ASR; an accepted notation demand can preempt these lower-priority operations. The existing interprocess ASR lock is held through evidence selection, worker execution and cache commit. Prepared jobs use only neighbors from the same parent; live jobs use only unique adjacent ready jobs of the same profile and revision, without mixing prepared/live sources. A missing or ambiguous neighbor remains missing evidence. New authorized demand can refresh the cache once neighbors arrive; no automatic reprocessing of the preceding window is scheduled yet.

Queue limit: 16 most recent demands, 120-second in-memory authorization lease, 128 recent job IDs, 30-second successful and 60-second failed cooldown. Duplicate requests coalesce; preempted work is retried within its lease when space permits. Pairing revocation and shutdown cancel queued/active work; publication rechecks the guard. Source authorization is obtained by the transcript request, not re-fetched during idle rendering. Cache entries are internal derived data, never authorization grants. C.2 must independently authorize delivery and resolve the exact current transcript and neighbor binding (including after revision changes, source access revocation, or a superior transcript becoming available). Existing staged annotation delivery remains unchanged. No new network endpoint, transcript schema or Trainer change. Resource floor and actual foreground preemption latency require VEGA qualification.

Pillow smoke uses get_flattened_data() on the pinned Pillow version. Docker's warning about HF_HUB_DISABLE_IMPLICIT_TOKEN is a false positive on a public boolean configuration flag; the security setting is intentionally retained without suppressing unrelated secret checks.
