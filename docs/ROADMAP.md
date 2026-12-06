# FitBaus Transcriber roadmap

Decision recorded 2026-11-30. This is the canonical roadmap for Transcriber and the planned consolidation of [Heavy Transcriber](https://github.com/markrai/fitbaus-heavy-transcriber). Implementation, CI, deployment and physical qualification are distinct statuses.

## Product direction: option C (accepted)

Finish the bounded STEM milestone while making consolidation-compatible choices, then merge Heavy Transcriber into fitbaus-transcriber before another major feature initiative. One product, one repository, multiple execution modes. Heavy Transcriber's browser GUI becomes the FitBaus Transcriber Workbench, hosted by the server even if inference executes elsewhere.

- Transcriber owns production recognition, rendering, transcript contracts and policy versions. Heavy receives necessary compatibility updates and critical fixes only until consolidation; no new duplicated production functionality.
- Keep lightweight CPU-only Linux/NAS deployment first-class. GPU dependencies, model weights and research tooling are optional. One repository does not require one heavyweight image or process.
- Preserve Workbench UX, batch jobs, checkpoints, EPUB discovery/alignment/visual enrichment and staged delivery. Make enrichment independent of transcription hardware and model, while preserving exact provenance.
- The server owns source authorization, audio revisions, model selection and publication. Workers must not write directly to server SQLite databases. GPU execution is capability-aware and qualified; no silent CPU fallback. No distributed worker platform is planned.
- Preserve the REST contract, pairing, existing data volume, bounded cache eviction, CPU quotas and playback priority. Keep the existing SSH import workflow for GPU work on another host; automatic distributed execution is outside the active plan.
- A server can host GUI/API and CPU work; a GPU-equipped host can execute locally using the existing native workflow. Server-hosted browser access needs explicit operator authentication, authorization, CSRF/origin controls, safe binding and HTTPS on untrusted networks. Do not extend the loopback-only trust assumption to LAN access.

## Current milestone: STEM recognition (S.2I)

| Phase | Status | Scope / gate |
| --- | --- | --- |
| S.2G.7 | Implemented | Shared recognition/renderer, bounded local annotation scheduling and delivery. Full hardware qualification separate. |
| S.2H.1–3 | Implemented | Scoped STEM relevance and client preference direction; uncertainty retains default and manual overrides remain authoritative. |
| S.2H.5A–B.3 | Merged | Exact prepared-window precedence, stale-job conflict and recovery, proactive reconciliation; PRs #73–75 and Trainer #197. |
| S.2H.5C.1–C.2A | Merged, deployed assessment | Read-only retirement and cache inventory, PRs #76–77. |
| S.2H.5C.2B–C.4 | Deferred | No destructive retirement, tombstone/rollback system or automatic garbage collection. Preserve bounded caches; reassess only on measured need. |
| S.2H.5D.1 | Server boundary pass | PR #78 / CI #630; Vega 36/36 checks over nine comparable Tiny windows. Physical Trainer recovery, real resubmission, replacement transcript GET and active cancellation not qualified; deferred, not passed. |
| S.2H.6 | Investigation complete, no engine change | Both failed Tiny windows retried successfully; one malformed tail cue rejected. Original second-window failure and actual tail speech unverified. |
| S.2I.1 | Merged, CI pass | Radical spellings and ordinal roots, PR #79 / CI #644. Policy explicit-notation-v10 / explicit-ast-latex-v8 / explicit-narration-v11. |
| S.2I.2 | Recognition parity pass | Heavy PRs #88–90; Measurement: 7,000 cues, 112 windows, 678/678 unchanged, zero additions/removals/changes. Renderer lock hash differs; strict PNG equivalence deferred to consolidation. Semantic accuracy and playback not evaluated. |
| S.2I.3 | Recognition parity pass | Transcriber #81, CI #658; Heavy #91, local 8/8 pass. Measurement 678/678 unchanged over 7,000 cues and 112 windows. No observed coverage increase, no render/playback qualification. |
| S.2I.4A | Development audit complete | Heavy #92, local CI pass. Measurement 329 construct markers, 323 uncovered, 80 sampled cases; keyword occurrences are not missed-formula counts. Review favors integrals first. |
| S.2I.4B.1 | Corpus review, correction pending | Transcriber #82 CI #669 passed; Heavy #93 local core 8/8. Measurement: 691 vs 678, 16 faithful additions, 675 unchanged, 3 removals, 0 modified. Two valid equations lost; one signed variable was an incomplete differential product. |
| S.2I.4B.1a | Development corpus pass | Transcriber #83 CI #673 passed; Heavy #94 local core pass. Measurement 693 recognized, 677 unchanged, all 16 reviewed addition span hashes preserved, two equations restored, one intentionally withheld incomplete differential fragment, zero changed. Renderer/playback/independent semantic accuracy unqualified. |
| S.2I.4B.2 | Development delta-review pass | Transcriber #84 CI #677 passed; Heavy #95 local core pass. Measurement 692: 16 integral additions retained; 5 new logarithmic annotations (4 upgrades, 1 new), 2 justified incomplete-fragment removals, no unintended losses identified in reviewed deltas. Compound function scope remains incomplete. |
| S.2I.4B.3 | Development delta-review pass | Transcriber #85 CI #683 and Heavy #96 CI #212 passed. Measurement 695: three faithful differential additions, all 21 earlier additions retained with identical spans/rules/LaTeX, no new removals or modifications. Local CI confirmation and independent qualification separate. |
| S.2I.4B.4 | Development delta-review pass | Transcriber #86 CI #687 and Heavy #97 CI #214 passed. Measurement 699: all six compound-function targets recovered, two justified replacements, 23 earlier additions unchanged, no unresolved regressions identified in reviewed deltas. |
| S.2I.5 | Development delta-review pass | Transcriber #87 CI #693, Heavy #98 CI #216 and #100 merged. Measurement 703 recognized; four new logarithm spans reviewed, previous 29 addition span hashes preserved, eight prior removals unchanged. Policy v16/v12/v18. No speculative homophones or independent semantic/playback claim. |
| S.2I.6 | Evaluation deferred until after consolidation; infrastructure merged | Heavy #99 CI #218 passed. Blind full-window sampling and exact span/LaTeX scoring available. Select unseen STEM and non-STEM books, freeze complete independent labels, report measured precision/recall and false positives. Renderer/cache and ordinary CI qualification separate. |
| S.2I.6A | Development audit pass | Exact retained Measurement transcript (7,000 cues, 112 windows, SHA-256 `80e0f655ea578d2c274da0d5d2ac30e92e90e7fd0dab78506373cd7c6c18bdeb`): production 678, current 703, unconditional fraction gate experiment 723; 20 additions, zero removals relative to current. Context review: 19 useful numerical fraction targets, one counting/decomposition false positive. Not independent accuracy evidence. |
| S.2I.6B.1 | Development corpus regression pass | PR #111, Trainer #200. Exact retained Measurement source: 720 recognized, all 703 v18 annotations unchanged, 17 useful fraction additions, zero removals. Two valid numerical fractions still withheld; decomposition correctly withheld. Existing staged artifact not replaced. |
| S.2I.6B.2 | Development marker audit complete | 12 overlapping construct categories; 525 uncovered arithmetic markers, 293 trigonometry, 284 equality, 226 powers, 165 calculus. Markers are not missed-formula counts. Prioritize complete explicit equations and inspect source context before extending scope. |
| S.2I.6B.3a | Development corpus comparison pass | PR #112, Trainer #201. Exact v19 vs v20: 720 unchanged, five additions, zero removals, 725 total. All four targeted fraction checks passed; two additional ordinal fractions require contextual review. |
| S.2I.6B.3b | Implementation pending qualification | Bounded trigonometric quotients and nested radical arguments (v18/v12/v21). No inference of missing symbols, ambiguous scope, general calculus repair or unqualified artifact publication. |
| S.2I.6B.3c | Development comparison, correction required | PR #114. Exact v20/v21/v22: 725/727/727. v21 adds two nested expressions, one incomplete chain-rule equality; v22 replaces two isolated radicals with complete differential equations. Combined 723 unchanged, four additions, two justified fragment replacements. Both incidental ordinal fractions reviewed valid. Trig quotient and standalone compact product unresolved. |
| S.2I.6B.3d | Development corpus correction pass | PR #115; exact v22/v23 comparison on the verified 112-window, 7,000-cue Measurement transcript: 727 to 726 annotations, 725 unchanged, two removed and one complete replacement. The incomplete equality and separately displayed differential factor are replaced by the complete source-grounded chain-rule equation. Both earlier radical quotient upgrades preserved. No independent accuracy or deployment claim. |
| S.2I.6B.3e | Development diagnostics complete | Trig quotient pair parser succeeds, but full source continues into a nested quotient and a fourth cue; current three-cue admission and spoken denominator scope prevent complete recognition. Standalone fractional compact product is followed by an integral; no isolated-fragment workaround. General relation-chain and integral composition, and coordinated cue-span contract extension remain unresolved. Freeze v20/v12/v23 for independent evaluation rather than tune more rules on the same book. |
| S.2I.6C | Independent pilot pending | Freeze exact engine revision `d3dfa4eb7a1de659c8dc22167c2508add5ef7628`, at least one genuinely unseen STEM and one unseen non-STEM title, sample seed 42 and six interior windows per title before labeling. Use retained sources and blind labels; proposed targets precision >=98%, recall >=90%, zero observed invented notation and zero unjustified development regressions. Thresholds are not attained or representative population claims. If evaluation drives tuning, reserve new unseen titles for independent confirmation. |
| S.2I.6D | Publication pending | Review measured results and remaining limitations before regenerating or replacing the staged artifact. Preserve existing candidate and exact transcript, verify renderer and payload integrity, matching Trainer policy admission, then physical playback. |

The approved consolidation sequence defers independent measurement until after consolidation; no independent accuracy claim. Freeze the reviewed 703-expression reference and preserve the evaluator. Defer open-ended grammar ambitions to after consolidation. A missed formula is preferable to an incorrect one. New recognition policies preserve historical staged compatibility and distinguish local cache/relevance evidence. CI alone does not prove playback.

## Consolidation milestone (C)

Phase IDs C.0–C.4 are the active migration sequence. The previous optional distributed-worker milestone C.5 is removed from the plan; historical references in qualification records describe the earlier plan only. C.0 and C.1 are complete: see [consolidation inventory](architecture/CONSOLIDATION-C0.md) and [sealed qualification evidence](architecture/CONSOLIDATION-C1.md). S.2I.6 independent accuracy evaluation remains a separate initiative. Reuse prior qualification evidence; test changed behavior and new boundaries, not unchanged historical facts.

| Phase | Objective and exit gate |
| --- | --- |
| C.0 | Preparatory evidence collected: source inventory, AGPLv3 alignment, metadata baselines, exact history rehearsal, data restore and heuristic historical scan. Residual rights, runtime and rollback checks remain explicit gates. |
| C.1 | Complete: C1_CONSOLIDATION_PASS (#106). History, canonical packages, unified CI, physical compatibility and recovery evidence sealed. Legacy compatibility remains for migration and rollback. |
| C.2A | Secure integrated Workbench: opt-in server-hosted library and companion UI, separate operator and source authorization, bounded browser sessions and explicit trusted transport. Keep native Workbench available. |
| C.2B | Hosted CPU background controls and backend-independent retained EPUB preparation via the existing scheduler, static profiles, checkpoints and bounded enrichment. Native CUDA/SSH and local STEM remain supported; browser-triggered heavy parsing and publication require C.3 admission. |
| C.2C | Operator accepted the isolated hosted CPU/browser qualification, retained EPUB and native Workbench checks; prior unchanged CUDA qualification reused. Detailed new physical reports not independently captured. |
| C.3 | Reuse the existing scheduler and static model profiles; optional authenticated direct native publication, guarded retries and checkpoint progress. Preserve SSH operator workflow, exact source/profile and candidate validation. Browser-triggered heavy parsing and CPU visual delivery remain open integration items; do not expose them without resource admission and source/profile-safe retrieval. Decide their release scope explicitly before C.4. |
| C.4 | Qualify existing data/checkpoint migration, upgrade and rollback, API/Trainer compatibility, Workbench parity and Linux/Windows workflows as applicable. Archive Heavy only after a supported migration path exists; preserve Git history, licenses and links. |

## Operational decisions retained

- Compatible prepared Large-v3, Small, Base and Tiny are ranked in that order for exact source/item/revision/configured profile and window bounds. Missing coverage retains fallback. Stale job IDs return conflict, never replacement bytes under old identity.
- Deployed inventory found 61,587 redundant logical bytes in nine ready Tiny jobs for one book. That does not justify destructive retirement complexity. Do not delete inferior transcripts automatically; ordinary bounded eviction remains. Preserve independently derived artifacts.
- Maintain strict timing validation against actual decoded audio. Reject malformed segments rather than widening tolerance globally. Structural coverage does not prove speech completeness or accuracy.
- Preserve authorization at cached-delivery boundaries, exact content/context digests, conservative relevance and ambiguity abstention. No whole-library automatic scans or new durable credentials merely to improve enrichment.
- Other qualification boundaries: physical NAS/public release, ARM64, Vega renderer resource/preemption and remaining device playback checks. Prioritize when a release or migration requires them.

## Roadmap maintenance

Update this document when a phase is merged, qualified, deferred or replaced. Record evidence in architecture/operations documentation. Git history retains superseded wording; do not maintain competing roadmaps.
