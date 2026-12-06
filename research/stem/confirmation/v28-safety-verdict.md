# v28 safety qualification and local-model feasibility contract

## 8A retained verdict

The operator ran the exact v27/v28 differential after PR #127 (both CI workflows passed). The retained report uses baseline `ba0ce5010948aea5147f7ecac2b871467b7dfb9a` and candidate `e1278e921c0e61961ed81b298cfc237232b02709`. All source and label checks and baseline reproduction completed. The original report recorded `targeted_delta_met: false` because eleven additional Measurement annotations were removed. Preserve that report unchanged. The operator subsequently supplied surrounding cue context for each removal.

| Corpus | Before | After | Unchanged | Removed | Added |
| --- | ---: | ---: | ---: | ---: | ---: |
| Measurement | 726 | 715 | 715 | 11 | 0 |
| Pilot STEM | 29 | 29 | 29 | 0 | 0 |
| Pilot prose | 0 | 0 | 0 | 0 | 0 |
| Exposed confirmation STEM | 12 | 8 | 8 | 4 | 0 |
| Exposed confirmation prose | 2 | 0 | 0 | 2 | 0 |
| Total | 769 | 752 | 752 | 17 | 0 |

All six predeclared unsafe interpretations disappeared. The eleven additional Measurement removals are accepted after reviewing the original narration context; they are false mathematical interpretations of hyphenated words, not lost valid expressions.

| Context class | Removed interpretation | Count |
| --- | --- | ---: |
| Nonzero adjective | Negative zero | 1 |
| Ratio descriptor | Negative one | 1 |
| Equation degree | Negative two | 4 |
| Logarithm base | Negative two | 1 |
| Shape descriptor | Negative eight | 2 |
| Inverse differentiation wording | Negative D | 1 |
| Inverse logarithm wording | Negated logarithm | 1 |

The reviewed safety differential passes with 17 justified removals, zero added expressions and zero observed unintended removals. This decision is a reviewed exception to the original narrower mechanical gate, not a modification of that gate or its original result. It does not establish correctness of all 752 preserved annotations.

On the exposed confirmation corpus, exact-match scores improve from 4 TP / 10 FP / 20 FN to 4 TP / 4 FP / 20 FN (50% precision, 16.67% recall). Both exposed prose sets now have zero predictions. The original independent failure remains unchanged; the two labeled pilots and confirmation sets are development data. The existing production candidate is not replaced.

## 8B proposed feasibility contract

The goal is to determine whether local contextual extraction improves recognition enough to justify the complexity, without changing the existing production recognizer or admission policy.

- Freeze v28 as the deterministic comparison baseline. Use already exposed labeled windows from both previous evaluations and synthetic ambiguity controls. Keep the full Measurement differential separate because it is not an exhaustively labeled semantic corpus.
- First inventory installed local models and runtime capabilities. Select a small and a stronger instruction-following candidate from available models based on measured performance; record exact model identity/digest, quantization, backend, prompt version, generation settings and hardware. Do not silently download or change a model. A local-only endpoint is required for private narration.
- Require structured source-grounded proposals with cue indices, exact character offsets, proposed notation or bounded typed expression, and explicit abstention. Do not allow outside knowledge to supply missing operands. Treat transcript text as data, not instructions.
- Compare deterministic-only, model-only proposals and shadow hybrid results separately. Record exact LaTeX/span TP, FP, FN, negative-window FP, mismatch types and invalid/unsupported proposals. A model-only output is not an approved annotation.
- Test malformed output, invented operands, invalid offsets, ambiguous dates and titles, fractions, contextual equations, compound approximations and incomplete cue boundaries. Validate source offsets and expression structure deterministically; arithmetic validation is useful where applicable but cannot prove contextual meaning. No candidate is accepted solely because the model returned valid syntax.
- Measure cold and warm latency, throughput, peak memory and model footprint, repeated-run output stability, timeouts and cancellation. Keep proposals and logs local; impose bounded input/output and runtime limits. No runtime network dependency, production fallback, or deployment change in the feasibility stage.

The outcome is a comparative experiment, not approval to integrate. The next implementation gate requires an explicit evidence-based architecture choice. Any eventual confirmation must use a new, predeclared unseen corpus and the unchanged 98% precision/90% recall and safety targets. Publication remains blocked.

No raw audiobook narration or private report files are included in this record.
