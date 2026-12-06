# v27 confirmation label review

The recognition revision is frozen at `ba0ce5010948aea5147f7ecac2b871467b7dfb9a`. This change does not modify that engine. The compact plan contains mathematical notation, offsets and opaque hashes, not audiobook narration, credentials or full label packs. Keep the original manifest, samples, checkpoints and reconstructed label packs under the ignored local work directory. Do not commit those files.

The operator selected fresh material and retained 8 windows per title. All 6 interior windows per title are scored. The submitted draft has 24 STEM expectations and no non-STEM expectations. Review the plan before generating predictions. The following decisions are subject to maintainer approval:

- Explicit mathematical fractions and complete contextual arithmetic recitations are included; ordinary prose quantities, dates, percentages, bare lists and dimensional descriptions are excluded.
- Reciprocal and fraction restatements are treated as a single expression where appropriate.
- Complete arithmetic relations can span explanatory language and consecutive cues. Explicit sexagesimal context determines grouping in the square-root approximation.
- Do not silently repair ambiguous digit strings, invent variables for prose-only geometry, or interpret positional digit descriptions as subtraction.
- The original normalization log reports one discarded invalid timestamp segment in the non-STEM sample. The evaluation covers retained text, not audio transcription accuracy.

## Review and approve locally

From the updated canonical checkout, with the existing heavy Python environment, run:

```powershell
$Python = 'C:\dev\project\fitbaus-heavy-transcriber\.venv\Scripts\python.exe'
$Work = 'C:\dev\project\fitbaus-heavy-transcriber\work'
& $Python -B -m research.stem.confirmation_labels --work-dir $Work
```

This reconstructs the proposed labels in memory, checks the exact sample and draft hashes, validates local source identity, selection, offsets and nonoverlap, and prints the source spans for review. It writes nothing and generates no recognition predictions.

Only after reviewing and approving the entire proposed label set, run:

```powershell
& $Python -B -m research.stem.confirmation_labels --work-dir $Work --approve
```

This explicitly attests complete blind labels and writes two new local labeled packs through the existing exclusive-write review API. It does not run recognition. If approval is interrupted between writes, retain the successful file and inspect the local state before retrying; the tool will not overwrite an existing pack. The review plan is model-assisted; human semantic accuracy and independent label provenance are not established by hash or span validation.

Scoring is a separate step on the exact frozen engine revision. Do not score before approval or change the labels after inspecting predictions. Report all mismatches, retain the original acceptance thresholds, and do not use this now-exposed label plan as a new unseen corpus for future revisions. Rendering, deployment and physical playback are separate gates.
