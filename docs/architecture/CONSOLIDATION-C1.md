# C.1: Behavior-preserving codebase consolidation

Approved direction: one product, one repository, optional execution modes. Freeze grammar at reviewed 703-expression development reference. S.2I.6 independent measurement deferred until after consolidation, not passed. Preserve its infrastructure and private evidence. No new features during initial import.

## C.0 handoff

Canonical inspected `dc705fb9fa3f12138123d3f0d9241c21986dddcb`, Heavy exact audited `4754322ca1fceb273fb7f3822118790a4de34d26`. Operator reports 1803 reachable objects (948 blobs, 279 commits, 576 trees), 11226427 bytes, all inspected, zero heuristic findings, private report SHA-256 `71502e49162f5ecb40e957593a58ac3eff2f7533773f610e10ad534c6149fc40`. Matches prior history rehearsal HEAD. Both projects public; project license AGPLv3 identical. Heuristic scan is not rights clearance or proof of absence of secrets/private prose. Source registry distinguishes independently authored facts/aliases and bibliography-only references; pending third-party content remains unapproved. Operator must confirm historical material and third-party notices are suitable for redistribution before pushing original history to canonical public repository. If unresolved, retain local integration only; do not rewrite or publish history automatically. Data restore checks passed on both hosts; image retention, off-host copies, restored runtime startup and permissions remain C.1D/C.4 gates.

## C.1A local history import

The existing rehearsal now supports retaining a verified integration ref in a new separate local directory. Require exact audited Heavy HEAD, full history, matching licenses, exact union of canonical tree and Heavy tree under legacy-heavy/, no case collisions, connectivity and ordered parent checks. Only committed objects, no live files. Use operator's configured Git identity for the two new commits; prior ancestry and authorship untouched. No network fetch, automatic push, checkout, deployment or main update. The new directory must not exist; on failure keep for local investigation or choose a fresh directory. No generated files under either source checkout. Local creation does not authorize publication.

On TITAN from canonical repo after merging the preparation PR:

```powershell
git pull --ff-only
$heavy = 'C:\dev\project\fitbaus-heavy-transcriber'
$stage = 'C:\dev\project\fitbaus-c1a-integration'
py -3.12 .\scripts\consolidation-rehearsal.py --canonical . --heavy $heavy --retain-dir $stage --expected-heavy 4754322ca1fceb273fb7f3822118790a4de34d26
```

Expected LOCAL_HISTORY_IMPORT_READY. Review output and resolve provenance gate before any push. Only after approval, use the canonical remote URL and non-force push of the specific integration ref (never --all, --mirror, or main). Open PR to canonical main and merge using a merge commit, not squash/rebase; verify audited Heavy HEAD remains ancestor of main after merge. CI must pass; nested legacy workflows not active at repository root. Keep canonical runtime/build unchanged and Heavy repository intact.

## C.1B package relocation

Provisional mapping: legacy-heavy/app.py and web assets to transcriber/workbench; heavy.py's GPU backend into optional transcriber/backends/cuda.py, library/SSH/checkpoint logic into workbench modules, companions and EPUB pipeline into transcriber/enrichment; research corpus and evaluator into research/stem, keep shared canonical transcriber/stem. Keep existing path/CLI compatibility where practical. Inventory each ROOT/__file__, imports, subprocess worker paths and static asset references; explicit --work-dir must preserve existing work data. Remove .upstream only after exact shared source/policy equivalence with pin 651cd6ae1939d4f7258952c9fbd2ef6a45b94c37. No duplicate engine, no schema change, no new network binding. Preserve old launch and SSH publication semantics, all profile strings and content digests. Ensure CPU Docker context excludes research assets, optional dependency installs and local work; no mandatory CUDA.

## C.1C CI and launchers

Keep core server and container qualification, Windows Workbench tests, separate research and renderer suites, existing local CI RESULT/TOC semantics. Resolve same-named tests without overwriting. Real GPU inference separate from ordinary CI. No accidental publication of nested legacy workflow or release artifacts. Node24 and pinned renderer dependency identities reviewed rather than silently regenerated. Add appropriate ignore rules before local runtime use.

## C.1D behavior qualification

Verify CPU startup and API parity on disposable volume, no GPU imports required; Titan Workbench loopback and GPU FP16 capability/inference, retained checkpoints and EPUB delivery, SSH staging, 703-expression reference with exact recognition evidence, renderer/cache policy equivalence, unchanged source authorization and legacy import. Validate actual restored runtime using matching old image/config and protected scratch data; retain verified old software/image and off-host backup, validate ownership/ACL. Report separate physical qualification and limits; no production cutover before C.4. If failure, keep original deployments and revert integration changes, no destructive data conversion.

C.2 secure server-hosted UI then backend-independent enrichment and optional GPU deployment. C.3 unified registry/orchestration and validated direct publication. C.4 migration/release qualification and archive Heavy only after supported rollback. C.5 optional distributed GPU. See canonical roadmap.

## C.1A merged; C.1B.1 canonical binding

