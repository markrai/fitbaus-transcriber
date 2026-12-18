# LR.2: upstream linguistic regression and coverage

Offline diagnostic comparison of spoken-equivalence-v2/v3 and spoken-v4. No NeMo execution, audio inference, production verdicts or policy changes.

## Corpus

- 509 source rows in 20 original NeMo English TN fixture files at `f884147ccf39f2ccac3485288ce1246f15c5bf98`, byte-identical to pinned Git blobs. License: `transcriber/narrator_resources/nemo/LICENSE` (Apache-2.0). The audio-specific fixture format is excluded.
- 1,739 Whisper dictionary candidate pairs from the verified LR.1 catalog. These are not a fidelity whitelist.
- 116 local contrastive controls (16 curated, 100 wrong integers); development cases, not human-labeled audio.
- 2,364 total source cases. Preserve all upstream alternatives, including empty references, and stable source-line IDs.

## Run from a repository checkout

```sh
python -m unittest tests.test_narrator_linguistic_qualification -v
python -m transcriber.narrator_linguistic_qualification --out linguistic-qualification.json
```

JSON reports each source, alternatives, per-verifier edits and summary counts by suite/category. NeMo cases also report spoken-v4 output and whether it matches a reference after whitespace normalization. Spoken-v4 intentionally delegates some verbalization to Breeze; a text mismatch is not proof of incorrect audio.

| Status | Positive reference | Negative control |
| --- | --- | --- |
| no-edits | No difference reported | Potential unsafe acceptance |
| variant-only | Variant edits only | Potential unsafe set-aside |
| differences | Disagreement | Difference detected |
| unscorable | No valid comparison | Unresolved, not a pass |

For multiple reference alternatives the aggregate selects the strongest observed match while retaining all individual findings. This is not the risk-v3 verdict loop or evidence of acoustic fidelity. The CLI is diagnostic; CI tests the harness, not whether the existing verifier meets every upstream expectation.

Full execution and review, UK pronunciation coverage, an unseen literary corpus and the post-#242 Frankenstein replay remain outstanding. No policy promotion follows from this corpus alone.

## Combined offline follow-up: FR.3B and FR.3C/D routing

CI now runs the complete text diagnostic and uploads its JSON for seven days. The report includes a separate unregistered `spoken-v5-candidate-v1` comparison. The candidate reuses pinned NeMo month and title tables with narrow date/name context, preserves v4 edits and exact source offsets, and protects transformed spans. It converts conservative literary square-bracket asides without deleting their words; ambiguous brackets, historical currency, incomplete years, M. honorifics and publisher boilerplate are reported rather than silently edited. It does not replace NeMo's full context-sensitive grammar or establish pronunciation correctness. The candidate never reaches a production job.

`repair-routing-v1` makes bounded recommendations only. Preserve accepted audio; adjudicate retained attempts first; resolve presentation risks; resegment physical cap failures; request independent acoustic evidence for uncertain content; regenerate candidates only within a budget. No acceptance or synthesis is authorized by this module. Independent acoustic verification, real retry orchestration and derived recovery still require qualification and contract design. Do not modify existing job identities.
