# C.0: Consolidation inventory and migration gates

Status: source inventory and proposed migration design, not migration approval or physical qualification. Source snapshots: canonical Transcriber `e3890598289762ef8162fd5c28122fe18d5f7276` (TOC #88, CI #697 passed); Heavy `ba1fe6cf272839dea1cb49c032f92bec50217cd4` (development reference #100; preceding evaluation #99 CI #218 passed). Heavy pins canonical `651cd6ae1939d4f7258952c9fbd2ef6a45b94c37` (CI #693). The later canonical change is CI-only; no pin change is needed for the inventory. References below are source paths in these snapshots.

## Existing ownership and migration inventory

| Capability | Heavy source | Canonical source / target ownership | C.1 treatment |
| --- | --- | --- | --- |
| Workbench browser UI and routes | app.py, web/index.html, app.js, style.css, review.html, review.js | proposed transcriber/workbench package and static assets | preserve loopback server, route semantics and startup asset loading; no LAN exposure |
| ABS login and catalog, covers | abs_auth.py; heavy.py Library | transcriber/audiobookshelf.py; server source authorization | preserve interactive session behavior initially; unify authorization only later |
| GPU transcription, decode, batch jobs | heavy.py GpuEngine, process_book, decode | transcriber/engine.py, inference_process.py, runner.py, dispatcher.py, background.py, model.py | isolate optional GPU backend; preserve Large-v3 profile and fail-closed CUDA behavior |
| Shared transcript and notation | Heavy imports transcriber.contract, transcriber.engine; stem compatibility modules alias transcriber.stem | transcriber/contract.py, transcriber/stem | keep canonical definitions; eliminate pin and aliases only after import and behavior parity |
| Companion and EPUB inspection | companions.py, epub_inventory.py, epub_assets.py, epub_vector.py | new workbench enrichment package; visual_delivery.py and visual_retrieval.py remain receivers | preserve limits, file identities and parser isolation; no broader access |
| Alignment, timing, enrichment | epub_alignment.py, epub_timing.py, epub_enrichment.py, epub_delivery.py, visual_review.py | optional workbench enrichment; canonical receivers unchanged | preserve exact artifacts, review flow and render policy |
| Notation candidate building and publication | stem/notation_artifact.py, notation_publish.py, notation_compare.py | canonical recognition/render; new workbench candidate preparation | preserve CLI and schemas; no new engine grammar |
| Research and evaluation | stem/corpus, acquisition, conversion, dictionary, matcher, hybrid, independent_review, failure_inventory, qualification modules; tools/export_retained_transcripts.py | optional research tooling, outside server runtime import closure | keep corpus, fixtures, provenance and independent suites; do not ship bulk research data in CPU image |
| Receiver transport | heavy.py TranscriberServer, SSH to Docker Compose CLI | transcriber/__main__.py, heavy_import.py, notation_delivery.py, visual_delivery.py | retain transport through C.1/C.2; replace in C.3 after parity |
| CI and launchers | ci.py, ci.bat, ci.sh, test_suite.py, setup.ps1, run.bat | canonical ci.sh/ci.bat and workflows | retain separate core/STEM/renderer and CPU/container stages; avoid launcher name collision |

The source trees contain 50 canonical and 47 Heavy paths matching tests/test_*. These are file counts, not executed test counts. Heavy test_suite.py separates research by test_stem prefix. Preserve all test coverage and namespace colliding tests rather than overwriting them.

## Dependency, build and licensing inventory

Canonical Dockerfile uses Python 3.12 slim, Node 24 renderer build, faster-whisper 1.2.1, Pillow 13.0.0, ffmpeg, libgomp1, openssl; bundles default model, installs renderer dependencies and runs as UID/GID 10001. Compose defaults: loopback host bind, port 8765, named transcriber-data volume at /data, read-only filesystem, 16 MiB tmpfs, 2 CPU and 2 GiB defaults, no added capabilities, no-new-privileges and 128 PID limit. Release/NAS compose variants and release image verification must remain supported.

Heavy requirements.txt pins faster-whisper 1.2.1 and ctranslate2 4.9.1; requirements-delivery.txt pins Pillow 13.0.0. setup.ps1 creates .venv and verifies a CUDA device. README requires Windows OpenSSH, FFmpeg, NVIDIA driver, CUDA 12 cuBLAS and cuDNN 9. Preserve explicit GPU requirement (no silent fallback). Heavy core CI uses Windows, Python 3.12, Node 24; research and renderer have separate workflows. Heavy .upstream clone is a build/setup mechanism, not a persisted transcript dependency. Both Heavy renderer package manifests pin MathJax 4.1.3, newcm font 4.1.3 and resvg 2.6.2; do not assume byte-equivalent generated npm locks or renderer identities across layouts. Preserve renderer policy hashes and historical candidates until qualified.

Canonical LICENSE is AGPLv3; Whisper model notice is copied from licenses/whisper-MIT.txt. Heavy snapshot had no root LICENSE in the inspected tree. Maintainer confirmed matching AGPLv3 on 2026-12-02; Heavy PR #101 merged at 4754322ca1fceb273fb7f3822118790a4de34d26 (CI #222 passed), recording the same LICENSE and README notice. Project license alignment is confirmed; inventory corpus source registry, upstream data and asset notices, model and third-party package licenses, and preserve applicable notices. No automatic license replacement or external data redistribution. Record actual dependency resolution and lock provenance before a release; source requirements are not a complete SBOM.

## Persistent data and contract compatibility

- Canonical /data: existing model/cache/job/background/annotation/visual/summary and pairing state. Keep volume and database ownership; do not mount them into an independent worker. Inventory actual deployed schema/version and sizes read-only before migration.
- Heavy work directory (default repository/work; override --work-dir): history.json keyed by ABS item; per-book checkpoint directories keyed by AudioIdentity.cache_key() and 16-character SHA-256 profile key, canonical window files by start_ms. Preserve source/item/audio revision, language/profile, exact coverage, cue offsets and times. Keep work root configurable; never infer titles from cache hashes.
- Heavy delivery and review directories, notation candidates, enrichment artifacts, private stem-qualification reports: inventory exact path names, schemas, checksums and dependencies locally; keep raw content, credentials and book identifiers out of Git. Known schemas include fitbaus.heavy-transcript/v1 (32 MiB maximum bundle), fitbaus.epub-enrichment/v1, fitbaus.epub-delivery-candidate/v1, fitbaus.notation-annotation-candidate/v1. Canonical receiver rechecks source manifest and exact profile/coverage, transactional replacement and quotas. Preserve immutable artifact IDs, source fingerprints and old policy admission. No destructive cache retirement.
- The Heavy source pins Large-v3 FP16 model revision edaa852ec7e145841d8ffdb056a99866b5f0a478, beam5 segments-v1 and language suffix. Do not rename or silently reinterpret profile strings. Keep 300,000 ms window contract; duration/partial final windows and existing resource limits remain authoritative.
- Freeze Measurement development reference: 703 recognized, 7,000 cues, 112 windows, evidence SHA-256 7e4ebcb59d9cab7ad13790cd741caf22939d566a1881e5695867cb2e669818a0, transcript SHA-256 80e0f655ea578d2c274da0d5d2ac30e92e90e7fd0dab78506373cd7c6c18bdeb, policy v16/v12/v18. Original immutable baseline 678 remains untouched. Recognition delta review does not qualify renderer bytes, end-to-end semantic accuracy or playback. Heavy #99 independent tooling exists; actual holdout scoring remains pending.

## Proposed history-preserving migration

Prefer merging the Heavy history on a dedicated integration branch, with a relocation commit that moves Heavy sources/tests/static assets into a collision-free namespace before merging histories. Preserve original commit ancestry and authorship; do not squash-import the historical tree. Candidate layout: transcriber/workbench/ for runtime code, tests/workbench/ for behavior tests, tools/stem-research/ or a distinct optional package for research. Exact package names and CLI wrappers are provisional until import graph and entrypoint review. First verify licensing and rehearse against disposable clones; compare complete trees and verify both ancestor heads. Keep canonical Dockerfile, compose, CI scripts and production API as the baseline. Add compatible Windows Workbench launcher and optional GPU setup; use same shared production modules rather than a second copy. No production deployment from migration branch. Keep original Heavy repo available until C.4. History may contain data that cannot be redistributed; inspect before importing; if blocked, retain history in the original private archive with explicitly approved migration mechanism instead.

## Baselines and rollback evidence required before implementation

| Gate | Evidence | Status |
| --- | --- | --- |
| Source ownership and dependency inventory | above map, pinned trees, complete local data manifest and resolved dependency/license review | source-level draft, local inventory pending |
| Independent recognition | two unseen retained books, blinded labels, per-title precision/recall and FP rate; decide bounded exit explicitly | pending, not passed |
| CPU baseline (Vega) | current image digest/tag, git revision, compose configuration with secrets redacted, health/readiness, model availability, paired API contract checks; disposable verified backup/restore of data; existing limits | read-only runtime metadata collected; remaining evidence pending |
| GPU baseline (Titan) | current checkout + engine pin, local CI core and applicable research/render suites, real CUDA model/device readiness and bounded transcription benchmark, representative Workbench/EPUB and staged artifact operations in disposable scope | read-only runtime metadata and CUDA enumeration collected; remaining evidence pending |
| Renderer parity | same input, explicit policy, dependency/worker hashes, output validation and provenance; do not bless lock differences from recognition-only result | pending |
| Migration rehearsal | disposable clones, complete ancestor checks, no path collisions, preserve schemas and entrypoints, same tests, CPU startup without GPU imports, local GPU launcher parity | history/tree rehearsal passed; runtime parity pending |
| Rollback | immutable old revisions/images, validated volume backup and separate work backup, restore dry run, legacy import still available; document irreversible changes before they exist | data restoration passed on both hosts; startup, permissions and off-host durability pending |

Preserve existing installs and data until rehearsal passes. Use new disposable volumes and work roots for qualification, never point both writers at production data. If C.1 breaks parity, revert the integration branch or return to old checkout and existing image; if a later schema changes, restore from verified pre-upgrade backup, not blind downgrade. Do not delete checkpoints, archive Heavy, touch production credentials or migrate the live volume in C.0.

C.2 is a separate security gate: current Workbench binds 127.0.0.1:8780 with interactive ABS credentials and host checks. Local trust cannot be extended to LAN by changing bind address. Require authenticated operator sessions, source authorization, CSRF/origin controls, secure transport and bounded browser API; keep passwords out of browser/worker/CLI and logs. C.3 direct publication must retain manifest rechecks and server-owned transactions, admission, live playback priority, cancellation and recovery. C.5 remote GPU remains optional.

## Decision / next action

C.0 static preparation is compatible with unresolved S.2I.6. No runtime change in this PR. Complete the bounded independent evaluation or explicitly agree to defer it with an evidence limitation before C.1. Heavy project license is confirmed; third-party rights and history review remain required. Collect read-only runtime baseline and sanitized inventory on both hosts; then implement a disposable migration rehearsal. No measured resource improvement, deployment or physical qualification claimed.

## Read-only C.0 baseline collector

The standalone stdlib collector scripts/consolidation-baseline.py reports runtime package versions, optionally sanitized checkout revisions and tracked dirty status, and bounded aggregate filesystem metadata. It reads no transcript/SQLite/credential contents, follows no discovered symlinks or reparse points, emits no arbitrary filenames or book IDs, and never writes to the data root. Run only against trusted existing directories; this is not an atomic snapshot, content hash manifest, hostile filesystem sandbox or backup. An optional GPU probe queries ctranslate2 device count without loading the model. A zero device count or failed probe does not authorize CPU fallback. Files outside recognized groups are counted as other. Incomplete scans report nonzero exit status; none of these results qualify migration, backup or physical inference.

On Vega in the canonical repository, stream the collector through the existing container (do not install dependencies or restart it):

```sh
git rev-parse HEAD
docker compose ps
docker compose images
docker compose exec -T transcriber python - --role cpu --data-root /data < scripts/consolidation-baseline.py
```

On Titan in the canonical repository, run using the Heavy virtual environment and existing work directory:

```powershell
$heavy = 'C:\dev\project\fitbaus-heavy-transcriber'
& "$heavy\.venv\Scripts\python.exe" .\scripts\consolidation-baseline.py --role gpu --data-root "$heavy\work" --repo-root "$heavy" --probe-cuda
```

Use actual configured work root if overridden. Review output before sharing. These commands establish only metadata/package/CUDA enumeration and observed container state. Separate verified backup/restore, resolved license/dependency review, GPU transcription and renderer qualification, and rehearsal remain outstanding.

## C.0 operator baseline evidence (2026-12-02)

Vega checkout `f1d21acc3c06b7a5eaae3931affae4e2c4e026fe`; running Linux AMD64 image ID prefix `e61dfb2612f6` (1.88 GB as reported by Compose), healthy for two days. The checkout is not proof of the running image's source revision. Python 3.12.16; metadata scan 61 entries, 724360242 bytes (logical file sizes), no read errors, skipped links or truncation. Titan Heavy checkout `ba1fe6cf272839dea1cb49c032f92bec50217cd4`, shared engine `651cd6ae1939d4f7258952c9fbd2ef6a45b94c37`, both tracked-clean; Windows AMD64 Python 3.12.10, one CUDA device enumerated. Metadata scan 10,136 entries, 372828028 bytes, 175 checkpoint files, 9 notation files, 3 delivery files, 3 enrichment files, 18 qualification files. Other group 345358977 bytes: preserve it without guessing contents. Both environments report identical six inspected dependency versions: faster-whisper 1.2.1, ctranslate2 4.9.1, Pillow 13.0.0, av 19.0.2, huggingface-hub 2.5.0, tokenizers 0.23.3. This is non-atomic metadata, not verified backup, actual inference or renderer parity. Transcriber #90 merged with CI #705 pass. Heavy #101 CI #222 passed and has merged.

## Disposable history/tree rehearsal

The new scripts/consolidation-rehearsal.py takes two trusted local full Git checkouts, captures their committed HEADs and uses a temporary repository with no working-tree checkout of imported files. It fetches only from local paths, requires matching committed LICENSE blobs and ordinary portable tracked files, builds a relocation commit under legacy-heavy/ with Heavy HEAD as parent, then constructs a two-parent merge with canonical HEAD first. Git tree equality verifies every original path, blob and executable mode; connectivity and parent/ancestor checks prove both histories reachable. Case-insensitive file/directory collisions and prefix occupation fail closed. Uncommitted/untracked data are not imported. The temporary repository is deleted automatically, and no refs, pushes, deployments, workflow runs, runtime data, or source checkout changes are initiated. The recorded tree SHA is evidence, not a retained artifact or integration branch. The prefix is intentionally provisional: this is a history/tree feasibility test, not the final runtime namespace. It does not inspect old commit contents for secrets or rights, or test the merged runtime. Do not publish a combined history before rights and history review.

After merging Heavy #101 and this PR, on Titan from canonical Transcriber:

```powershell
$heavy = 'C:\dev\project\fitbaus-heavy-transcriber'
git -C $heavy pull --ff-only
git pull --ff-only
py -3.12 .\scripts\consolidation-rehearsal.py --canonical . --heavy $heavy
```

Expected verdict HISTORY_TREE_REHEARSAL_PASS. No runtime files or backup copied. Record the report and proceed only after actual backup/restore planning and outstanding S.2I.6 exit decision. Git SHA-1 full history and matching root license are required; failed preconditions must be corrected, not bypassed.

## History rehearsal evidence

Operator report: HISTORY_TREE_REHEARSAL_PASS on Titan. Canonical `9f706f3548034d376d417d85ccdeaa4462b481a4`, Heavy `4754322ca1fceb273fb7f3822118790a4de34d26`; 162 + 248 = 410 tracked files, combined tree `3c86abe759451cf03d956c73d8c5583503564c81`, both histories reachable, license identical, temporary repo removed, no publication. History rights review, runtime parity and backup remain unqualified.

## C.0 cold backup and restore rehearsal

The existing release installer backup procedure remains supported. Its tar listing alone is not restoration evidence. The new standalone verifier accepts a private cold uncompressed tar, refuses links, special files, traversal, path collisions, incomplete parents and oversized input, extracts ordinary files into a fresh disposable directory without invoking archived code, hashes every restored file, and verifies CPU SQLite integrity on the disposable copy. It does not preserve or qualify ownership, ACLs, modes, application startup or off-host durability. For Titan capture it also compares exact file paths, bytes and SHA-256 to the stopped source before and after capture and verification. No data or filename manifest is printed. The archive hash and aggregate counts are safe for the operator to review before sharing. Keep backup contents private; partial archives are not qualified. Run only with trusted cold source and private backup directory, no concurrent maintenance/writers. No automated deletion of backups.

Vega source Compose deployment only, during an idle maintenance window: the helper confirms one running container with a named /data volume and no other running container using it, records image ID and checkout separately, privately copies .env and compose.yaml, stops the exact container, captures tar through the same local image with a read-only volume and no network, and restarts that same container before verification. No new image pulled or service recreated; an EXIT trap attempts restart on failure, but cannot guarantee restart after host failure or forced termination. Check service health and resume any interrupted authorized jobs. Custom overrides, release and NAS deployments should use their existing cold backup procedure and verify-cpu against its completed data.tar. Ensure sufficient private disk space for archive and scratch. Do not run while cycling or preparing books. A locally retained image ID alone is not an image backup; keep original image and separately save it to private backup storage before migration. Capture any external configuration/secrets separately without exposing contents.

```bash
bash scripts/consolidation-vega-backup.sh --confirm-stop
```

Titan: close Heavy Workbench and wait for all transcription/enrichment writers to finish. Use actual configured work root if different. Run from canonical checkout. Use a fresh filename in a private user directory on a drive with adequate free space; Windows ACLs inherit from parent and are not independently validated.

```powershell
$heavy = 'C:\dev\project\fitbaus-heavy-transcriber'
$backup = Join-Path $env:LOCALAPPDATA 'FitBaus\backups'
New-Item -ItemType Directory -Force $backup | Out-Null
$archive = Join-Path $backup ('work-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.tar')
py -3.12 .\scripts\consolidation-backup.py capture-gpu --source "$heavy\work" --archive $archive --confirm-workbench-stopped
```

Expected DATA_RESTORE_REHEARSAL_PASS for each role. Share JSON summaries only. Copy qualified archives to separate protected storage and verify the recorded SHA-256 there. Separate application startup/rollback rehearsal with old image and restored volume, permissions verification and model cache outside the work root remain pending. This is not a live restore or migration authorization.

## Cold backup evidence (2026-12-03)

Transcriber #92 merged at `4e398318bb3d236994ae65873d45b8b58eb95608`, CI #713 passed. Operator reports DATA_RESTORE_REHEARSAL_PASS on both hosts. Titan: archive 390963200 bytes, SHA-256 `98cd84879edfa3966261c994b32a173f81c5afe59bd563f58881ab8bec6df6ca`, 10105 files, 31 directories, 372828028 restored bytes; exact cold-source comparison passed. Vega: archive 724408320 bytes, SHA-256 `13fc7b1c6375214a8f9a6df11437f6b391a3da6c55c0192ccedd356d0b2b8cf5`, 40 files, 21 directories, 724360242 restored bytes, eight SQLite integrity checks passed; original service healthy after restart. Vega did not compare every source file to the archive independently. Both match earlier logical-size baselines, verify restored file hashes and remove scratch directories. Retain private archives. Application startup against restored data, ownership/ACL, off-host copies, image retention and full rollback remain unqualified.

## Heavy history content review

The current Heavy source registry distinguishes independently authored mathematical facts and aliases, reference-only bibliographic admission, and candidate/pending content sources. No permission to redistribute third-party textbook prose, illustrations or datasets follows from project AGPLv3 alignment. Current .gitignore excludes work, .upstream, .venv and .env; this does not prove their absence from old commits. The inspected recitation calculus fixture contains authored formula/alias/negative examples, not a retained transcript; this single example is not a full corpus review.

Run the new local heuristic scanner from the canonical repository. It enumerates all unique objects reachable from exact Heavy HEAD, including deleted historical blobs and tree entries, not unrelated refs or reflogs (which are not part of the planned merge ancestry). It refuses shallow repositories, missing objects or an excessive scan budget; does not fetch, checkout, rewrite or execute imported content. It flags likely credentials, private-data names, structured retained artifacts, binary/non-UTF-8 blobs and uninspected oversized objects. Commit messages are included in credential heuristics. It prints counts only and creates a private exclusive report outside the Heavy checkout with object IDs and rule labels, no excerpts, filenames or matched values. The report hash binds the triage list; report contents are not intended for Git. Run in a private directory, share only stdout. The report may include false positives, especially synthetic credential tests. A zero exit code means scan completed, not history cleared. Oversized uninspected objects give nonzero status. No automatic allowlist or approval.

```powershell
$heavy = 'C:\dev\project\fitbaus-heavy-transcriber'
$review = Join-Path $env:LOCALAPPDATA 'FitBaus\history-review'
New-Item -ItemType Directory -Force $review | Out-Null
$report = Join-Path $review ('heavy-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.json')
py -3.12 .\scripts\consolidation-history-audit.py --heavy $heavy --report $report
```

Review each flagged object locally (use git -C <Heavy> cat-file -t <object-id> and git -C <Heavy> cat-file -p <object-id> privately; never paste secret values or copyrighted excerpts). For a tree, inspect flagged path components and the commits/paths referencing it. Document reason, object ID and disposition without content. Rotate any actual exposed credential; do not merge an offending history unchanged. Resolve third-party corpus and asset provenance separately; heuristic scanning cannot detect all secrets, private prose, or license conflicts. If history cannot safely be published, preserve the original repository privately and agree on a sanitized import rather than publishing the original ancestry. Freeze the audited commit for the actual migration. No publication authorization from this tool. S.2I.6 independent evaluation exit remains pending before C.1.