Maintainer confirmed historical redistribution clearance. PR #95 merged using a merge commit `27403c317355ca9312d23ad807b3560c1adeb5d5`; CI #724 passed. Verified 416-file exact tree `16b782ab191b1f8b6135c8465c533a04eb1b8989`, Heavy ancestry reachable, no runtime changes. The 67 tracked blobs in transcriber/ match the Heavy upstream pin 651cd6ae1939d4f7258952c9fbd2ef6a45b94c37 exactly (no additions, deletions or modifications). C.1B.1 removes the separate clone prerequisite while keeping the provisional legacy-heavy layout and existing workbench CLI, work root, renderers and policies. The transitional shared_checkout helper explicitly selects the adjacent canonical package; a different already-imported package fails closed. Canonical source checkout uses LF to maintain historical source-digest identity on Windows. The old standalone Heavy repository is untouched. Do not delete old .upstream, .venv, work or model caches; use explicit --work-dir when launching from the combined checkout. Windows core CI is restored at the canonical workflow root, without GPU or research downloads. Research and renderer suites remain separately runnable in legacy-heavy until C.1C. Historical README entries describing old pins remain historical, not current installation instructions. No actual GPU, physical playback, artifact/render parity or runtime startup claimed until C.1D.

## C.1B.2A: Backend and pure enrichment package relocation

C.1B.1 merged at `47562bbbd6058133006bedb62dfcc53a6dc544f7`, CI #728 passed (Windows Workbench, Linux tests, Linux container). Move the optional CUDA implementation and unchanged Large-v3 profile constants into transcriber/backends/cuda.py, and the six companion/EPUB modules into transcriber/enrichment/. The only enrichment implementation changes are relative imports. Legacy module names remain thin module-identity aliases, including patch points for existing regression tests; no copied implementations. GPU imports remain lazy and CUDA FP16 failure remains explicit. Canonical imports of the relocated modules do not require the Workbench, renderer install, GPU packages or research checkout. Add standard-library mock tests for GPU invocation, no fallback and import isolation, plus legacy identity tests. No changes to default work directory, checkpoint keys, schema, bounds, renderer, publication, image dependencies or deployment. Delivery normalization/vector worker and Workbench server/UI relocation follow separately; do not launch against a new empty work root inadvertently. Physical inference and restored runtime parity are pending.

## C.1B.2B: EPUB delivery and vector renderer

C.1B.2A merged at `fd27f6aa04a6504f46bbaecd634bcaabe5d19da8`; CI #732 passed. Move epub_delivery and epub_vector to transcriber/enrichment, with relative imports and no research-package initialization. Preserve static-rgba-png/v2, bounded worker calls, canonical raster/SVG/PNG validators, exact artifact serialization and publication contracts. Move the existing MathML/SVG worker and dependency manifest as the original Git blobs (worker e4f29123f8572e1c3f840d147cc9ea82a9341be4; manifest ddb7b26b0f5d0d963e34fd25cdbe37d37cde2ce1). Separate npm environment remains intentional; no dependency resolution or notation policy change. Root ignore rules exclude generated dependencies/lock; CPU Docker context excludes optional EPUB worker assets, and no new Node installation is added to the CPU image. Existing canonical notation renderer remains untouched. Legacy epub_delivery module invocation retains its original default work directory; canonical module invocation requires explicit --work-dir to avoid accidentally using empty or unrelated storage. The legacy import aliases are identical module objects so patches and validation behavior remain consistent. Core Workbench CI installs dependencies in the new renderer directory; existing real vector regression tests retained. No live filesystem migration or deletion of old ignored files. Dependency transitive lock and physical renderer/retained candidate parity remain C.1D work; this move alone does not qualify reproducible PNG output. Next: Workbench server/UI relocation.

## C.1B.2C: Workbench package relocation

C.1B.2B merged at `7b353d8da66370c222dfa813f796b36e57effb35`; CI #736 passed. Move the Workbench server, operator authentication, SSH/library/checkpoint coordinator and visual review to transcriber/workbench; relocate all five static assets as exact Git blobs. Keep the existing loopback-only HTTP server, host/origin checks, local login, jobs and staging semantics. No changes to API routes, checkpoint formats or source credentials. The canonical entry point python -m transcriber.workbench requires explicit --work-dir; legacy app.py/run.bat and module identity aliases retain their existing default under legacy-heavy/work. Coordinator ROOT deliberately remains the legacy research work-root anchor until C.1B.2D; canonical web assets are resolved independently. Root CPU Docker context excludes Workbench entirely in this phase, so the old CPU service does not expose the operator UI or add GPU dependencies. Existing Windows HTTP and review regression tests remain active, with new alias, asset and dependency-isolation tests. No live service startup or physical playback qualified. Next: research isolation and unified CI.

## C.1B.2D: Research isolation

C.1B.2C merged at `10e28b63cd56ec5fdcc46f21b45a6b7bf86776ca`; CI #740 passed. Operator supplied local tests and container PASS, including offline notation rendering, synthetic CPU and API verification, and disposable NAS recreation. Output excerpt had one skipped test and no final aggregate summary; no physical production or GPU qualification inferred. Move research STEM package, original 106-file corpus tree and 16 recitation fixtures to research/stem outside production Docker context. Preserve original blob identities except explicit package imports, fixture path, initializer and current README guidance. Canonical research imports use research.stem; legacy commands from legacy-heavy/ resolve the moved source through the transitional stem package path. Do not mix research namespaces in one interpreter; legacy test patch points remain until C.1C. Existing research work-root defaults and source-bound historical evidence retained. Canonical and legacy import checks run without optional GPU libraries. Research and renderer qualification restored as separate path-filtered PR/manual workflow, not ordinary CPU CI. No external dataset download, recognition-policy change, new admission, production deployment or retained-data migration. Old generated local dependencies may remain ignored; install renderer dependencies at the new research path. Independent STEM accuracy remains deferred. C.1C will unify launchers/test layout and remove transitional aliases as appropriate.

