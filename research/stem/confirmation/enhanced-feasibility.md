# Enhanced mathematical recognition: E.1 feasibility

The maintainer selected Enhanced as the sole intended user-facing recognition mode. The existing deterministic recognizer remains a comparison baseline and potential verification component, not a separate product mode. No production code or delivery policy changes in this experiment.

## Start with local inventory

On TITAN, with an already running local Ollama server:

```powershell
cd C:\dev\project\fitbaus-transcriber
git pull --ff-only
$Python = 'C:\dev\project\fitbaus-heavy-transcriber\.venv\Scripts\python.exe'
$Work = 'C:\dev\project\fitbaus-heavy-transcriber\work'
& $Python -B -m research.stem.enhanced_benchmark --inventory
```

This sends no narration or generation requests. Select at most two installed, locally stored GGUF instruction-following models by their exact listed names. Prefer the strongest practical candidate on TITAN and one useful comparator; no automatic downloads. Before sending private text, disable Ollama cloud functionality and confirm the server is local and not forwarding requests. See https://docs.ollama.com/faq. The runner disables client proxies and redirects and rejects remote-backed model metadata, but cannot independently attest server-side network isolation. The `--local-only` flag records the operator's attestation, not a server-side enforcement mechanism.

```powershell
& $Python -B -m research.stem.enhanced_benchmark --work-dir $Work --local-only --model 'EXACT_INSTALLED_MODEL'
```

Append a second `--model` argument only if a useful second model is already available. The runner uses the retained v28 report in the existing v27-v28 run directory and verifies all four frozen label/sample bindings before inference. The model sees the entire numbered window and adjacent read-only cue context, never reference labels or baseline predictions. There are 24 windows plus at most four repeat requests per model. Fixed temperature, seed, context/output budgets and prompt. No model-specific prompt tuning, public benchmark ingestion, new transcription, or renderer work.

Model proposals are LaTeX plus exact quotes. The runner maps unique quotes to offsets, validates cue order, nonoverlap and allowed LaTeX syntax, and rejects invalid proposals. This is only structural validation, not proof that mathematics is semantically justified; a quote can be correct while the proposed mathematics is wrong. Exact-match scores are comparable with the frozen v28 baseline. Invalid responses count as failed windows with no accepted predictions; rejected proposals and all differences are retained privately. Repeat stability and observed Ollama model residency are measured, not peak system RAM or GPU memory. Wall time in the summary is summed successful primary generation latency, not total elapsed run time. No rendering or publishing occurs.

## Stop rule

One benchmark round, then review the actual errors before selecting an implementation. Baseline: 33 TP, 4 FP, 27 FN across 60 expected annotations; 89.19% precision and 55% recall. Select the most promising candidate only if it materially improves recall with credible semantic precision and no invented expressions after review. A benchmark result is not independent accuracy qualification. Do not expand deterministic grammar or pursue a new dataset pipeline as part of E.1. If neither model shows promise, reassess the model/runtime choice once before investing in integration. E.2 is a single Enhanced extraction/verification implementation; E.3 requires new unseen confirmation against the original gates. The original v27 failure and publication block remain in force.

Private model responses, excerpts and discrepancy reports must stay in the ignored local work directory. The initial runner is Ollama-specific; other local runtimes are deferred unless inventory shows that this choice is unsuitable.
