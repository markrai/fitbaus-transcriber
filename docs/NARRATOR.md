# Narrator: private B1 reference foundation

The proposed local GPU Narrator is a separate ebook-to-audiobook workflow, not a change to Whisper transcription. The sole narrator identity is B1, a synthetic mature British male voice designed with Breeze TTS 2 during the Titan N.0A audition. The selected WAV is not a stock voice. A voice-design prompt and seed are not an identity guarantee across changing text.

## Private operator binding

Use the selected audition WAV and a UTF-8 text file containing exactly what the WAV actually says (including repetitions or corrections, if any). Verify that correspondence by listening before binding. The original audition text is not necessarily the spoken transcript. Keep both assets and the generated JSON outside the checkout. No weights, reference audio, or transcript are distributed with FitBaus.

From the repository root, using Python 3.12:

```powershell
python -m transcriber.narrator_reference bind-reference --audio "$env:USERPROFILE\Music\BreezeAudition\B1_mature_british_male.wav" --text "$env:USERPROFILE\Music\BreezeAudition\B1-reference.txt" | Set-Content -Encoding utf8 "$env:USERPROFILE\Music\BreezeAudition\B1-profile.json"
python -m transcriber.narrator_reference verify-reference --audio "$env:USERPROFILE\Music\BreezeAudition\B1_mature_british_male.wav" --text "$env:USERPROFILE\Music\BreezeAudition\B1-reference.txt" --profile "$env:USERPROFILE\Music\BreezeAudition\B1-profile.json"
```

This is an explicit local trust-on-first-use binding. The operator must select the accepted B1 reference; the software does not recognize a speaker from audio. The profile hashes exact audio and transcript bytes, pins the audition model and inference revisions, validates bounded PCM16 WAV and UTF-8 assets, and contains no local paths or text. Verification detects subsequent asset substitution against the trusted profile; it is not a signature or a proof of speaker identity. Protect the private profile and assets together. Neither command modifies its inputs or runs inference.

## Qualification and release boundary

- Original B1 audition: voice design, seed 7, CFG 4, native precision, standard eager inference. These are audition settings, not automatically the correct reference-conditioned settings.
- Next: use the isolated WSL2 Breeze installation and official reference-conditioned inference; establish a suitable reference length, exact spoken transcript, conditioning settings, continuity across passages, and sustained quality. Any derived reference clip must be reviewed and bound separately before use.
- Production synthesis is not enabled by this PR. The profile deliberately remains continuity-unqualified; no API or UI accepts synthesis jobs yet.
- Subsequent phases: shared bounded EPUB/PDF source preparation, durable synthesis checkpoints, verified text/audio alignment, chaptered M4B mastering and explicit Audiobookshelf import. No automatic re-transcription or replacement of existing books.
- Model licensing is research/non-commercial; review the official terms for weights and outputs before use. Do not bundle restricted weights or outputs. TTS dependencies remain separate from the existing GPU Whisper environment.

Official implementation: https://github.com/breezeblue-ai/breeze-tts
Model: https://huggingface.co/BreezeBlue/Breeze-TTS-2

## N.1 source preparation

From the repository root (Python 3.12), prepare a private reading-order manifest:

```powershell
python -m transcriber.narrator_source "D:\Private books\Book.epub" | Set-Content -Encoding utf8 "D:\Private books\Book.source.json"
python -m transcriber.narrator_source "D:\Private books\Book.pdf" | Set-Content -Encoding utf8 "D:\Private books\Book.source.json"
```

Choose separate new destination files; PowerShell redirection can replace an existing file. The command reads the ebook without changing it, writes the manifest to stdout only and runs no inference. Keep manifests private because they contain extracted book text. On PDF use locally installed, maintained Poppler `pdfinfo` and `pdftotext` on PATH (e.g. `sudo apt-get install poppler-utils` in the isolated Ubuntu environment). No dependency is downloaded or installed by FitBaus. PDF extraction uses a private temporary copy, bounded tool output and per-command deadline; it is not a PDF security sandbox, so only prepare trusted local documents.

EPUB reuses the existing archive admission, metadata, spine order and hardened XHTML parser. It retains punctuation, case, inline text, paragraph boundaries, headings, asides and captions; whitespace is normalized. Nonlinear entries, visual/foreign elements, hidden content, executable/non-narrative elements and complex layout are explicitly recorded for review. CSS is not interpreted. PDF accepts unencrypted selectable-text documents, preserves the extractor's page order and line breaks, and records blank pages instead of silently dropping them. Scanned-only documents, malformed extraction and mismatched page counts fail closed. No OCR or semantic chapter inference is attempted.

The versioned manifest records the source byte hash, section locators, text hashes, word counts, review findings, extractor identity and deterministic manifest hash. Spine entries and PDF pages are source sections, not guaranteed chapter boundaries. Metadata for PDFs remains unset pending a reviewed metadata workflow. The entire artifact requires review and is not qualified for synthesis. No browser upload route, GPU invocation, publication, original ebook modification or Whisper dependency change is introduced. Later phases must explicitly resolve omitted content and approve the narration plan before rendering.

## N.1B optional OCR preprocessing

