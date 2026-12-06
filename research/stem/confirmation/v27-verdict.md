# v27 independent confirmation verdict

## Evidence and scope

The frozen engine revision is `ba0ce5010948aea5147f7ecac2b871467b7dfb9a` (v24/v13/v27). The operator reported successful local execution of the isolated scoring runner from PR #124 after explicit label approval. Both per-genre sample and label hashes matched. The sample covers twelve five-minute windows, 744 retained cues, and 60 minutes of narration, with 24 STEM expected annotations and zero non-STEM expectations. One invalid timestamp segment was discarded during prose transcription normalization. The evaluation addresses retained text, not audio transcription accuracy.

The labels were prepared with model assistance and approved by the maintainer before predictions. Independent human label provenance and label completeness are not established. No renderer, playback, or publication qualification follows from this run.

| Corpus | TP | FP | FN | Precision | Recall | FP/hour |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| STEM | 4 | 8 | 20 | 33.33% | 16.67% | 16 |
| Non-STEM | 0 | 2 | 0 | 0% | Undefined | 4 |
| Combined | 4 | 10 | 20 | 28.57% | 16.67% | 10 |

Numeric targets were not met. The prior development result of 100% precision and 80.56% recall does not generalize to this confirmation. Preserve original scores, sample and label hashes, implementation binding, and private discrepancy reports. Do not adjust frozen labels retrospectively.

## Discrepancy review

The operator supplied all reported discrepancies for review. No audiobook text, complete reports, or private label packs are reproduced here.

| Category | FP | Corresponding FN | Interpretation |
| --- | ---: | ---: | --- |
| Hyphenated positional digits | 1 | 0 | Arithmetic interpretation inappropriate in context |
| Hyphenated base-60 counting | 3 | 0 | Counting/positional notation mistaken for subtraction |
| Hyphenated historical date | 1 | 0 | Date mistaken for arithmetic |
| Hyphenated title suffix | 1 | 0 | Title mistaken for a signed scalar |
| Grounded but incomplete powered expressions | 3 | 3 | Correct fragment of a longer intended expression |
| Equivalent fraction with narrower source span | 1 | 1 | Provenance mismatch, not a wrong mathematical value |
| Unpaired misses | 0 | 16 | See categories below |
| Total | 10 | 20 | Exact frozen scoring unchanged |

The sixteen unpaired misses comprise seven contextual simple fractions, two relative-error ratios, one mixed number, one fraction decomposition, two repeated-denominator fractions, one contextual subtraction, one radical split across cues, and one compound sexagesimal approximation. Some expected labels require interpretation of explanatory narration beyond literal operator parsing. These are model-assisted review categories, not proof that every expectation is the only acceptable annotation.

An illustrative span-only sensitivity calculation would count the one equivalent fraction as a match: 5 TP / 9 FP / 19 FN, 35.71% precision and 20.83% recall. This is not a revised qualification score. Even that adjustment does not approach the original targets.

Six outputs impose mathematical interpretations on non-expression context. Distinguish this safety failure from the narrower question of whether numeric operands were hallucinated. No claim of zero invented notation is warranted. The three grounded fragments may be useful in isolation but fail the complete-expression contract. The other misses include basic fraction recognition, not merely advanced grammar.

## Decision and proposed next gates

The independent qualification verdict is FAIL. Publication stays blocked; no existing staged candidate is to be replaced on the strength of this run. Retain all evidence locally. This confirmation set has been exposed and cannot serve as a new unseen holdout if used to guide future changes.

1. Qualify a narrow punctuation and operator admission safety correction first. Use synthetic examples to exercise date ranges, titles, digit sequences, count suffixes, explicit subtraction, negative scalars and real algebra. Avoid title-specific or book-specific exceptions. Verify exact retained differentials against Measurement and both earlier evaluation sets; review legitimate removals and any regressions.
2. Evaluate whether contextual deterministic parsing, a bounded local model-assisted proposal stage, or a hybrid gives the best precision/recall and resource tradeoff. Do not commit to an LLM architecture solely from this score. Any proposal stage must preserve source spans, support abstention, avoid inferred operands and pass deterministic validation. Do not let unverified proposals reach delivery. Benchmark local hardware and latency, reproducibility and failure behavior. Do not use the exposed confirmation set as independent evidence.
3. Freeze the evaluation rubric and engine again before collecting genuinely unseen material. Preserve exact-match scoring as the primary metric; any supplemental semantic/span analysis must be predeclared and separately reported. Maintain the original numeric targets and safety requirements. Renderer, Trainer admission, physical playback and publication remain later gates.

No recognition behavior or scoring implementation is changed by this record.
