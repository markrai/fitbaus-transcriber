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