For trusted local scanned or mixed PDFs, use the opt-in OCR path from Linux or WSL2. Install maintained OCRmyPDF 17.x, Tesseract with the desired language packs, and Poppler in an isolated environment. See [OCRmyPDF installation](https://ocrmypdf.readthedocs.io/en/stable/installation.html) and [cookbook](https://ocrmypdf.readthedocs.io/en/stable/cookbook.html). The ordinary native extraction path remains unchanged; OCR is never triggered automatically.

```sh
python -m transcriber.narrator_source --ocr --ocr-language eng "/path/to/book.pdf" > "/private/new-book.source.json"
```

Use a new output filename. OCRmyPDF is invoked in skip mode with the Tesseract engine, rotation and deskew, ordinary PDF output, no optimization, two workers and a one-hour overall OCR deadline. The source PDF is copied to a private temporary directory and never modified. The searchable derivative is temporary, with a 256 MiB admission cap and bounded diagnostic capture. The process group is terminated on timeout, failure or interruption. This is not a security sandbox or a total disk/memory quota; OCR tools can use additional temporary resources. Only process trusted PDFs. No native Windows OCR invocation is admitted in this phase.

Extract the original and derivative independently with Poppler. Page count and extractor version must match; all existing nonempty page text must match exactly or the operation fails. Newly recognized text and still-empty pages are explicitly flagged. A scanned-only PDF must yield some text. The manifest retains the original source hash and records the derivative hash, size, OCRmyPDF/Tesseract versions, language and settings. The derivative is discarded on completion; its hash identifies that particular run, not a promise of byte-identical OCR reruns. Every result requires human review. Mixed text/image content on a single page, language pack revisions, OCR accuracy and complex reading order need separate qualification. No OCR accuracy claims, GPU speech generation or deployment are made.

OCRmyPDF is an optional externally installed MPL-2.0 tool; no source or binaries are vendored. RapidOCR and other engines remain research candidates for N.1C.

## N.1C independent extraction qualification

Freeze manually transcribed ground truth before inspecting candidate extraction output. Use a representative private corpus of prose, multi-column pages, footnotes, STEM notation, tables and genuinely blank pages. Select all pages or an explicitly recorded sample. Compare candidates generated from the exact same source PDF or EPUB bytes; do not compare different editions or different PDF derivatives as if they were the source. Keep reference labels and source manifests outside the checkout.

Reference JSON example (replace the illustrative hash, page locators and text with independently verified values):

```json
{
  "schema": "fitbaus.narrator-extraction-reference/v1",
  "source_sha256": "0000000000000000000000000000000000000000000000000000000000000000",
  "source_format": "pdf",
  "sections": [
    {"index": 0, "locator": {"page": 1}, "category": "prose", "text": "Exact visible text in intended reading order."},
    {"index": 1, "locator": {"page": 2}, "category": "blank", "text": ""}
  ]
}
```

Indices are zero-based and increasing; PDF page numbers are one-based. EPUB locators must include the actual spine index, member and linear flag as in the source manifest. Categories are prose, columns, footnotes, stem, tables, blank and other. Blank labels explicitly assert no expected text; do not use them for unreadable or unreviewed pages. Include nonempty ground truth in every reference. Labels cover complete selected sections, not arbitrary excerpts.

```sh
python -m transcriber.narrator_qualification /private/reference.json /private/native.source.json /private/ocr.source.json > /private/new-qualification.json
```

Use only candidates successfully generated from the same original source. A scanned-only PDF may have no admitted native manifest; do not fabricate one. Compare one or more valid OCR candidates instead and record native extraction failure separately. The scorer verifies source, locator, manifest and section identities and reports case- and punctuation-sensitive character and word edit distances/rates after collapsing whitespace. Rates are fractions, may exceed 1, and are null where there are no reference units. It also reports missing/extra word occurrences as multiset differences (not edit-operation classifications), same-bag word reorder, completely missing text and unexpected text on blank pages. Per-category and aggregate rates are micro-averaged by reference units; blank-page insertions count in aggregate edits. It does not expose extracted text or local filenames in the report. The reference hash binds the exact label set; candidate manifest hashes identify the evaluated extraction runs. Reports are sampled evidence, not proof of entire-book fidelity or automatic approval. Even full exact matching remains REVIEW_REQUIRED and synthesis_qualified false. No model choice or thresholds are inferred from synthetic tests.

The scorer runs offline with the standard library, without OCR, GPU or server access. Limits: 128 labeled sections per reference, 16,000 characters per selected section, 500,000 characters per sampled text set, up to eight candidates. Use multiple independently frozen reference sets for larger corpora. Review source images alongside labels; score critical numbers, names, formulas and semantic order manually because edit rates alone do not guarantee narration quality.

N.1C physical qualification remains pending: obtain real native and Tesseract candidates on Titan/WSL2, evaluate the same labeled corpus with optional RapidOCR in a separately qualified adapter, record dependency and language-pack revisions, runtime and failure cases. The current production OCR path remains Tesseract only.

## N.2A reviewed plan and resumable research runner

Generate a review template, then inspect the actual book and every section/finding. Change each pending decision to include or omit and provide a reason. Blank/unextractable sections cannot be included. The operator must resolve skipped visual content, mathematical notation, OCR mistakes and layout questions before a real render; this initial plan supports exact extracted text only, not edits or pronunciation rewrites.

```sh
python -m transcriber.narrator_synthesis /private/book.source.json > /private/new-review.json
python -m transcriber.narrator_synthesis /private/book.source.json --review /private/reviewed.json > /private/new-plan.json
```

Use new filenames and keep private text outside the checkout. Plans bind source and review identities, record every omitted section, and partition included text into ordered exact spans of at most 800 Unicode characters, preferring sentence/paragraph boundaries where possible. This is a provisional research segmentation limit, not an established Breeze context or prosody limit. The renderer receives each span with outer whitespace stripped only. No automatic rewriting, hyphen repair, language selection or chapter inference is performed. Oversized unbreakable tokens or whitespace-only chunks fail closed.

The internal research runner accepts a verified private B1 profile and an explicitly identified injected rendering adapter. It rederives the plan before execution, creates a content-addressed private job directory, obtains a per-job OS file lock and validates every existing committed checkpoint before generating anything. Each 24 kHz mono PCM16 WAV is bounded, nonempty and non-silent; it is written atomically before its separate hash-bound completion record. An interrupted segment without a completion record is regenerated; a corrupt completed segment fails closed and is never silently replaced. Completed segments remain reusable across restart. A segment budget permits bounded research runs. Adapter identity is supplied by the trusted caller and must bind the implementation, runtime and synthesis settings; it is not independently attested in this phase. Per-job locking is not global GPU admission, and the 64 GiB committed-audio limit is not a whole-disk quota. Private working directories must be controlled by the operator.

The runner is deliberately not exposed as a production synthesis CLI/API. CI uses an injected deterministic fake renderer; no Breeze weights or physical reference are needed. Actual reference conditioning, GPU worker lifecycle and shared GPU scheduling, voice continuity acceptance, speech fidelity and pronunciation QA, master audio and M4B assembly are subsequent gates. A completed research job is not a listening-qualified audiobook, and no publication path is introduced.

## N.2B actual Breeze research adapter

Use the existing isolated Linux/WSL2 Breeze audition environment (not the Whisper environment). The adapter calls the pinned upstream runtime directly, using reference-conditioned Voice Clone, seed 7, CFG 1 (the upstream plain-clone default), native BF16, eager attention, all fast stages disabled and the upstream repetition penalty 1.1. These are provisional reference-conditioning settings, not the original voice-design CFG 4 settings. No alternative voice design, cloud request or automatic download is introduced. The runtime is lazy-loaded once per research invocation and reused across its new segments.

Before use, verify the exact spoken B1 reference transcript by listening, bind the selected private audio/profile as documented above, and verify that the installed model is the audition snapshot at the pinned model revision. The local content inventory includes all checkpoint files including the audio tokenizer; its hash is an operator trust-on-first-use binding, not proof of upstream revision. Keep model assets immutable. The inference checkout must be at the exact audition Git commit with no tracked modifications or nonignored untracked files. The checkout, installed packages, model and private profile are trusted local operator inputs; this is not a sandbox or package attestation. The adapter identity includes its own source, model bytes, pinned revisions, fixed settings, installed distribution versions and GPU/runtime identity, not a guarantee of bitwise reproducibility across driver changes.

```sh
python -m transcriber.narrator_breeze model-identity /private/breeze-model
```

Save the resulting model_sha256 privately. Use the verified source, explicit section review and generated plan, the actual B1 private assets and the existing checkout:

```sh
python -m transcriber.narrator_breeze research-run \
  --source /private/book.source.json --review /private/reviewed.json \
  --plan /private/plan.json --profile /private/B1-profile.json \
  --reference-audio /private/B1_mature_british_male.wav \
  --reference-text /private/B1-reference.txt \
  --breeze-checkout /private/breeze-tts --model /private/breeze-model \
  --model-sha256 YOUR_VERIFIED_MODEL_SHA256 --work-dir /private/narrator-work \
  --max-new 1 --accept-research-license
```

Explicitly acknowledge the research/non-commercial license only after reviewing the terms. Each invocation admits at most 16 new segments and returns a research-only checkpoint summary. Use one new segment for initial physical qualification; repeat the same command to resume. Reference assets are copied into a private temporary directory and reverified before use; the originals are not modified. Upstream offline flags are set before inference imports; no remote checkpoint identifier is accepted. The adapter checks prompt shape and observed codec-step budget against the pinned 2048 sequence and 1500 generation limits, and rejects limit-reaching or invalid audio instead of committing it. These checks are conservative, not proof of complete or correct speech. The full B1 audition reference may exhaust context for some passages: if so, stop and qualify a shorter excerpt with its exact transcript rather than silently changing the reference or splitting already-bound checkpoints.

Physical CUDA execution, voice identity/continuity, output fidelity, long-form quality, global GPU coordination and worker termination remain pending. Do not run concurrently with a Heavy Transcriber batch or other GPU-intensive jobs. Run only as a dedicated local research process; no production Workbench endpoint or publishing path is enabled.

## N.2C shared GPU ownership and batch worker lifecycle

The Heavy Workbench UI no longer reserves the GPU at launch. A validated transcription batch acquires the shared reservation before starting a dedicated spawned Whisper worker. The Breeze research CLI uses the same reservation through its existing process supervisor. Windows uses LOCALAPPDATA/FitBaus/gpu; WSL2 resolves the same Windows user's LOCALAPPDATA via Windows interop and wslpath, failing closed if unavailable. Native Linux uses ~/.local/state/fitbaus/gpu. Reservation acquisition is atomic directory creation, independent of repository and work directories. Do not redirect LOCALAPPDATA or use different Windows users for the two workloads.

The Heavy parent retains its existing Audiobookshelf authentication, download/decode, checkpoint and publication responsibilities. The child receives bounded PCM and book-relative times over a private multiprocessing pipe, calls the unchanged Large-v3 FP16 engine and returns bounded JSON cues. No book credentials are passed in the worker protocol. The model is lazy-loaded once in the child and retained across windows and books in the batch. Every batch (including a fully cached batch) holds ownership through its enrichment and publication steps. A second workload is rejected, not queued. The idle Workbench can remain open while Breeze is running; a Heavy start request during a Breeze reservation returns conflict.

On ordinary batch completion the parent closes the pipe, waits for worker exit, and releases ownership only after exit is confirmed. Inference and pipe exchange have a 20-minute per-window deadline including first load/download; failed or timed-out workers are terminated and reaped before release. Shutdown waits ten seconds for orderly exit and then uses bounded termination/kill waits. If exit cannot be confirmed or reservation release fails, the reservation remains unavailable and cleanup diagnostics are recorded. No failed window is committed by the GPU worker; existing checkpoint ownership remains with the parent. Closing the browser tab does not stop a batch. On normal UI shutdown the batch thread is allowed to finish. This is not whole-process-tree containment, an OS-wide GPU scheduler or protection against older launchers, custom scripts, unrelated GPU applications or other users.

Inspect ownership from either environment:

```sh
python -m transcriber.gpu_ownership status
```

A killed parent/supervisor or ambiguous reservation remains locked. Never infer staleness from a PID alone (Windows and WSL PID spaces differ). Inspect both environments and GPU activity, ensure the old supervisor and all inference processes have exited, then manually remove only the reported gpu-reservation directory after verifying its contents. No automatic stale-lock stealing.

One case is provable: a reservation made during an earlier start of this system cannot belong to a running process. Each reservation records the platform, the host name and a boot identifier that no clock affects: macOS `kern.bootsessionuuid`, or the Linux kernel `boot_id`, which under WSL identifies the WSL virtual machine's start.

`python -m transcriber.gpu_ownership recover` releases a reservation only when all three hold:
- it records the same platform and host as the system running the command;
- it records a boot identifier;
- that identifier differs from the current one.

Recoveries are serialised by a lock. Timestamps are not used, because clocks can be stepped (WSL steps its clock after the host sleeps), and neither are process IDs. Recovery is never automatic.

In every other case the command changes nothing and refers to the manual steps above. That includes:
- reservations written before boot identifiers were recorded;
- native Windows, which has no boot identifier here.

The repository tests exercise spawned fake-worker reuse, contention, normal exit, failure and a blocked-request timeout. Actual Windows/WSL atomicity, real Whisper exit and VRAM reclamation, B1 CUDA execution and voice continuity still need physical qualification on Titan. A completed fake-worker test is not physical GPU evidence.


## N.2E.1 local Narrator preview interface

The native Windows Heavy Workbench now links to a separate Narrator page at /narrator. It is a local research preview, not a hosted service or a completed audiobook generator. The hosted Workbench does not expose these routes. No new Python dependencies are installed. Existing ABS login and Heavy startup are unchanged.

Before launching heavy.bat, configure the actual isolated WSL2 Breeze environment and private B1 binding already used for N.2B. Create a private JSON file outside the repository at %LOCALAPPDATA%\FitBaus\narrator.json, or set FITBAUS_NARRATOR_CONFIG to its absolute Windows path. Example (replace every illustrative path, distro and model hash with the verified local values):

```json
{
  "distribution": "Ubuntu",
  "python": "/home/operator/breeze-env/bin/python",
  "breeze_checkout": "/home/operator/breeze-tts",
  "model": "/home/operator/breeze-model",
  "model_sha256": "REPLACE_WITH_VERIFIED_MODEL_SHA256",
  "profile": "/mnt/c/private/B1-profile.json",
  "reference_audio": "/mnt/c/private/B1_mature_british_male.wav",
  "reference_text": "/mnt/c/private/B1-reference.txt",
  "work_dir": "C:\\Private\\FitBaus"
}
```

All Linux paths refer to the same WSL2 distribution. The work_dir is an absolute private Windows directory accessible through WSL; the app creates a dedicated fitbaus-narrator-preview child. Do not point it at a checkout or an existing production checkpoint store. Protect it because it contains private ebook text, reviews and audio. The config is operator-controlled, never supplied by HTTP. The UI checks the config shape only; actual checkout, model, reference and CUDA verification are performed by the existing Breeze research CLI. No license acknowledgement is inferred by setup.

Launch heavy.bat, log in as usual, open Narrator, choose a trusted EPUB, extract, select one section and review the complete displayed text and findings. The preview plan explicitly omits every other section. Select both acknowledgements and generate one new exact-span segment. Listen to the WAV and compare the displayed spoken text. The same section can be reviewed again to generate its next segment. If the process exits without success, it does not expose unverified audio; rerun after checking the runtime and GPU ownership. Reselecting the same ebook and section after a Workbench restart reuses verified durable checkpoints when the exact plan and adapter identity match. Browser state itself is not durable.

The Windows bridge invokes the existing Linux research CLI with an argument vector, not a shell command. It never acquires a second reservation: the CLI supervisor owns the existing shared Windows/WSL GPU reservation. The UI does not terminate the WSL client or release locks. Normal Workbench shutdown waits for the non-daemon preview worker. Browser cancellation, forced termination, wall-clock timeout, PDF uploads/OCR controls, full-book mastering and publication are deliberately excluded. A failed or stuck GPU process requires the existing conservative inspection procedure. Only the current verified WAV is served; the browser cannot request filesystem paths.

Physical Windows/WSL execution, GPU contention and B1 continuity remain unqualified until tested on Titan. CI fixtures exercise source review, input identity and checkpoint admission without requiring private model files. The model terms remain research/non-commercial; this does not enable public synthesis or distribute assets.

## N.2E.3 consecutive preview listening

A reviewed section now accepts a bounded budget of one to four new segments per run (UI defaults to four). The existing research CLI generates them sequentially in a single supervised process, reusing the same model and the exact same plan/adapter identities. This is not simultaneous batched decoding. Existing N.2E.1 checkpoints remain compatible; omitted budget defaults to one for existing clients. Generation settings, source segmentation, reference binding, and license acknowledgement are unchanged. After a successful run, choose any completed segment, navigate previous/next, or optionally play consecutive segments. Each requested WAV is independently checked against its retained job and checkpoint; incomplete or invalid audio is not served. Playback is separate clips, not mastered or gapless chapter audio. Progress reflects completed segments after the research process exits, not real-time GPU progress. No automatic full-book generation or forced cancellation.

Upstream research context: Breeze's long-form guidance (https://github.com/breezeblue-ai/breeze-tts/issues/25) favors coherent longer passages, stable reference/transcript/settings and plain cloning as a baseline. The official README recommends eager inference for lower VRAM and describes optional batched inference and fast paths separately (https://github.com/breezeblue-ai/breeze-tts). An independent audiobook project (https://github.com/cporcellijr/epub-to-audiobook-chatterbox) reports Whisper-based speech verification and retry. These reports are design inputs, not qualification of our pinned runtime or B1. Test consecutive passages on Titan before changing any synthesis settings; measure exact speech fidelity, boundary prosody, audible speaker drift and resource use. No external code imported.

## N.2E.4 end-to-end audiobook creation

The Narrator page now creates a complete audiobook from one EPUB in a single operator action. Select any eligible sections (each becomes an M4B chapter in reading order), confirm the section review and the research/non-commercial license acknowledgement, and press Create audiobook. The batch loop reuses the existing research CLI through the same supervised bridge: up to eight new segments per invocation, same plan/adapter/reference identities, no settings changes. Completed checkpoints are committed per segment and resume across invocations, restarts and re-creation.

Progress reports overall and per-section completed/total segments with elapsed and estimated remaining time (wall-clock including pauses; unknown until the first segment completes). Pause takes effect at the next segment boundary; the WSL synthesis client is never terminated and locks are never released by the UI. Cancel stops after the current invocation and preserves completed checkpoints; creating again resumes the same job when the plan matches. Assembly runs only after every planned segment completes.

Assembly concatenates verified checkpoint WAVs in reading order, applies one linear-only global peak gain capped at -3 dBFS (quiet programs pass through untouched; no dynamics processing), inserts a fixed one-second pause between chapters, and muxes a single AAC 64 kbps mono M4B with chapter markers, book title/author and the EPUB's declared cover image when present. The finished book is served as verified bytes from the private work directory; the browser cannot request filesystem paths. No Audiobookshelf publication, no Whisper re-verification and no inference changes are introduced. B1 remains the only voice.

## N.2E.5 Narrator workspace refinement

The local page now extracts on file selection, shows book metadata and embedded cover, defaults to eligible sections selected, and keeps creation controls separate from collapsible chapter review and preview. Changing source or selected chapters invalidates the corresponding review acknowledgement. EPUB navigation labels and heading fallbacks are presentation metadata only; the existing source manifest, narration plan and checkpoint identity are unchanged. Spine sections are still the unit of selection, not arbitrary anchor-level subdivisions. The job panel distinguishes pausing/cancelling from stopped states at invocation boundaries; progress is batch-granular and ETA approximate. Assembly now writes PCM incrementally in two verified passes, preserving reading order and applying the existing global peak ceiling. M4B hashing and HTTP delivery are streamed with single-range support. This retains the existing peak policy, not integrated loudness mastering. Persistent library and unfinished-job discovery, per-segment live progress, complete-chapter playback during synthesis, and loudness mastering remain follow-up work. No inference settings or license gates changed.

## N.2E.6 Completed audiobook library

My Audiobooks discovers finished local M4B records in the existing private workspace, including records created by earlier releases. No database, migration, re-synthesis, or source upload is necessary for finished books. The list validates bounded sealed metadata, digest-shaped job directory identities and the recorded file size; every playback/download separately checks the complete M4B digest before streaming. A list entry is not proof that audio is untampered until opened. The scan examines at most 512 directory entries and reports truncation or rejected records. Only the current configured workspace is scanned, no arbitrary paths or external publication. Re-muxing uses a temporary M4B and replaces the final file only after successful encoding and hashing; interruption between audio and metadata replacement fails closed. Unfinished-job restoration without re-upload, library deletion, cover thumbnails and loudness mastering remain separate work. Existing checkpoint and license requirements are unchanged.

## N.2E.7 Saved audiobook projects

Starting an audiobook now retains its original EPUB and sealed selection record in the private workspace under projects/<project_id>. Saved Projects lists up to 512 retained records, including completed projects. Restore rechecks the original EPUB hash, re-extracts the exact source manifest and recomputes the original plan before restoring the selection. It never launches synthesis or marks review/license boxes checked. Press Create audiobook after reviewing and acknowledging to resume using the existing runtime's verified checkpoints; a changed model/reference identity can select a different synthesis job. Restoring a project scans the bounded local narration store and verifies the complete contiguous checkpoint prefix against the restored plan before displaying saved progress, per-chapter progress and Resume audiobook. Changing section selection removes the matching resume presentation. The resume operation binds the saved job identity and refuses a changed runtime/model/reference rather than silently starting another job; the synthesis supervisor independently revalidates every checkpoint. Ambiguous or corrupt matching progress is not presented as resumable. A fully synthesized but unmastered job can resume mastering. Review, license and delivery approvals remain explicit. Earlier jobs without a saved project record still require their original EPUB once. Original EPUBs remain private and retained until manually removed; no automatic deletion or migration. Failed restoration does not replace the current source. No model, audio checkpoint, GPU reservation or publication changes.

### Finish with completed chapters

For a stopped or restored incomplete audiobook, Use completed chapters selects only fully checkpointed chapters. Review the selection and renew the license and optional private delivery approvals, then choose Finish audiobook. Deselecting incomplete chapters manually also offers this action when all remaining chapters are complete. Recovery rederives the original and selected plans from the exact source, checks each selected segment's full text/span identity and verifies the original audio and completion marker. The strict-subset plan receives a separate normal synthesis job identity with the original adapter and reference identities; verified audio is copied into atomic checkpoints for that plan, not re-rendered. Existing target checkpoints must match exactly; conflicting audio fails closed. The original project and all of its checkpoints remain unchanged. The recovered job is assembled and delivered through the ordinary verified mastering and optional private Audiobookshelf workflow. No WSL inference or GPU reservation is required. The original complete EPUB is retained for any explicitly approved bundle transfer, including omitted chapters. Additional disk space for the recovered checkpoints and mastering input is required. This action does not retry failed synthesis or automatically omit license text.

## N.2E.8 Live checkpoint progress

The Workbench opts in via a scoped WSL worker environment variable; the checkpoint layer (not the content-hashed Breeze adapter) emits a bounded, flushed progress event after retained-checkpoint verification and after each durable new checkpoint. The Workbench consumes those events while the worker is still running, binds them to the current plan/model/job/adapter, verifies the latest committed checkpoint, rejects regressions, and reconciles the final completion report. A progress observer failure is reported only after the supervisor has exited; it cannot terminate a running GPU worker. Audio duration reflects committed frames and ETA uses new segments and active batch time rather than dividing by already-retained segments. Pause/cancel remain safe batch-boundary operations; no inference settings, checkpoint identities or license gates change. Live-progress runs fail closed on noncontiguous retained checkpoints because the UI represents an ordered prefix. Physical Windows/WSL pipe forwarding and latency still require Titan validation.

## N.2E.9 Integrated loudness mastering

After memory-bounded assembly and its existing PCM peak ceiling, FFmpeg measures the complete mono program using integrated loudness and true peak. A single linear gain targets -19 LUFS, capped at +12 dB and constrained by a -4 dBTP pre-encode target (1 dB headroom). No compression, per-segment gain jumps or dynamic loudnorm processing are applied to the final audio. The encoded AAC M4B is measured again; if true peak exceeds -3 dBTP, one lower-gain retry is allowed, otherwise mastering fails before replacing the previous audiobook. Extremely short or gated material with unmeasurable integrated loudness receives no positive gain. A peak- or gain-limited book may not reach -19 LUFS; actual encoded loudness is retained and displayed, not a claim of exact target attainment. Version 2 sealed records contain measured input/output and applied gain; version 1 records remain readable. Original verified WAV checkpoints, chapter pauses, cover, metadata, B1 adapter and GPU ownership remain unchanged. Re-creating an existing project remasters from verified checkpoints without re-synthesizing when the synthesis identity still matches. Full Titan audiobook listening and performance qualification remain outstanding.

## N.5A Private Audiobookshelf delivery

Optional direct transfer is disabled by default. On Titan, set FITBAUS_NARRATOR_ABS_PRIVATE_LIBRARY to an existing absolute Windows path (including a UNC share) mapped to the root of a dedicated Audiobookshelf book library restricted to authorized private non-commercial research use. Do not point it at a general/shared/public library, repository, Narrator workspace, drive root or linked folder. The operator must arrange the share and library access before launching heavy.bat. The application never creates a library, changes ABS permissions, sends ABS credentials, or guesses a destination. In My Audiobooks, choose Send to Audiobookshelf, confirm private research use and transfer rights, then Send M4B. The source is bound to the selected sealed book version and verified; transfer streams to a same-directory .partial file, flushes and verifies its digest, then promotes it without overwriting existing files. The filename is stable per synthesis job; a different mastered version at that destination is a conflict, not an automatic replacement. Exact repeats are idempotent. No automatic retry, public sharing or synthesis. The file becomes discoverable via ABS folder watching or a manual/periodic scan; delivery success is not a claim of successful ABS indexing. See https://audiobookshelf.org/docs/documentation/libraries/book-library/directory-structure/ and https://audiobookshelf.org/docs/faq/server/. A crashed process may leave an unrecognized .partial file for operator cleanup. Windows SMB rename, permissions, scanner behavior and actual Titan-to-VEGA transfer require physical qualification. The copy is synchronous and blocks Narrator actions until it completes; no GPU workload is started.

## N.2E.10 Segment-boundary pause and assembly scratch cleanup

Physical qualification on Titan measured roughly 100 seconds of synthesis per 800-character segment, so a pause or cancel that waited for the end of an eight-segment invocation could take more than twelve minutes. Pause and Cancel now also write a stop-request marker beside the job's private plan inputs; the WSL checkpoint loop checks it before starting each new segment and exits normally, so the request takes effect after the segment currently being synthesized. Every committed checkpoint remains verified and reusable; the worker is still never terminated and the GPU reservation is still released only by its supervisor. The marker is cleared before each invocation. If it cannot be written, the previous batch-boundary behaviour applies. The marker is read by the checkpoint layer, not the content-hashed Breeze adapter, so existing adapter, job and checkpoint identities are unchanged. A pause that lands before the first new segment of an invocation is a clean stop rather than a failure.

Assembly no longer retains the uncompressed program WAV (about 172 MB per hour of audio) beside the finished M4B. It is mastering input only and is rebuilt from verified checkpoints on every assembly or remaster; it is removed after both successful and failed mastering. Records from earlier releases are unaffected; their leftover program.wav is removed the next time that book is re-created.

### Unified local Workbench

The native Workbench serves one document with Transcriber and Narrator modes. Open `/` for Transcriber or the existing `/narrator` URL for Narrator; switching modes changes the URL without replacing the document. Both workflows retain their form state and keep reporting server-side activity. Visual review remains a separate Transcriber tool. The hosted Workbench renders only its existing Transcriber interface. The local authentication, GPU reservation, checkpoint and output contracts are unchanged.

### Independent local Workbench startup

`heavy.bat` opens the loopback Workbench without Audiobookshelf authentication or a publication-server connection. Narrator can be used without either configured server. Transcriber connects on demand using the in-page authentication form, with the same configured source and destination as before. The HTTP trusted-LAN acknowledgement is still mandatory before credentials can be sent to an insecure source. Direct publication additionally requests the operator token. Credentials are submitted only by same-origin JSON POST to loopback, are not persisted by the application, and are cleared from form fields after submission. The local session belongs to the single Workbench process, not an individual browser tab. Sign-out and reconnection are refused while a Transcriber operation or batch is active. Terminal authentication remains available to legacy CLI workflows; hosted authentication is unchanged.

### Automatic private Audiobookshelf delivery

Configure `FITBAUS_NARRATOR_ABS_PRIVATE_LIBRARY` to an existing dedicated private library directory visible and writable from Titan. Its parent must also be writable and outside every watched Audiobookshelf library: complete book folders are staged there on the same filesystem before promotion into the dedicated library. On Windows the complete folder is renamed into place without replacing another book. Do not use the root of a mounted share; create a dedicated subdirectory. The Audiobookshelf container must mount this destination and its library must watch for changes (or have periodic scans enabled). No privileged Audiobookshelf token is required.

Audiobookshelf is the default output destination in the native Narrator UI, including restored projects. Explicitly approve the research terms and rights to transfer both the finished M4B and the complete original EPUB, including omitted narration sections, before creation. Choose This computer only to create without delivery. A missing destination configuration blocks the default delivery workflow instead of silently switching to local-only output. The UI resets approval when the destination changes; approval is never prechecked or persisted. The API still requires explicit per-job deliver_to_abs approval. No transfer is attempted for a cancelled/failed generation. A matching saved project supplies the hash-verified EPUB. The generated audio, EPUB and AI narrator identification are staged together. Existing identical grouped deliveries are reused; conflicting content is not replaced. A previously delivered flat M4B is left unchanged rather than creating a duplicate item. For already mastered local books, explicit delivery uses the same grouped workflow when exactly one saved project matches the sealed plan identity. Ambiguous or incomplete project discovery fails closed; older books with no saved project retain the legacy audio-only path. No existing books are automatically published without their owner's approval.

A sealed per-book delivery receipt distinguishes pending, transferred, failed and legacy audio-only states and binds retries to the same book, project and configured destination identity. A failed transfer does not invalidate the mastered book or its checkpoints. Retry from My Audiobooks, with renewed approval; no synthesis is required. A process interruption before the first receipt is written may leave a finished local book requiring manual delivery. The application reports transfer completion, not confirmed Audiobookshelf indexing; actual indexing and playback must be verified on the target server. No existing collection is migrated automatically.

### Audiobookshelf index confirmation and deployment

Configure `FITBAUS_NARRATOR_ABS_LIBRARY_ID` with the dedicated private book library's actual Audiobookshelf ID and `FITBAUS_NARRATOR_ABS_CONTAINER_PATH` with its exact absolute POSIX folder path inside the server container. These are distinct from the Windows/SMB delivery path. Use an account authorized to read that library; sign in in Transcriber when checking indexing. Narrator creation and delivery still work signed out.

For a completed delivery, My Audiobooks offers Check Audiobookshelf. It performs bounded read-only API requests using the current local session, confirms the configured library folder, exact delivered item path, audio file and byte count, and primary EPUB path and byte count (unless legacy audio-only). For grouped deliveries it also streams and hashes both remote files and rechecks index metadata. It never matches by title alone, triggers privileged scans, changes server metadata, or sends an audiobook again. A successful check includes a link to the server item. This is a live authenticated readback for grouped deliveries, not a playback qualification or permanent truth. Legacy audio-only index checks remain metadata-only. Missing/incomplete items and unavailable or incomplete scans remain distinguishable. API reference: https://api.audiobookshelf.org/.

Physical deployment checklist: inspect the existing VEGA Audiobookshelf volume and SMB configuration before changing it; create a dedicated private watched folder and writable staging parent outside all watched folders; mount the folder in the container and restrict the library to authorized users; set the three destination variables on TITAN, restart heavy.bat, and generate a rights-cleared disposable EPUB with automatic delivery enabled. Confirm hashes on both machines, check indexing in Narrator, inspect title/author/chapters/cover/narrator in Audiobookshelf, play and read the item, retry without creating a duplicate, and test failed delivery recovery. Do not mark physical qualification complete until those checks pass.

### Automatic index observation

After a newly completed automatic delivery, the open native Workbench checks the Audiobookshelf index using the existing authenticated Transcriber session. It waits until narration and delivery have ended, the browser is visible, and an authenticated session is available. There is at most one index request in flight per page, with an initial check and at most three retries after 5, 15 and 30 seconds for retryable results. Signing out clears displayed index links and invalidates outstanding observations. A new session or newly completed delivery gets a fresh bounded retry budget. No background service, administrator scan, credential persistence or additional GPU work is introduced. Older completed books and exhausted checks retain manual Check Audiobookshelf. The current book is not a durable verification queue across Workbench restarts. Physical index and playback qualification on VEGA remains required.

### Deployment preflight

See [Deploy Narrator to a private Audiobookshelf library](deployment/NARRATOR-ABS.md) for the operator runbook. Run `heavy.bat --check-delivery` before the first actual delivery. The command tests a disposable staging/promotion cycle without launching the application, contacting the publication server, or loading the GPU model. `LOCAL_PREFLIGHT_PASS` is not a claim of remote indexing or physical playback qualification.

### Live mastering progress

Narration completion is distinct from audiobook readiness. The local Workbench shows recovery of saved audio, then five mastering stages: checkpoint verification and chapter assembly (measured segment counts), loudness analysis, gain/encoding, and verification/finalization (FFmpeg's processed audio timestamps relative to the assembled duration). FFmpeg stage progress is capped below completion until the process exits; final sealing and delivery use indeterminate progress rather than a guessed percentage. A true-peak correction re-enters encoding with attempt 2 shown explicitly. The same FFmpeg audio parameters, timeout, output validation, checkpoint identities and cleanup rules apply; progress is transient and does not change the sealed audiobook schema or require GPU inference.

### Breeze failure diagnostics

The local Workbench classifies recognized generation-limit, checkpoint integrity, reference/model identity, CUDA and storage failures without changing the synthesis adapter or checkpoint identities. On a nonzero worker exit or invalid progress observation, the latest bounded subprocess output (up to 64 KiB plus exit code) is retained in `inputs/<plan identity>/breeze-last-failure.log` under the private Narrator workspace. The log is not exposed by the HTTP API and may contain private text, paths or runtime details. Review it locally and redact it before sharing. A generic adapter error may still require additional local investigation; this change does not claim to fix the underlying model failure. A successfully recovered completed-chapter subset can still be assembled without invoking Breeze.

### Authenticated Audiobookshelf delivery

The native Workbench discovers book libraries and folders using its existing authenticated Audiobookshelf session and upload permission. Choose a private destination before starting creation; review and rights approval remain explicit. The ordinary API path requires no Windows share or operator-entered container path. Existing filesystem delivery remains an explicitly selected compatibility option. The authenticated server account, library/folder identifiers and server-reported path bind the destination identity. Credentials are not written to the Narrator workspace. The existing Workbench login still depends on Transcriber initialization.

After mastering, the verified M4B and matching complete EPUB plus narrator identification are uploaded as one multipart request using bounded chunks, explicit Content-Length and no overwrite request. Local files are retained. The unique deterministic directory is checked using the authenticated path-existence endpoint before upload. A sealed API-specific receipt records pending, uncertain, transferred or indexed status and is retained across restarts. Before a POST the receipt becomes uncertain; any ambiguous result is reconciled through index inspection, never blindly uploaded again. If an uncertain request cannot be reconciled, the operator must resolve the remote state; the client does not automatically delete or overwrite remote content. A pending receipt can be continued with the original account/destination. Index confirmation requires exact item path, file identities/sizes and streaming SHA-256 readback of both files; a successful POST is not a successful index check. Server-side indexing depends on the installed server and library scan/watch settings. No administrator scan or permission change is performed.

Already mastered local books with a unique matching saved project use Continue delivery from My Audiobooks, without synthesizing or mastering again. Existing filesystem receipts retain their original transport; automatic migration is not attempted. The current release does not persist a pre-mastering destination selection across a Workbench restart and cannot prove remote filesystem absence while a lost upload might still be in flight. Physical acceptance on VEGA is required for the installed version, upload permissions, watcher/index behavior, readback access, metadata and Trainer playback. The HTTP fixture exercises protocol and recovery behavior; it is not a real-server qualification.

### Remembering a local Workbench login

On Windows, opt in using **Remember me on this computer** at sign-in. The successful login credentials (including trusted-LAN HTTP consent, and the operator credential when direct publication requires one) are encrypted with current-user Windows DPAPI and stored outside the repository under the current user's LocalAppData directory. Storage is scoped to the configured Audiobookshelf URL and Transcriber connection settings. No password, token or operator credential is returned through status endpoints or placed in browser storage. Workbench tries the saved login once on startup; if it fails, the UI allows manual sign-in or forgetting it. Sign out removes the saved login before clearing the session. Unchecked sign-in removes a previous saved login for the same connection. This does not change the server's HTTP/TLS policy: saved HTTP consent is used only for the same configured connection. This feature is unavailable without Windows user protection. Do not enable it on an untrusted or shared Windows account.

### Book-centric narration collection (UX.1)

Narration Projects combines the saved project inventory and mastered audiobook inventory. Sealed project records supply the source EPUB SHA-256; versions with the same source digest share one card, and a mastered output joins a version only when exactly one saved project matches its sealed plan SHA-256. Different source bytes remain separate even if titles/authors match. Unmatched and ambiguous outputs stay visible as standalone audiobooks. Multiple outputs of one plan are retained. The first version prioritizes previously indexed or transferred output, then other mastered output, then saved plans; remaining versions are expandable. Existing restore, listen, download, delivery and index-check operations use their original exact IDs. The inventory validates record seals and file type/size; full source and audio content validation still occurs during restore, playback and delivery rather than repeatedly hashing every large artifact on list refresh. Historical verified index receipts are labeled as such, not as live availability. No changes to persistent record schemas, audio, checkpoint identities, remote items or deletion policy. Version deletion and a persistent lifecycle model are later phases.

### Local project storage management (UX.2)

Delete version removes an explicitly reviewed local-only saved plan, its separately owned source/input copies, matching sealed checkpoint jobs, and associated mastered output directories. Delete local project reviews all versions of the same source digest; standalone output deletion removes only that unmatched mastered output. All scopes use the sealed identities, not displayed titles. Review reports logical file bytes (not guaranteed physical disk allocation), plan/job/output counts and a snapshot token covering the exact targets and file metadata. Confirmation recomputes the scope and rejects changes. A single local Workbench serializes cleanup with its generation/delivery operations; on Windows destructive cleanup also acquires the existing shared GPU reservation. Do not run other Workbench instances or uncoordinated external tools against the same workspace during cleanup.

Any delivery receipt, including pending, ambiguous, malformed or completed records, protects that version from deletion. Audiobookshelf is never modified. Releasing local storage for published books while retaining a durable lifecycle record is deferred until persistent lifecycle storage can represent an output without local audio. No receipt is silently discarded. Unknown ownership, incomplete inventory, linked files/directories and shared hardlinks fail closed. Confirmed cleanup stages exact directories on the same volume, records staging versus committed state in a sealed journal, and removes staged files only after the commit. Recover cleanup restores an interrupted staging operation or completes committed cleanup. Unexpected journal contents require manual inspection. The editor closes and local playback stops during cleanup; unaffected versions can be reopened. This does not purge unrelated preview caches or unowned files.

### Persistent production lifecycle (UX.3)

Each new or explicitly resumed production saves a sealed production.json inside the exact project directory before the worker starts. It records the approved local/API/filesystem destination identity and completed-chapter recovery origin; credentials are not stored. Restoring an existing project restores this choice; explicit review can change an unmastered plan's destination, but a mastered output awaiting delivery remains bound to its approved destination. An existing receipt takes precedence. Older projects without an intent remain readable and receive one when production is explicitly resumed. A corrupt intent is not treated as local-only.

The collection derives the next stage from durable artifacts rather than duplicating checkpoint state: saved plan, contiguous checkpoint file pairs, mastered output record, delivery receipt, and last verified index result. Checkpoint counts on cards are inventory evidence, not audio integrity claims; restore and production verify saved audio. An active job overrides the displayed stage. Completed verified checkpoints proceed directly to mastering without calling Breeze or resolving the current model identity. A valid existing mastered record blocks duplicate creation of the same plan; existing delivery receipts protect against remastering. If a crash occurs after mastering but before a receipt is written, the persisted intent surfaces a pending delivery and requires the original destination. Recovery from an interrupted subset copy retains its original checkpoint dependency; deletion refuses to remove those source checkpoints while the dependent version remains unmastered.

The next action after reopening is user-initiated; automatic background restart of workers is not introduced. Previously indexed means historical verification, not current server availability. Local audio release for published books and remote reconciliation still require UX.4, and published versions remain protected. No changes to synthesis identities, audio formats or existing receipt schemas.

### Published audiobook reconciliation and local storage release (UX.4)

API deliveries now retain a sealed last index observation, separate from the historical delivery receipt. A later missing, incomplete, conflicting or inconclusive observation does not erase publication history, but indicates that the remote item needs attention. Read-only index checks bind the original server/account/library/folder, verify both remote files against retained hashes, and do not require upload permission. They never re-upload or delete server files. A fresh authenticated check is required to display a verified remote link after reopening; a historical observation is not live availability.

Release local audio is an explicit reviewed action for API-transferred or indexed books. It reports the logical bytes of the local M4B and its exact sealed checkpoint job, if present. Confirmation rechecks remote audio and EPUB byte-for-byte through the existing API before staging either local artifact, then revalidates the reviewed storage snapshot. A missing or changed remote item, inaccessible account, stale review, incomplete inventory, linked storage or unfinished dependent recovery prevents release. The existing recoverable cleanup journal handles file and directory targets; release transactions use v2, and ordinary v1 transactions remain supported. A sealed release proof binds the book and indexed receipt. The book record, project/source EPUB, inputs, delivery receipt and observation remain; the M4B and its unshared exact checkpoint directory are released. No remote operation mutates files. The collection distinguishes intentionally released audio from missing or damaged local files, hides local playback and upload for released outputs, and continues to support remote checks and duplicate-production protection. Legacy filesystem transfers remain protected because they do not have equivalent authenticated byte-readback evidence. No automatic local deletion, remote deletion, or remote restore/download into Workbench is introduced. Release is not a backup strategy; remote storage can change after verification. Physical acceptance on Titan and Vega remains required.

### Unified book-centric Workbench (UX.5)

The native `/` and legacy `/narrator` URLs render the same Workbench, with one shared connection, activity summaries, Library search and refresh, EPUB import, and expandable audiobook production/transcription activity. Remote books retain the existing checkbox batch selection and get a Transcribe action that selects the exact catalog item and exposes the existing explicit batch confirmation; it does not start a GPU job merely by selecting a book. Local production cards retain all version, recovery, playback, publication and storage actions. Search includes both local and remote titles/authors. Signed-out users can still see and operate on local-only projects.

A published local card is nested under the remote book only when its sealed indexed observation identifies a unique catalog item and its destination key is present in the current authenticated account's readable library-folder scope. No title-based merge, no collapsing distinct remote publications, no implicit transfer or transcript creation. Multiple local sources claiming one item or a source with multiple published item identities stay separate. A lost connection, missing catalog entry or failed discovery leaves the local project visible; successful index verification requests a catalog refresh. Association is historical identity evidence plus catalog membership, not a new remote byte verification; the existing Verify remote copy action remains authoritative. Read access discovery is independent of upload permission. Hosted Workbench remains unchanged. Existing job engines, GPU ownership, checkpoint and receipt formats are unchanged. The shared login still depends on Transcriber initialization; decoupling that backend initialization and physical browser qualification remain follow-up work.

## Experimental native Apple Silicon Narrator

The macOS Workbench uses the existing `heavy.sh` launcher with a separate native MLX research adapter. Local CUDA transcription is not enabled on macOS; Audiobookshelf authentication and Narrator delivery remain available. The Apple backend has a distinct content-bound adapter identity, so CUDA synthesis checkpoints are not reused as MLX checkpoints. Keep one Workbench instance per private workspace. The same source review, B1 profile verification, GPU reservation, eight-segment worker budget, stop marker, durable checkpoint validation, mastering and delivery approval flow apply. This backend is experimental until physical qualification with the real B1 assets and a complete ebook.

On an Apple Silicon Mac with Homebrew Python 3.12, FFmpeg, and an isolated MLX-Audio environment:

```sh
brew install ffmpeg
source ~/.venvs/breeze/bin/activate
python -m pip check
```

Use the **actual verified** B1 WAV, matching transcript and bound profile from the existing Titan deployment. The designated default is now the repository B1 asset bundle described below; explicit local paths also work. Do not reconstruct the transcript from an audition prompt. Download the BF16 `mlx-community/Breeze-TTS-2-mlx` model outside the repository if not already present. A model directory and its file inventory must remain unchanged after configuration.

From the repository root, run once (substitute the real private paths):

```sh
python -m transcriber.narrator_mlx configure \
  --model "$HOME/breeze-bench/Breeze-TTS-2-mlx" \
  --profile "$HOME/fitbaus-private/B1-profile.json" \
  --reference-audio "$HOME/fitbaus-private/B1_mature_british_male.wav" \
  --reference-text "$HOME/fitbaus-private/B1-reference.txt" \
  --work-dir "$HOME/fitbaus-private/work"
```

The command verifies the B1 binding, hashes the local model, and writes a new private configuration at `~/Library/Application Support/FitBaus/narrator.json` (refuses overwrite). It performs no synthesis. An alternative configuration path is supported through `--config` and `FITBAUS_NARRATOR_CONFIG`. The root launcher discovers the existing configured MLX Python automatically on native Apple Silicon macOS. Launch from the checkout:

```sh
bash heavy.sh
```

For a foreground session with sleep prevention and no automatic browser:

```sh
caffeinate -i bash heavy.sh --no-browser
```

The launcher checks that the configured interpreter is native arm64 Python 3.12 with MLX and MLX-Audio available. It does not load a model during discovery. For an explicitly selected Workbench interpreter, set `FITBAUS_HEAVY_PYTHON` as before; this bypasses automatic discovery. Preserve the existing Workbench data directory, ABS URL and optional transport settings to reuse saved work and authentication. The optional native menu-bar app remains unchanged.

For remote access, create an SSH tunnel from the browser machine, e.g. `ssh -N -L 8780:127.0.0.1:8780 bobby@bobby`, and visit `http://127.0.0.1:8780/narrator`. Do not expose the loopback Workbench directly to the network. Upload a rights-cleared EPUB, review the selection and accept the research terms. Choose **This computer only** initially or explicitly configure and approve the existing private Audiobookshelf destination. Create audiobook and monitor the real job.

MLX inference uses the local BF16 conversion, plain reference conditioning, seed 7, CFG 1, fixed per-segment sampling settings, one exact source span per generation, non-streaming decoding, and a bounded audio-token budget. It refuses empty or limit-exhausted generation and commits only validated 24 kHz mono PCM16 audio. The native adapter uses the documented Breeze MLX model.generate interface and checks its explicit parameters at load; incompatible installed MLX-Audio releases fail closed. Pin the tested environment after physical acceptance. This is not a claim of CUDA/MLX numerical parity or B1 audio continuity. Keep the existing CUDA deployment unchanged. Benchmark the complete real book, including mastering, and verify pause/resume, memory pressure, B1 voice continuity and playback on Bobby.

### Repository default B1 identity

For the owner's personal non-commercial project, the designated repository asset directory is `assets/narrator/b1`. This supersedes the earlier research-stage rule against committing the B1 reference assets, for these three owner-approved synthetic output files only. Do not commit model weights, other private data, runtime configuration, books, or credentials. The public repository makes committed files accessible to others; only commit outputs for which the owner has the necessary rights. The synthetic reference is generated with Breeze TTS 2 and subject to the applicable non-commercial terms; see the asset notice.

On Titan, run from the repository root:

```powershell
powershell -NoProfile -File scripts/export-b1.ps1
git add -- assets/narrator/b1
git commit -m "assets(narrator): preserve the approved B1 voice"
git push
```

The export reads the active Narrator configuration, resolves the three configured files in the configured WSL distribution, copies bytes unchanged, and verifies the existing reference binding. It refuses to overwrite different existing assets. It does not rebind, regenerate, or modify Titan's configuration. Review the staged paths before committing. Git attributes disable line-ending transformations on the reference files.

On Bobby, pull the commit and configure once from the repository root:

```sh
python -m transcriber.narrator_mlx configure \
  --model "$HOME/breeze-bench/Breeze-TTS-2-mlx" \
  --work-dir "$HOME/fitbaus-private/work"
```

The default references now resolve to the repository bundle. Explicit reference arguments remain supported as an all-or-none group. The model, machine-specific configuration and workspace remain outside the repository. This is identical reference conditioning, not a guarantee of identical CUDA and MLX waveforms or prosody.

### N1: MLX performance measurement

Native MLX writes a small private JSON timing report after each successful nonempty batch, under the existing `inputs/<plan identity>/mlx-performance-<job identity>-<completed count>.json` directory. The reports are best-effort diagnostics, not audio checkpoints. They contain timing and counters only, not book text or credentials. They measure subprocess and worker elapsed time, model identity hashing, model loading, generation up to the first result, PCM conversion, remaining renderer overhead, and checkpoint/validation work. Generation includes reference processing and audio decoding inside MLX-Audio; these are not separately measured. Parent checkpoint verification, mastering and delivery are outside subprocess time. Failed and zero-new-segment batches are excluded.

Read all reports from another terminal without loading the model:

```sh
python3 scripts/summarize-mlx-performance.py "$HOME/fitbaus-private/work/fitbaus-narrator-preview"
```

Add `--job <job identity>` to select one run. Reports accumulate only for this instrumented adapter. As the adapter source identity changes, finish any active narration before updating; already mastered books and their checkpoints remain untouched. Keep the original code and runtime for any unfinished pre-instrumentation job. Use a new book or a fresh short selection for measurement. Do not alter B1 or inference settings while measuring.

### N3A: Reuse a measured audiobook as the internal inference baseline

The experimental profiler is separate from the production adapter. Do not update or stop a running narration merely to inspect timings. Fetch this branch in a separate Git worktree and use the same existing Python environment. The read-only inspection command does not load MLX, read generated WAV files, reserve the GPU, or modify the job:

```sh
python -m transcriber.narrator_mlx_profile inspect --job <job identity>
```

It lists successful measured batches and chooses up to three already completed segments stratified by text length. Record those indices so later comparisons use the same segments. After the running book finishes (or has been explicitly paused and the Workbench stopped), replay the selected samples:

```sh
python -m transcriber.narrator_mlx_profile profile --job <job identity> --indices 2 5 7
```

Substitute the actual indices, or omit `--indices` to select them automatically. The profiler acquires the standard exclusive GPU reservation via the supervisor. It verifies the original plan, model, adapter/runtime and B1 reference identities and checks retained audio for each sample before replay. It writes only timing, counts, hashes and equivalence results to stdout; no production audio, job state, checkpoints, source code or model is modified. It loads BF16 once and uses the unchanged production renderer.

The temporary hooks on the upstream Breeze class separately time reference encoding, other prompt preparation, and final audio decoding. The residual includes prefill, autoregressive generation and other work. Forced MLX evaluation at stage boundaries changes scheduling; these are instrumented estimates, not unperturbed throughput benchmarks. A WAV mismatch is evidence against exact output parity, not automatically evidence of an audible difference. No cache or quantization change is introduced. Inspect the installed implementation if hooks differ from the expected upstream API.

### N4A: Isolated mixed-precision Q8 inference experiment

After stopping the Workbench and verifying GPU ownership is released, use the same Python environment and measured baseline job from N3A. Run in a separate worktree, without changing the production adapter or model configuration.

```sh
python -m transcriber.narrator_mlx_quantize --job <job identity> --indices 3 5 23 --output "$HOME/fitbaus-private/mlx-n4a"
```

The output directory must be new, with an existing parent, and outside the production Narrator workspace and checkout. The experiment reserves the GPU through the existing supervisor, verifies the original source/plan, model/runtime, B1 identity and audio checkpoints, then replays BF16 without stage synchronization hooks. If BF16 differs from retained audio, it stops rather than comparing a mismatched baseline.

The experimental candidate applies affine weight-only 8-bit quantization (group size 64) to aligned linear layers in the backbone and depth decoder transformer blocks in memory. All other modules, embeddings, output heads and codec weights stay unchanged. This is mixed precision, not a fully quantized model. Conversion is performed one block at a time to limit transient allocations. No model files are written. The candidate uses the same seed, reference and generation settings.

The private directory retains separate BF16/Q8 WAVs and an atomically updated report.json after every successful sample. It records elapsed generation/render time, audio duration, normalized audio throughput, MLX active/peak memory, conversion time and scope. BF16 is measured first, so cache/thermal/order effects are possible; MLX memory counters exclude non-MLX and system-wide allocations. Quantization startup is reported separately, not included in steady-state speedup. Exact waveform identity is required for BF16 baseline replay, not Q8. A complete run requires listening review for text fidelity, pronunciation, voice identity and prosody; it is not production qualification. Incomplete experiments are retained, not automatically resumed. Do not modify or delete the original audiobook project.


### N4A checkpoint: accepted Q8 fallback candidate (2026-12-10)

Status: `N4A_Q8_CANDIDATE_CHECKPOINT`. Preserve the physically exercised experiment at commit `c67e960ecf50f1ce5bd1837041343ab62f500a6d` (branch `checkpoint/mlx-q8-n4a`). CI passed at that commit. This checkpoint records the experimental fallback; it does not enable Q8 in production.

Physical evidence on Apple M4 with 16 GB unified memory, unchanged B1 reference and original BF16 model/runtime: three measured retained segments (indices 3, 5, 23), all BF16 replays byte-identical to their retained WAVs, all Q8 renders completed. The operator reported that the Q8 audio sounds great. This is a subjective listening acceptance, not exhaustive transcription or voice-quality qualification.

| Segment | BF16 render (s) | Q8 render (s) | Wall speedup | Audio throughput speedup |
| --- | ---: | ---: | ---: | ---: |
| 3 | 208.49 | 124.47 | 1.675x | 1.798x |
| 5 | 118.68 | 65.59 | 1.810x | 1.847x |
| 23 | 130.33 | 70.06 | 1.860x | 1.831x |
| Combined | 457.51 | 260.11 | approximately 1.76x | approximately 1.82x |

The candidate uses affine weight-only Q8, group size 64, targeting 196 backbone and 84 depth-decoder transformer linear layers. The remaining modules stay at original precision. Steady active MLX allocations fell from 7.57 GB to 5.94 GB (decimal GB); maximum sampled per-render MLX peak allocations remained high (18.70 GB BF16, 18.28 GB Q8). In-memory conversion took approximately 0.89 seconds. MLX allocation counters are not system physical-memory measurements. BF16-first order and the small sample set limit generalization. A full-book speedup has not been measured.

Retain the original experiment code, private report.json, six paired WAVs and runtime dependency inventory separately from Q4. The raw evidence remains on the operator's machine; it is not included in this public repository. Q4 must use a separate branch, worktree and output directory and must not overwrite Q8 evidence or change the pinned checkpoint. If Q4 fails listening or performance qualification, use the Q8 candidate for the next integration experiment.

Before production promotion, qualify complete audiobook generation, precision-specific checkpoint identity and resumption, restart recovery, memory behavior, text fidelity, and platform isolation. Existing BF16 jobs must not mix precision modes. Any future macOS default change must be isolated to Apple Silicon MLX; Windows/CUDA behavior must remain unchanged. Neither the experiment nor this checkpoint changes production defaults or the production adapter.

### N5: versioned generation policies

N5 integrates the qualified B8D4 configuration behind explicit, versioned generation policies and v2 transactional checkpoints. Existing v1 jobs, the BF16 adapter, the Q8 checkpoint branch and TITAN's CUDA path are unchanged. See [NARRATOR-N5.md](NARRATOR-N5.md).

### Experimental full-book listening preview

When a completed `risk-v3` narration has passages awaiting review, the Workbench review panel offers **Prepare listening preview**. It assembles retained audio into an experimental chaptered M4B and provides an inline player and downloads for the M4B and listening notes. No passage is accepted by this action. Normal mastering and Audiobookshelf delivery remain blocked until the existing review requirements are satisfied.

The preview is a local snapshot, not a qualified audiobook. It is stored under `fitbaus-narrator-experimental-previews/<job_id>` beside the private narration workspace, outside the normal library and delivery directories. Keep the private workspace parent outside all Audiobookshelf watched folders. The Workbench refuses overlap with a configured filesystem delivery destination.

Only a fully narrated job with no pending regeneration is eligible. The action uses the existing local-only HTTP boundaries, exact job and plan identity, exclusive Workbench operation and job lock, free-space admission and bounded staging. Downloads verify the sealed preview manifest and output integrity. One completed snapshot is retained per job; it can be reopened by restoring the project and returning to passage review. Later acceptance or regeneration does not change that snapshot. An operator can remove the external snapshot directory while the Workbench is idle to request a new one. The regular library and cleanup workflow do not manage these external snapshots.

This is not production promotion, automatic review acceptance, or an alternative Audiobookshelf delivery mechanism.


## EPUB.1: publish original narration text without speech recognition

A FitBaus-generated audiobook already has its intended source text and accepted synthesis timing. Do not transcribe it again merely to obtain Read Along text. The existing private source-publication API serves exact-revision windows at `GET /v1/items/<item-id>/narrator-source/<audio-revision>/<start-ms>/<end-ms>` and advertises `narrator_source_api` in capabilities. Publication is explicit and reversible; it is not a listening-quality attestation.

### Prepare the existing audiobook

On the machine that retains the ordinary mastered audiobook, original EPUB and accepted checkpoints, use the existing Narrator configuration:

```sh
python -B -m transcriber.workbench.narrator_source_binding --job-id JOB_ID --item-id ITEM_ID --source-id SOURCE_ID --abs-url ABS_URL > source-bundle.json
```

Use a private directory and save stdout as UTF-8 (or ASCII), without a BOM. On Windows use a shell that preserves stdout encoding, or capture it as UTF-8 explicitly. The source ID must match the server's configured Audiobookshelf source. Authentication is interactive and credentials are never placed in the output bundle. The exact item and existing delivery receipt are required; a matching title or an attached EPUB is not sufficient. The existing MLX/legacy route is unchanged. An admitted CUDA master is detected from its native admission record; its source candidate is built in WSL using retained execution and sealed recovery evidence, the accepted synthesis pieces, the verified private master and FFmpeg/FFprobe. The native admission, project, audio and timeline identities must agree. No generation, Whisper inference, model download or M4B modification occurs. The optional legacy refinement model is not used for CUDA.

The candidate is still private and reports intended-source-text, accepted-piece timing and playback_qualified=false. Timing is based on checked PCM sample ranges and encoded AAC timing, not word-level forced alignment. The existing PCM-versus-decoded-audio check is mandatory. A missing or incompatible checkpoint, deleted private master, mismatched audio/EPUB, invalid receipt, or unsupported timing blocks preparation. A retained ordinary MLX/legacy job may reconstruct a missing timeline from intact checkpoints. Derived-only editions without an ordinary mastered record, and jobs lacking the required evidence, need a separate migration assessment.

### Register the exact bundle on the Transcriber server

Transfer the private bundle securely to the existing Transcriber data host (do not put it in Git or a publicly shared directory). In the configured server environment run:

```sh
python -m transcriber register-narrator-source --bundle /private/source-bundle.json --binding-id BINDING_SHA256
```

Use the full binding_sha256 in the bundle. This explicit operator command combines the existing stage and publish operations. It revalidates remote M4B and primary EPUB bytes, source identity, exact duration, window completeness and all seals. It does not upload or replace the audiobook or EPUB. The existing stage-only, preview, publish and withdraw commands remain available. Registration with the same exact retained bundle is idempotent. If publication fails after staging, the staged data remains private; retry the same bundle after resolving the error. Conflicting source bindings are not replaced automatically. The authenticated source-window endpoint continues to require Audiobookshelf access and current revision/companion metadata. Existing transcription jobs and prepared transcripts are not deleted or modified.

EPUB.1 is a server/operator foundation, not automatic delivery registration or a Trainer UI change. EPUB.2 will request the published source window before submitting a Whisper job, distinguish unavailable source text from transient or authorization failures, and identify the source as Original EPUB. EPUB.3 will inventory and backfill existing books such as Muhammad using exact retained evidence; no claim is made that a specific existing book is eligible until audited. EPUB.4 will qualify physical playback and fallback. Until the client selects the published source API, ordinary Trainer requests continue to behave as before.


## SourceSync SS.1: provisional acoustic screen chunks

SS.0 demonstrated feasibility using a frozen private experiment, with model-derived reference boundaries and no human listening qualification. The frozen implementation is not part of this repository. The SS.1 implementation uses a separately named provisional policy, `screen-chunks-pause-candidate-v1`; do not attribute SS.0's measured accuracy or runtime to it until comparison on the retained evidence has been completed.

The existing source candidate builder can opt into schema v5 with `--screen-chunks`. It uses the exact accepted PCM piece and original source span, verifies the piece hash, proposes sentence boundaries and splits unusually long sentences at clause or whitespace boundaries. Character-weighted estimates guide matching to nearby measured quiet intervals. Ambiguous or missing pause matches leave the original piece (or a larger merged span) intact. No model is invoked. Source text is partitioned without normalization or deletion. The character target is soft, not a guaranteed display size. The existing v3/v4 candidates are unchanged.

On the machine retaining the mastered audiobook and its checkpoints:

```sh
python -B -m transcriber.workbench.narrator_source_binding --job-id JOB_ID --item-id ITEM_ID --source-id SOURCE_ID --abs-url ABS_URL --screen-chunks > private-screen-candidate.json
```

Use a private location, UTF-8/ASCII without a BOM, and existing interactive authentication. The same flag is available on the standalone legacy/MLX `narrator_timing` candidate command; the native CUDA binding delegates to the read-only WSL builder. The flag is mutually exclusive with offline Whisper refinement. Existing audio, source, plan, verifier policy and checkpoint records are not modified.

The server validates the base candidate seal, every piece identity, bounded pause inventory, deterministic cut reconstruction, provenance, exact original text, complete window inventory and remote file identities. It cannot independently establish the semantic accuracy of acoustic pause matches from the metadata alone; the authenticated operator remains responsible for private candidate preparation. Schema v5 provenance declares timing_qualified=false. Do not register these experimental candidates against production books before qualification and the SS.2 atomic upgrade mechanism. Existing conflicting bindings are still rejected.

Before enabling SS.1 by default, compare the implementation against the frozen SS.0 code and evidence, then freeze a fresh cross-route test set (legacy Muhammad, versioned MLX Frankenstein, CUDA) before running it. Report boundary coverage and error separately, including fallback cue size and per-book preparation cost. Use independent reference boundaries and record whether human listening was performed. Proposed targets: full original text coverage, mean cue duration 3–8 seconds and p95 transition error at most 1.5 seconds, with adequate sample size and uncertainty reported. Do not call model-derived reference timing a human qualification. No inference during playback, no new models or checkpoint contract changes.

SS.2 adds reusable speech-anchor adapters, versioned atomic activation and rollback without withdrawing the current publication. SS.3 is a mandatory release gate: automatically prepare and publish every newly generated eligible MLX/CUDA book after indexing, persist retry receipts, handle scoped credentials and protect pending source evidence from cleanup. SS.1 does not automate delivery or alter the Trainer UI. No production deployment or republishing Muhammad is part of this phase.


### SS.2A: atomic source timeline activation and rollback

Use only after the timing policy and replacement candidate have been qualified. The existing register command remains conflict-rejecting. Replacement requires an explicit expected current binding, the same verified base candidate, unchanged source/audio/project/timeline identities, complete reconstructed windows, and a fresh authenticated remote audio/EPUB byte check.

```sh
python -m transcriber replace-narrator-source --bundle PRIVATE_BUNDLE --binding-id NEW_BINDING --expected-current ACTIVE_BINDING
python -m transcriber rollback-narrator-source --item-id ITEM --revision REVISION --binding-id PREVIOUS_BINDING --expected-current ACTIVE_BINDING
```

Run on the configured Transcriber host with existing source authentication (interactive or --token-stdin). A replacement stages validation in memory and atomically archives the current generation and activates the target within one SQLite transaction. There is no withdraw step. Rollback swaps an archived generation back into active storage after verifying the current publication and retained inventory and rechecking the remote files. Identical retries are idempotent when the expected previous generation is still retained. Conflicting requests, missing or corrupt inventories and exhausted quotas leave the active publication intact.

Existing database rows are preserved; history tables are created lazily. Archived versions count against the existing shared 32-generation and 128 MiB payload quotas. No automatic removal or eviction is introduced; a separate explicit retention policy is required before expanding production use. Readers encountering a concurrent generation change fail with a retryable server error rather than signaling absence (actual withdrawal continues to signal absence). Current Trainer sessions pin a binding and must reopen the book to accept a different generation until client reconciliation is implemented.

SS.2A does not qualify the provisional SS.1 acoustic policy, add speech anchors, change the currently published Muhammad binding or enable automatic publication. SS.2B covers reusable speech anchors and SS.3 remains mandatory for both MLX and CUDA delivery, including retry receipts and cleanup protection.

### SS.2B: retained speech anchors (provisional)

On the configured Transcriber host, a private v5 acoustic source bundle can be refined using already-ready live queue windows for one explicitly selected retained transcription profile:

```sh
python -m transcriber.narrator_cached_anchors --bundle PRIVATE_ACOUSTIC_BUNDLE --binding-id ACOUSTIC_BINDING --profile EXACT_RETAINED_PROFILE --output PRIVATE_NEW_BUNDLE
```

Authentication is interactive by default; use `--token-stdin` only when deliberately supplying an existing credential. Output is a new private file, containing source and cached speech text. The command does not publish, withdraw, start transcription, touch job access timestamps or modify checkpoints. It validates the bound source and remote bytes, reads a bounded SQLite snapshot of ready windows for the exact revision and profile, and reuses uniquely matched speech-segment edges to choose nearby measured pauses. It does not invent word timestamps. Missing or ambiguous evidence falls back conservatively; uncovered regions retain acoustic-only timing. A candidate with no changed pieces returns the original bundle. V6 validation reconstructs the acoustic base and anchored windows and checks the speech inventory's identity and provenance.

This is a private candidate policy, not production timing qualification. It handles the retained live queue, including partial coverage; prepared/background stores and optional new speech alignment are not added by this PR. Exact synthesis joins already form the base piece boundaries. Compare with SS.0's frozen implementation and independently qualify across legacy, MLX and CUDA before default activation. SS.2A atomic activation is a separate prerequisite for upgrading an existing publication. SS.3 automatic future preparation, publication and recovery remain mandatory.


### SS.3A: automatic first-time source publication (opt-in)

After SS.1 timing qualification and server rollout, set `FITBAUS_NARRATOR_SOURCE_AUTO_PUBLISH=true` in the native Workbench process environment on each creator before starting Workbench. This applies only to newly authorized Audiobookshelf API deliveries. It does not change existing delivery receipts or enqueue a retrospective library sweep. Keep disabled until qualification is complete.

The native delivery worker records a source-publication reservation before authorizing the API upload. After indexing, it uses the verified local mastered audiobook and accepted narration evidence to prepare a screen-chunk candidate, bind it to the exact indexed item, and register it on the configured Transcriber. Both SSH and existing direct publication transports are supported. Direct publication must already be explicitly enabled on the receiver and uses its existing operator and Audiobookshelf authorization checks. SSH uses the existing stage/publish commands. No speech model is run.

The sealed source-publication receipt and private bound bundle live beside the audiobook's API delivery receipt. An interrupted or failed transfer retries the exact retained binding with bounded backoff; a conflicting publication is never replaced automatically. Acknowledgement must identify the exact binding, source, item, revision and window count. Pending publication protects the local mastered audio and checkpoints against release, including across restart and disabling the opt-in. The library API exposes sanitized source publication status independently of audio delivery. Keep the private bundle out of shared repositories and logs.

The creator must remain running or restart with a restored authorized Audiobookshelf session and configured Transcriber transport. If the transport was unavailable during initial connection, reconnect through the existing connection workflow. This phase does not automate filesystem deliveries, old deliveries, timeline replacement, retrospective upgrades, or publication after the creator is shut down. UI controls for publication recovery and an explicit operator resolution for a permanently blocked receipt remain follow-up work. Qualify both creator backends and interruption recovery before enabling the opt-in for production.


### SS.3B: recovery and creator-independent publication

The Narrator Library displays read-along publication status separately from audiobook delivery. For pending jobs, **Retry read-along** clears the retry delay without rebuilding a sealed bundle. **Skip read-along** explicitly declines further automatic publication and permits the existing verified local-release workflow. Skipping is terminal for that receipt; it does not withdraw any server publication, including one whose acknowledgement was lost. A stale UI action is rejected against the current sealed receipt. Invalid or corrupt receipts still block cleanup and need operator review.

The delivery worker can reconnect the configured source publication transport independently of local CUDA transcription. In particular, macOS MLX can publish without a local transcription engine. Reconnection uses the existing authenticated session and SSH or direct publication settings, with a bounded reconnect interval; it does not replace the active library session or persist extra credentials. A valid Transcriber destination must be configured at launch and direct publication still requires its existing operator credential. An expired ABS session still requires its normal authentication recovery.

Automatic publication remains opt-in pending cross-route timing and physical end-to-end qualification. Existing unreserved books, filesystem delivery, and manually published timelines are unchanged. No automatic withdrawal, inferred word timing, model downloads or changes to narration contracts are introduced.


### SS.4 Q1 remediation: punctuation-only acoustic policy

The default screen-chunk acoustic policy is now `screen-chunks-pause-candidate-v2`. Ordinary whitespace is no longer a candidate boundary within a long sentence; use the existing sentence and clause punctuation rules, or retain the longer chunk if no suitable punctuation or unambiguous pause exists. The character target remains soft. Pause detection, matching, ambiguity rejection, minimum cue duration and acoustic fallback are unchanged.

The v5/v6 candidate wire schemas remain unchanged. Validation selects the exact sealed acoustic policy from a fixed allowlist; v1 remains reproducible for existing candidates and durable publication retries. Anchored v6 refinement inherits the acoustic candidate's policy, including its sealed nested provenance, rather than using the current default to reinterpret old evidence.

Q1 reported 63.0% of placed v5 cuts inside the reference pause versus 75.0% for SS.0 B, missing the frozen comparative threshold. The ordinary word-gap fallback was the principal identified cause. The revised policy requires a new frozen Q1 replay before Q2; these are provisional findings, not measured results for v2. Keep automatic publication disabled pending physical qualification.


### SS.4 Q1R remediation: later punctuation

The default acoustic policy is now `screen-chunks-pause-candidate-v3`. When no eligible clause mark lies within the existing soft character target, consider the first later clause mark that leaves the existing minimum fragment on both sides, then continue scanning the remaining sentence. If no eligible punctuation exists, keep the longer chunk. No ordinary whitespace cuts are introduced. Actual cuts still require the unchanged measured-pause matching and ambiguity rules.

Both earlier sealed acoustic policies (v1 and v2) remain reproducible within the existing v5/v6 wire schemas. No change to the pause detector, candidate schemas, source identity or speech-anchor algorithm is introduced.

Q1R found v2 improved inside-pause placement from 63.0% to 76.3% and p95 error from 1.11 s to 1.00 s, but missed the frozen mean-duration ceiling (8.13 s vs 8.00 s). The late-punctuation fix addresses a specific observed omission, not a parameter sweep. Its effect is unmeasured; repeat Q1 with unchanged thresholds and frozen reference data before Q2. Keep automatic publication opt-in and disabled pending qualification.


### SS.4D: route-specific source timing

The SS.4D investigation found no reliable lightweight CUDA fine-timing correction. Native CUDA publication uses verified accepted-piece timing (candidate schema v3), not the acoustic screen-chunk schema v5. Workbench binding rejects explicit CUDA screen-chunk or offline model refinement requests. Automatic source publication selects the schema from the retained, verified CUDA admission identity or the sealed non-CUDA narration job and plan, never from a candidate's own claimed schema or the current creator's configured backend.

MLX continues using acoustic policy v3 in candidate schema v5, unchanged. Private research candidates and historical server validation remain available; this change is not a withdrawal of existing publications. Pending fine-grained CUDA bundles are blocked, retained byte-for-byte, and cannot authorize local release through an acknowledgement for a different binding. The existing explicit decline workflow remains available; no automatic replacement or deletion occurs. Missing or invalid route evidence fails closed.

Both routes remain opt-in and disabled pending qualification. CUDA accepted-piece cues can span entire pieces and require SS.5 presentation handling. No additional timing accuracy claims, inference or synthesis-contract changes are introduced.


### SS.5B.2a: cross-window passage provenance

Validated candidate ranges retain their full millisecond intervals even when a passage crosses a five-minute window. Staging and replacement now store bounded crossing-only metadata, keyed by source identity and publication binding, in the same transaction. The sidecar contains only full bounds and text digests, counts against the retained-byte quota, and follows the binding through archive and rollback. Publication validation checks it against each stored window. Preview/published responses optionally expose `passage_bounds` entries with `cue_index`, `start_ms` and `end_ms` for crossing cues. Clients must treat these as passage identity scoped to the binding, not as replacement window coverage or new inferred timestamps.

Existing transcript JSON, inventory hashes, seals and playback intervals remain unchanged. Legacy publications without provenance remain readable, with no guessed identity from repeated text. Explicit restaging of the identical verified bundle can fill missing provenance without changing the publication generation. No automatic backfill or production migration is performed. Trainer and Roku support follows separately; legacy clients ignore the additive field.


### SS.5A.2: long-passage Roku transport foundation

The existing display relay limits narration and timed cue text to 480 characters. The additive `display_long_passages_api` capability allows upgraded clients to opt into 1200-character narration and timed cues, without introducing any additional timing boundaries.

A live Roku receiver advertises `X-Fitbaus-Long-Passages: v1` alongside its existing receiver announcement. Discovery reports `long_passages: true` only while that announcement is current. The authenticated Trainer publisher opts in using the same header on `/v1/display/publish`; only this route receives the 16384-byte request allowance. Extended frames are bounded to 22000 ASCII JSON characters before response envelope fields. Upgraded receivers should accept responses up to 24000 ASCII bytes. The existing text, cue order, session, lease and control validation remain enforced.

Older receivers and publishers retain the old contract. If an upgraded sender's frame reaches a legacy reader, the relay produces a bounded legacy projection (480-character preview and ordered cue prefix), without mutating the full frame or changing cue timestamps. Receiver capability expires with presence and is cleared by a legacy announcement. Full text transport and viewport navigation require the coordinated Trainer/Roku follow-up; this PR alone does not alter device behavior or deploy anything.


### SS.6A: accepted-piece publication for both creators

SS6A_MLX_CONFIRMATION_FAIL supersedes the provisional MLX publication recommendation in SS.4D. Independent retained-audio confirmation (120.8 minutes, 162 previously unscored passages) found legacy MLX placed p95 1.945 s and 35/377 boundaries over 1.5 s, and versioned BF16 MLX p95 1.835 s and 28/389 boundaries over 1.5 s. Both exceed the frozen 1.5 s p95 and 5% large-error thresholds. Errors land on neighbouring real pauses; text integrity, coverage and overlap checks pass. The historical Q1, Q2, SS.4D and SS.6A evidence and criteria are unchanged.

Automatic source publication now requires accepted-piece schema v3 for both MLX and CUDA, independently of the current backend setting. Retained route evidence is still checked before and after preparation. New bundles are built without acoustic or speech refinement; incompatible retained bundles remain intact, blocked from registration and unable to authorize local release. The existing explicit decline workflow remains available. No prior publication is withdrawn, rewritten or automatically upgraded. Private non-CUDA research binding options and historical server validation/manual operator registration are unchanged; fine-grained candidates are not qualified for production use. Automatic reservation remains opt-in, off by default, pending accepted-piece operational and physical qualification.

Trainer and Roku use the existing long-passage navigation and verified crossing bounds. The fine-grained mean-cue targets do not apply to accepted-piece timing. Existing Muhammad accepted-piece publication remains the baseline. A mastered BF16 book has not been qualified for binding; no claim of production readiness follows from the failed fine-grained trial.


### SS.6B: Windows CUDA cleanup without moving an open lock

Operational qualification exposed a Windows sharing violation when the WSL cleanup worker tried to rename a CUDA execution directory while holding its internal `job.lock`. The v4 cleanup journal keeps that exact lock file and directory in place, moves only the reviewed execution children under the held lock, and retains a fingerprint of the original execution inventory. Before rollback, the union of original and staged children must reproduce the fingerprint without duplicate paths. Recovery reacquires the same lock; an active job, conflicting storage or changed inventory blocks recovery without overwriting it. Committed cleanup removes staged children only, leaving a one-byte reusable lock directory, not an execution job. Lock-only directories are ignored as retained execution evidence after checking their lock; remaining completion or mastering storage without an owner is still rejected.

The existing v1–v3 journal readers and release proof, exact remote verification, source-publication acknowledgement and ownership checks remain in place. No synthesis implementation identity changes, new inference or automatic publication enablement are introduced. Host tests simulate Windows refusing a rename of the locked directory and exercise interrupted staging, conflict detection and committed recovery. Actual Windows/WSL filesystem qualification must be repeated on a disposable copy before releasing production files.