## C.1C: Unified CI entry points

C.1B.2D merged at `6d70746f233187d2bbb879374c78c7b64c746c18`; both CI and STEM research qualification passed. Root launchers expose production tests, container, workbench (core alias), stem and renderer, plus full for all five. Root all/default remains production-only; legacy all/default retains its previous meaning. Windows production continues through WSL2; Workbench/research use native Python 3.12, with Node 24 only where required. GitHub Actions invokes the root launchers, retaining separate jobs and research path filters. Child summaries preserve individual checks but suppress duplicate final RESULT/TOC; the outer launcher propagates failures. Full runs independent suites after ordinary failure and stops on observed interrupt codes. No test files are merged across namespaces: same-named tests and legacy patch points remain isolated by process rather than risking accidental discovery collisions. No dependency version, Docker context, artifact, work root or runtime changes. Physical qualification remains C.1D; existing legacy aliases are retained until their consumers can be migrated independently.


## C.1D physical qualification evidence (2026-12-03)

Qualified baseline: `702825120d5bad34633a8a8a1081b9eb71865aba` (C.1C PR #101, CI and STEM research qualification passed). The following are operator-reported physical results, not newly executed CI jobs. No production cutover or removal of Heavy is authorized.

- C.1D.1/2: Distributed suite qualification: TITAN production tests ran 491 cases in 61.468 s (490 passed, one Linux FFmpeg skip), compilation and shell validation passed; default aggregate failed because Docker was absent in WSL. Operator subsequently confirmed Workbench, STEM and renderer suites passed. VEGA production tests and disposable source/release container checks passed, including synthetic CPU transcription, API and NAS persistence. Do not report TITAN full aggregate as passed. Per-suite output for the three operator-confirmed native passes was not supplied.
- C.1D.3: Canonical CUDA FP16 backend physically transcribed 6.533 s synthetic speech with one CUDA device, cold 5.396 s and warm 0.290 s (RTF 0.0443); exact cold/warm cue match. No sustained throughput or CPU fallback claim. Canonical Workbench loopback startup, catalog/cover/companion UI and idle status verified using disposable work storage.
- C.1D.4: Exact retained recognition parity against the C.0 development reference: 703 recognized expressions, 7000 cues, 112 windows; recognition evidence SHA-256 `7e4ebcb59d9cab7ad13790cd741caf22939d566a1881e5695867cb2e669818a0`. Compared with the older 678-expression baseline: 670 unchanged, 33 additions, eight removals, zero changed. This is not independent recognition accuracy. Synthetic notation renderer: six of six exact PNG hashes/dimensions. Retained EPUB delivery: three of three exact serialized artifacts, 763 timed occurrences, 710 PNGs summed across artifacts, 1220 withheld for missing timing evidence. Full retained notation: 703 candidates, 430 unique PNGs, 112 windows, 7000 cues; exact annotations, PNGs and window evidence; raw artifact SHA differs only in renderer worker hash. Old worker checkout CRLF, canonical LF, identical Git blob `c7b3ea895b8af144c800dcc6c50fc2a7e1fa370d`. Do not reinterpret raw provenance as interchangeable, rewrite historical artifacts, or weaken receiver validation. The physical checks used copied local lockfiles and npm ci, not a fresh resolved graph.
- C.1D.5: Isolated VEGA receiver imported a complete authorized Large-v3 transcript with 112 windows/7000 cues and exact retained SHA-256 `80e0f655ea578d2c274da0d5d2ac30e92e90e7fd0dab78506373cd7c6c18bdeb`. EPUB visual candidate: 454 occurrences, 421 PNGs, 207 withheld for missing timing; 5950500 bytes. Notation: 703 occurrences, 430 PNGs, zero withheld; 1171396 bytes. Both fresh SSH admissions and both identical duplicate reuses passed. Eight negative SSH requests rejected for exact expected reasons (incorrect artifact digest, invalid authentication, forged playback qualification, incorrect transcript digest, for each artifact); transcript and both candidate hashes, sizes and row counts unchanged after each rejection. Recreating the container with the same image/volume yielded healthy startup in 6.1 s, exact content parity and SQLite/foreign-key integrity. Playback and independent edition/semantic accuracy remain unqualified.
- C.1D.6A: Historical VEGA archive restored to independent volume: 40 files, 21 directories, 724360242 bytes; exact file hashes, POSIX UID/GID and mode bits verified before startup. Consolidated runtime started offline as UID/GID 10001; storage write probe and database checks passed per final operator verdict. Original archive unchanged and restored container stopped. Initial doctor check incorrectly expected source-connected readiness; corrected test requires liveness and HTTP 503 source_not_configured when source deliberately absent. Historical model qualification records survived; these are not new inference measurements. Full ACLs and source-connected retrieval are not qualified.
- C.1D.6B: Historical TITAN Workbench restoration remains unconfirmed. Preflight halted before extraction because legacy-heavy/run.bat had a line-ending-only tracked diff (empty diff ignoring CR at EOL). Exact baseline HEAD confirmed; operator advised to restore only that file and retry. Do not infer pass from earlier cold archive extraction or the earlier fresh Workbench startup.
- C.1D.6C: Exact original local image started offline using a separate pristine restoration of the pre-consolidation archive, not the upgraded volume. All 40 files/21 directories and owner/mode checks passed; UID/GID 10001 write access, eight SQLite integrity and foreign-key checks passed. Original runtime stopped. Initial export verifier assumed configuration digest equals image ID and failed; subsequent OCI graph verification and archive checksum passed. Original image archive SHA-256 `c35e5837602bc7c650c3acea2fa1e7f2db54e4697053795844ae8c86252d2b2c`. Image ID can be an OCI manifest/index or configuration digest; verify the actual identity and referenced blobs/rootfs metadata. Independent Docker load and connected rollback remain unqualified.
- C.1D.6D: Reciprocal off-host archive transfer and destination verification requested; no result yet. Local backup presence is not off-host durability, and same-site reciprocal copies are not disaster recovery or proof of encryption at rest. Do not close C.1D.6 until outstanding gates are resolved or explicitly deferred.

## C.1D.7 reproducibility remediation

The existing root .gitattributes already specifies LF for shell scripts and CRLF checkout for batch scripts, and LF checkout for canonical transcriber text. The imported legacy-heavy/run.bat blob contains CRLF directly; normalize its Git blob to LF while preserving CRLF checkout and exact command text. Explicitly pin LF for research renderer JS and JSON too. This is checkout hygiene, not a change to renderer provenance algorithms. Keep historic raw SHA-256 identities and validators intact. Do not renormalize unrelated historical files wholesale.

Next collect the three exact local package-lock.json files from the qualified environments: transcriber/stem/delivery_renderer, transcriber/enrichment/delivery_renderer, and research/stem/renderer. Inspect npm lock version, declared dependency/engine agreement, registry URLs and integrity entries, platform-specific optional dependencies and absence of credentials. Retain exact qualified lock bytes where possible; do not substitute a newly resolved graph and claim physical parity. Commit reviewed locks, change Docker and CI/setup/documented installs to npm ci, and ensure the production lock is included in the Docker context. Requalify Windows and Linux renderer outputs and provenance, including existing retained artifacts, before closing this gate. Do not rewrite existing candidates, collapse distinct raw worker digests, or change recognition policy.

## Community deployment invariant (C.2 onward)

The qualification hosts are examples only. Product configuration must not assume their hostnames, IP addresses, paths, credentials, operating systems or GPU. Preserve CPU-only standalone deployment, optional local CUDA acceleration, and explicit opt-in remote workers. Hardware availability and resource limits must be discovered/configured rather than inferred from machine names; no mandatory cloud provider. Secure server-hosted UI, source authorization, worker registration, scheduling and publication belong to C.2/C.3. C.4 requires documented generic installation, upgrade, recovery and rollback on supported deployment types before retiring Heavy. Other GPU vendors and multi-worker distribution need separate qualification, not an implied compatibility promise.

### C.1D.7B: Retained dependency locks

Five original/canonical lockfile copies were collected from the qualification workstation. Each contains 31 dependency package entries, including all 12 Resvg platform-specific optional entries, public npm HTTPS tarball URLs and SHA-512 integrity metadata. Historical notation and EPUB locks differ from their canonical copies only by CRLF versus LF. The research lock was recovered from the original Heavy checkout; its package graph matches EPUB, with the distinct research root name and Node engine requirement preserved. The notation graph differs from the EPUB/research graph in glob (14.0.7 vs 14.0.6), lru-cache (11.5.4 vs 11.5.3) and path-scurry (3.0.3 vs 3.0.0). Preserve each graph, rather than update dependencies as part of consolidation.

| Canonical LF lock | SHA-256 |
| --- | --- |
| Notation | `dc94498be3f2621fa64e003ae0b23576df2e73adf1ae31d267e9b24c6d8f5a44` |
| EPUB | `3377770ccf237d454977bc085eaa6112025fa73c734998bd72f47dfe2f1fe51b` |
| Research | `82e2ffe3b1626bebcb0d6b100e2d11c35a41846a914f7e9d5aab348cdd4a7472` |

Original CRLF notation lock SHA-256: `d413cf8da5e00e73fe46b05dfe714b4ba1981733940150df9995014815289503`. Original EPUB: `829829601cdf565a8251884273fa3661d387a029b7f0db8e999ad4e90e9df2cb`. Original research: `0edd8acf28369fe456547c9de16b075a74ea7cbc0c1c0110026ca01b767ed753`. The committed Git blobs were independently compared against the uploaded normalized bytes. No historical artifact, worker implementation, recognition policy, or admission validator is rewritten. Raw historical provenance is preserved, not reinterpreted as equivalent. Docker and local CI now consume the locks using npm ci; the Docker context admits only the notation lock, preserving the existing production/research boundary. This locks npm resolution, not Node patch versions, OS images or cross-platform pixels. Actual npm installation, Windows/Linux physical rendering and historic artifact acceptance remain qualification requirements for C.1D.7C. C.1D.6B and C.1D.6D remain unconfirmed.


## C.1D.7C: Locked renderer requalification (2026-12-04)

PR #102 merged at `504423f8e635e02c9b02ab53cca0c6a0a1104fee`; PR #103 merged at `f1fee11b172b59b0ef5aca29ea9faea4284bfa48`. GitHub Actions verified independently: PR #103 CI run 47247691896 and STEM research qualification run 47247691890 both succeeded; merge revision CI run 47252881121 succeeded. These hosted results are distinct from local physical qualification.

- Checkout migration: TITAN's old imported CRLF batch blob obstructed the fast-forward even after restoring the file. Temporarily overriding text normalization for that path, preserving the existing launcher and local attributes, and moving the two previously ignored lockfiles to a private backup enabled a fast-forward without reset/clean or silent overwrites. After restoring normal attributes, the operator reported a clean checkout at f1fee11 and exact old/new notation and EPUB lockfile hashes. This is a one-time upgrade issue for affected checkouts, not a requirement for fresh installations.
- C.1D.7C.1: Operator reported production tests: 493 run in 59.929 s, one skip, zero failures; Python compilation and shell validation passed. Separately reported production aggregate tests/container/cleanup PASS. Individual post-locking native workstation Workbench, STEM and renderer results have not yet been provided. Hosted Windows results do not establish physical workstation results.
- C.1D.7C.2: Windows x64 physical notation renderer PASS, Python 3.12.10, Node v24.11.0, Pillow 13.0.0. npm ci installed 31 packages, six of six historical PNG byte hashes and dimensions matched, repeated rendering was identical, five-expression transparency/off-white smoke passed. Exact LF lock digest as above; LF worker SHA-256 `1d73cabf79560bd2b2bd573153dbc257d9967566485421090b8fd1ac02f3548c`.
- C.1D.7C.3: Linux AMD64 production-image physical six-expression parity requested, no result supplied. Do not infer exact Linux/Windows PNG parity from ordinary container CI.
- C.1D.7C.4/4A: Full retained notation and EPUB requalification PASS after explicit provenance reconciliation. The initial whole-artifact hash expectation used the earlier CRLF lock provenance and failed, although all annotation, PNG and window hashes and the size already matched. Rebuild repeated the new artifact identity exactly; independently reconstituting the historical CRLF worker and lock bytes from the committed LF inputs recovered both historical raw input hashes. Substituting only those provenance values in memory recovered both earlier whole-artifact hashes. The raw artifact identities are distinct, and the comparison is qualification evidence only; it is not a production alias, acceptance exception, rewritten historical artifact or permission to bypass an existing provenance check.

| Notation generation | Worker EOL | Lock EOL | Artifact SHA-256 |
| --- | --- | --- | --- |
| Original Heavy | CRLF | CRLF | `d9880e3e33c66e259bc15305b5e575fd879d66419c23c56ac67e4b89d298ca90` |
| Canonical before locking | LF | CRLF | `f9bf18ea1103c45e1866a7dba234f3e129cf1100b8bce345b7d4a661821d0974` |
| Current locked | LF | LF | `f1c91d64dcf814a35f0aa653bdcf7c1d30a617d07924979d603ba5573773077d` |

Historical CRLF worker SHA-256: `11e1dd9ef399979fe292b6350f65af1b058df9928026663fb88d508f95020a82`. All three serialized candidates are 1171396 bytes. Current build took 41.531 s; the independent reconciliation rebuild took 45.5 s including its comparison steps. These are observations, not a performance guarantee.

| Notation content | Count | SHA-256 of canonical serialized field |
| --- | ---: | --- |
| Annotations | 703 | `54e11320e3a293ed6f116918806ee3bbfb769b414e494dee8867bbdcac1f364c` |
| PNG records | 430 | `43b4966bb767e10deed344492ae6b1b1f97f85efeeb234308ca0f77aa2f75671` |
| Source windows | 112 | `faad4b482cb8d73cc3c42fb5f48c13ab49149829d514df3ab55ebcb98bd8a11b` |

All three retained EPUB delivery artifacts also matched their pre-lock serialized identities exactly (three of three); 763 timed occurrences, 710 PNGs summed across artifacts, 1220 withheld solely for missing timing evidence. Individual timed/PNG/withheld counts were 454/421/207, 0/0/661, 309/289/352. Historical source evidence and transcript were reverified unchanged. No candidate was saved or published; independent semantic accuracy, edition correctness and playback remain unqualified. Repeated submissions of the same operator report are not counted as additional tests.

## C.1D.8: Evidence closure checklist

Status: **OPEN**. The physical consolidation implementation and locked Windows artifact requalification have passed the documented checks. The following four gates still lack operator evidence. Record each actual revision, result, and limitation before closing C.1; explicit deferral requires a separate maintainer decision and a documented risk/owner. A documentation merge is not an acceptance verdict.

| Gate | Status | Minimum remaining evidence |
| --- | --- | --- |
| C.1D.6B historical Workbench restoration | OPEN | Restore verified C.0 workstation archive to a new private directory; exact archived inventory/bytes, retained checkpoint and notation integrity, real offline Workbench loopback HTTP and retained visual review/PNG validation, no write to original archive/work root. Use the clean locked revision f1fee11 or a verified equivalent code tree; update the old revision guard explicitly. No downgrade of current checkout needed. |
| C.1D.6D off-host backups | OPEN | Independently verify original workstation archive on server and original server data/image archives on workstation by known SHA-256 and destination permissions, without overwrite or source changes. Preserve deployment recovery configuration securely; do not print or submit credentials. Same-site copies are not offsite disaster recovery; access restrictions and SSH do not establish encryption at rest. |
| C.1D.7C.1 local native CI | OPEN | Workbench, STEM and renderer selectors on the clean locked workstation checkout, each with result and revision. Hosted PR/merge CI is already PASS; do not repeat it solely to fill this local evidence gap. |
| C.1D.7C.3 Linux renderer parity | OPEN | Disposable production image built from locked revision; offline non-root rendering of six reference expressions; exact Windows dimensions, PNG hashes, lock and worker identities, repeated output and smoke; clean up only disposable resources. |

### Scope and handoff

No additional renderer change is indicated by the accepted Windows evidence. Do not rerun successful full-artifact parity solely for closure. Keep historical files, original image, backup archives, legacy compatibility paths and isolated qualification resources until recovery evidence is sealed. The old Heavy repository remains available. C.1 is not production migration approval.

C.2 should establish the secure server-hosted Workbench and hardware-neutral execution/enrichment boundaries, retaining CPU-only operation and optional GPU acceleration. C.3 handles orchestration, worker and publication contracts. C.4 must qualify generic installations, upgrades and rollback before any retirement of Heavy; independent Docker archive load, source-connected recovery, historical candidate handling and physical playback must be covered by the applicable release qualification. C.5 multi-worker distribution is optional. No application defaults may encode the qualification machines or their private deployment configuration. Do not claim support for untested GPU vendors, ARM64, all NAS devices or arbitrary OS versions.


## C.1D.8A/C: Restoration and native CI evidence (2026-12-04)

PR #104 merged at `1c2a42061fc299d29791bb810f9496e1166895b8`. The tree comparison against the locked qualification revision f1fee11 shows only this architecture document changed.

- C.1D.8A (C.1D.6B): HISTORICAL_WORKBENCH_RESTORE_PASS. Operator reported exact restored inventory and file hashes: 10105 files, 31 directories, 372828028 bytes. Restored notation and transcript integrity passed. Actual offline Workbench HTTP server returned all five static assets and all three retained visual review artifacts, with 710 verified PNG responses and six narration detail samples. Host/origin rejection checks passed. Original archive and restored workspace remained unchanged; no GPU model loaded or publication performed. Historical Windows ACL restoration, live source authentication and browser interaction were not tested. Retain the private restoration for recovery evidence. This closes the previously blocked offline Workbench restoration gate.
- C.1D.8C (C.1D.7C.1): NATIVE_CI_PASS. Workbench, STEM and renderer selectors all returned exit code zero on the Windows workstation. STEM: five checks passed, 8.67 s. Renderer: six checks passed, 13.61 s, including npm ci (31 packages), three renderer policy tests and five real SVG/PNG smoke expressions. Python 3.12.10 and Node v24.11.0. The aggregate report does not include the actual local HEAD or the Workbench detailed log; these are operator-reported suite results, not independently revision-attested results. Earlier locked production CI on the server and hosted CI are separately recorded above. Do not report a single-host full aggregate pass.
- Server checkout remediation: GIT_REPAIR_PASS at 1c2a420, clean tracked tree. The same imported CRLF batch blob had prevented ordinary restore/reset from leaving a clean checkout at 7028251. The repair temporarily disabled text conversion only for that path, preserved local files and attributes, fast-forwarded without overwriting ignored files, then restored the normal policy. No additional tracked source fix was necessary. The operator retained the private repair backup.

## C.1D.8D/8D.1: Linux renderer qualification and discrepancy isolation

The original exact cross-platform byte-parity criterion **failed** (LINUX_RENDERER_PARITY_FAIL), not because of an observed visual difference. The disposable Linux AMD64 production image was built at exact revision f1fee11 and ran offline, read-only, UID/GID 10001, without production mounts. All six dimensions matched Windows, repeated Linux output was byte-identical, five-expression smoke passed, and lock/worker provenance matched; zero of six final PNG hashes matched Windows. Do not relabel this original test PASS.

The follow-up RENDERER_FORENSICS_PASS compared the production rendering path with instrumented intermediate stages on the two hosts. All six Windows historical PNG references were reproduced. Both environments reproduced their own production output exactly on repeat. A separate normalization test passed the exact Linux intermediate PNG bytes to the Windows production normalizer and compared with Linux's normalized output. Results:

| Stage | Exact matches / six |
| --- | ---: |
| MathJax raw SVG bytes | 6 |
| Validated and recolored SVG bytes | 6 |
| Resvg intermediate PNG bytes | 6 |
| Resvg decoded RGBA and dimensions | 6 |
| Final normalized PNG bytes | 0 |
| Final normalized RGBA and dimensions | 6 |
| Identical-input normalization PNG bytes | 0 |
| Identical-input normalization RGBA and dimensions | 6 |

| Synthetic expression | Dimensions | RGBA pixels compared | Differing pixels | Windows PNG bytes | Linux PNG bytes |
| --- | --- | ---: | ---: | ---: | ---: |
| E=mc^{2} | 123 x 27 | 3321 | 0 | 1446 | 1571 |
| fraction 1/2 | 25 x 38 | 950 | 0 | 465 | 486 |
| integral x^{2}, 0 to 1 | 109 x 43 | 4687 | 0 | 1764 | 1935 |
| square root of 5 | 43 x 33 | 1419 | 0 | 718 | 761 |
| x^{2}=1 | 90 x 27 | 2430 | 0 | 869 | 925 |
| x^{2}=1+2+3+4 | 256 x 29 | 7424 | 0 | 2064 | 2267 |
| Total | | 20231 | 0 | 7326 | 7945 |

Maximum difference in any decoded RGBA channel: zero. Linux serialized PNGs totaled 8.45% more bytes in this small synthetic sample; no general storage or performance inference. Both runs used MathJax 4.1.3, Resvg 2.6.2 and Pillow 13.0.0 with identical committed notation lock and worker bytes. Windows Python 3.12.10, Node v24.11.0, Pillow zlib reported 1.3.1.zlib-ng; Linux Python 3.12.16, Node v24.23.0, Pillow zlib reported 1.3.1. Both reported Pillow zlib-ng 2.3.3 and Python zlib runtime 1.3.1. These are reported library features, not a complete native binary or compressor identity. The identical-input experiment isolates the observed divergence to final normalization/encoding; the native compression implementation is a plausible explanation, but the exact compressor routine has not been isolated. No production source changed. The missing Tk library warning concerns an unused GUI feature, and the Docker warning concerns a non-secret Hugging Face configuration flag. Neither invalidates these results.

## C.1D.8D.2: Revised renderer qualification contract

**Decision proposed for maintainer acceptance by merging this document:** replace cross-platform serialized PNG equality as a visual-compatibility gate with exact decoded RGBA equality, while retaining exact serialized integrity and environment-local repeatability. This is an explicit revision of the qualification requirement based on the controlled investigation, not retroactive passage of the original test.

1. **Serialized integrity:** actual bytes, lengths and SHA-256 digests remain authoritative for PNGs and complete artifacts. Different encodings have different identities. Preserve strict existing admission, source binding, validation, deduplication, historical provenance and publication checks. A pixel match never authorizes replacing bytes under an existing digest, skipping validation, treating distinct artifacts as interchangeable, or accepting stale provenance.
2. **Environment-local repeatability:** the same inputs, renderer policy and qualified runtime must reproduce exact serialized bytes. Require repeated production-path renders, valid bounded PNGs and smoke checks. Windows must still reproduce its historical byte references when qualifying the unchanged Windows environment; never reconstruct or rewrite historical stored artifacts merely to satisfy a new runtime.
3. **Cross-platform visual equivalence:** the six reference expressions must match exact dimensions and all decoded RGBA bytes (including RGB beneath fully transparent pixels), with zero differing pixels and zero maximum channel difference. No perceptual threshold, lossy tolerance or dimension-only pass. Use bounded validated PNGs and compare actual production-path output, not screenshots or substitute encoders. Record raw SVG, sanitized SVG, intermediate PNG/RGBA, final PNG/RGBA and identical-input normalization comparisons when diagnosing a discrepancy. In this qualification, all SVG and intermediate PNG bytes also matched. Preserve those measurements; any future divergence at an earlier stage requires investigation, even if final pixels match.
4. **Environment evidence:** record actual source revision, platform/architecture, image identity where relevant, Python/Node/Pillow versions, native compression feature reports, dependency lock and worker hashes, repeat results, final byte hashes and decoded pixel comparisons. The current renderer identity (policy, lock SHA and worker SHA) does not fully identify the native runtime or guarantee cross-platform byte reproducibility. Do not present it as such.
5. **Scope and future design:** keep existing renderer implementation and mandatory dependencies unchanged. No custom encoder, required Docker on Windows, forced native compressor replacement or change to artifact schemas in C.1. C.2 should design explicit runtime provenance/qualification boundaries before C.3 permits heterogeneous workers to publish directly; do not assume equal policy/lock/worker hashes imply equal serialized output. If a later protocol requires globally canonical bytes or stable semantic deduplication, define and qualify that separately with versioned migration, not by weakening byte integrity. This six-expression Windows x64/Linux AMD64 evidence does not establish exhaustive notation parity, cross-platform retained-corpus or EPUB equivalence, other architectures, semantic accuracy or playback qualification.

Under this revised visual contract, the supplied physical results meet all six reference image equivalence requirements with exact decoded RGBA, local repeatability and smoke checks. Record **CROSS_PLATFORM_VISUAL_EQUIVALENCE_PASS**, with serialized cross-platform byte parity explicitly **NOT ACHIEVED**. The proposed contract becomes accepted upon maintainer approval; no production runtime or validator changes accompany it.

## Current C.1 closure ledger (supersedes earlier open-gate status)

| Gate | Current evidence status |
| --- | --- |
| C.1D.6B / 8A offline historical Workbench restoration | PASS |
| C.1D.6D / 8B reciprocal off-host backups | OPEN: no operator result received |
| C.1D.7C.1 / 8C native CI | Operator-reported PASS, exact local revision omitted |
| C.1D.7C.3 / 8D original Linux byte parity | FAIL retained in evidence |
| C.1D.8D.1 renderer forensics | PASS |
| C.1D.8D.2 revised visual qualification | PASS evidence; contract proposed for maintainer acceptance |
| C.1D.8E final seal | OPEN |

The reciprocal backup gate still requires verified destination digests and permissions, or an explicit maintainer deferral with risk and owner. Record the local native CI revision if available; do not invent it. C.1 is not sealed by this PR. Independent image load, source-connected recovery, historical candidate handling and physical playback remain applicable release qualifications. Preserve the original artifacts, backup copies and legacy paths. No production cutover or Heavy retirement is authorized.


## C.1D.8E: Final qualification seal (2026-12-04)

PR #105 merged at `5216df6ce572340d2d7ecdee5f8e61432e218e59`, accepting the revised visual qualification contract. Post-merge CI run 47454299369 completed successfully (independently verified). Cross-platform serialized PNG equality remains not achieved; exact decoded RGBA equivalence is accepted for the six reference expressions, with byte integrity and environment-local repeatability preserved.

### Reciprocal recovery copies

C.1D.8E.1 (C.1D.6D / 8B): **RECIPROCAL_OFFHOST_BACKUP_PASS**. The operator identified two paired reciprocal backup directories and reverified the newer pair without further transfer or production changes. The server-side copy of the historical workstation archive matched the known 390963200-byte size and original SHA-256; the workstation-side copies of the historical server data and original Docker image matched their respective known SHA-256 values.

| Recovery asset | Verified destination SHA-256 |
| --- | --- |
| Historical workstation archive | `98cd84879edfa3966261c994b32a173f81c5afe59bd563f58881ab8bec6df6ca` |
| Historical server data archive | `13fc7b1c6375214a8f9a6df11437f6b391a3da6c55c0192ccedd356d0b2b8cf5` |
| Original server image archive | `c35e5837602bc7c650c3acea2fa1e7f2db54e4697053795844ae8c86252d2b2c` |

Four retained deployment configuration files (.env, compose.yaml, image-id.txt and checkout.txt) matched the destination transfer manifest; no configuration contents or credentials were disclosed. This verifies the retained copies against their manifest, not a fresh comparison with the original configuration files. The workstation destination passed the private ACL check (single current-user allow rule, protected root); the server destination directory and archive passed mode 700 and 600 checks respectively, and the server archive manifest verified. These are operator-reported read-only verification results. The older pair was not independently reverified. No claim of encryption at rest, independent Docker archive loading, historical Windows ACL recovery or offsite disaster recovery. Preserve both sets and original recovery assets until the release rollback requirements are satisfied.

### Final gate disposition

| Gate | Verdict |
| --- | --- |
| C.1A-C.1C history preservation, relocation, unified CI | PASS |
| C.1D.1/2 distributed CI and CPU source/release qualification | PASS, distributed scope; not a single-host full aggregate |
| C.1D.3 CUDA inference and Workbench startup | PASS, bounded synthetic GPU inference and live read-only catalog |
| C.1D.4 retained recognition, renderer and artifact parity | PASS, historical scope and recorded provenance differences |
| C.1D.5 isolated receiver import, staging, rejection and persistence | PASS |
| C.1D.6A historical server restoration | PASS, offline |
| C.1D.6B / 8A historical workstation restoration | PASS, offline |
| C.1D.6C historical runtime rollback and image export verification | PASS, offline; independent image load not qualified |
| C.1D.6D / 8B / 8E.1 reciprocal recovery copies | PASS |
| C.1D.7 checkout and lock remediation | PASS |
| C.1D.7C.1 / 8C native CI | Operator-reported PASS; exact local revision omitted |
| C.1D.7C.2/4/4A locked Windows renderer and retained artifact provenance | PASS |
| C.1D.7C.3 / 8D original Linux serialized byte parity | FAIL, retained; not the accepted visual criterion |
| C.1D.8D.1 discrepancy isolation | PASS |
| C.1D.8D.2 revised visual contract | Accepted; CROSS_PLATFORM_VISUAL_EQUIVALENCE_PASS |
| C.1D.8E evidence closure | Ready to seal on merge of this record |

**C1_CONSOLIDATION_PASS** upon maintainer merge of this evidence record. All required physical gates have operator evidence under the accepted qualification contract. The local native CI report is accepted as operator-reported evidence, not an independently revision-attested run; the omission is retained explicitly. No further C.1 physical reruns are required solely to close documentation. This seal supersedes earlier open-gate status, not the historical observations.

### C.2 handoff and retained obligations

The next phase is C.2A architecture and trust boundaries, followed by secure server-hosted Workbench, backend-independent execution, unified enrichment, optional CUDA deployment and runtime provenance qualification. Define resource and execution ownership, source and operator authorization, failure behavior, compatibility and security contracts before adding service exposure or direct worker publication. Preserve standalone CPU operation, explicit optional GPU use, current source-bound evidence and strict serialized integrity. No assumptions about the qualification hosts in production defaults.

C.1 closure is not a production migration, security audit, semantic accuracy certification, source-connected recovery qualification or publication/playback authorization. C.3 direct publication must retain strict source/provenance binding and explicitly account for runtime-dependent encoded bytes. C.4 still requires generic installation, upgrade and rollback qualification including independent image load, source-connected recovery, applicable historical candidate handling and physical playback, before retiring Heavy. Keep the legacy repository, historical artifacts, original archives, isolated recovery and qualification resources available. C.5 distributed workers remain optional. No production cutover or destructive cleanup authorized by this record.

### Subsequent roadmap decision

The maintainer removed C.5 from the active plan after C.1 closure. Earlier references to optional distributed workers are historical, not outstanding deliverables. The supported local CUDA and existing SSH import workflow remain in scope. See the canonical roadmap for the streamlined C.2A–C.2C, C.3 and C.4 sequence.
