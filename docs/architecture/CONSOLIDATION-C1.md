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
