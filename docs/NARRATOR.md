# Narrator: private B1 reference foundation

The proposed local GPU Narrator is a separate ebook-to-audiobook workflow, not a change to Whisper transcription. The sole narrator identity is B1, a synthetic mature British male voice designed with Breeze TTS 2 during the Titan N.0A audition. The selected WAV is not a stock voice. A voice-design prompt and seed are not an identity guarantee across changing text.

## Private operator binding

Use the selected audition WAV and a UTF-8 text file containing exactly what the WAV actually says (including repetitions or corrections, if any). Verify that correspondence by listening before binding. The original audition text is not necessarily the spoken transcript. Keep both assets and the generated JSON outside the checkout. No weights, reference audio, or transcript are distributed with FitBaus.

From the repository root, using Python 3.12:

```powershell
python -m transcriber.narrator_reference bind-reference --audio "$env:USERPROFILE\Music\BreezeAudition\B1_mature_british_male.wav" --text "$env:USERPROFILE\Music\BreezeAudition\B1-reference.txt" | Set-Content -Encoding utf8 "$env:USERPROFILE\Music\BreezeAudition\B1-profile.json"
python -m transcriber.narrator_reference verify-reference --audio "$env:USERPROFILE\Music\BreezeAudition\B1_mature_british_male.wav" --text "$env:USERPROFILE\Music\BreezeAudition\B1-reference.txt" --profile "$env:USERPROFILE\Music\BreezeAudition\B1-profile.json"
```

This is an explicit local trust-on-first-use binding. The operator must select the accepted B1 reference; the software does not recognize a speaker from audio. The profile hashes exact audio and transcript bytes, pins the audition model and inference revisions, validates bounded PCM16 WAV and UTF-8 assets, and contains no local paths or text. Verification detects subsequent asset substitution against the trusted profile; it is not a signature or a proof of speaker identity. Protect the private profile and assets together. Neither command modifies its inputs or runs inference.

## Qualification and release boundary

- Original B1 audition: voice design, seed 7, CFG 4, native precision, standard eager inference. These are audition settings, not automatically the correct reference-conditioned settings.
- Next: use the isolated WSL2 Breeze installation and official reference-conditioned inference; establish a suitable reference length, exact spoken transcript, conditioning settings, continuity across passages, and sustained quality. Any derived reference clip must be reviewed and bound separately before use.
- Production synthesis is not enabled by this PR. The profile deliberately remains continuity-unqualified; no API or UI accepts synthesis jobs yet.
- Subsequent phases: shared bounded EPUB/PDF source preparation, durable synthesis checkpoints, verified text/audio alignment, chaptered M4B mastering and explicit Audiobookshelf import. No automatic re-transcription or replacement of existing books.
- Model licensing is research/non-commercial; review the official terms for weights and outputs before use. Do not bundle restricted weights or outputs. TTS dependencies remain separate from the existing GPU Whisper environment.

Official implementation: https://github.com/breezeblue-ai/breeze-tts
Model: https://huggingface.co/BreezeBlue/Breeze-TTS-2

## N.1 source preparation

From the repository root (Python 3.12), prepare a private reading-order manifest:

```powershell
python -m transcriber.narrator_source "D:\Private books\Book.epub" | Set-Content -Encoding utf8 "D:\Private books\Book.source.json"
python -m transcriber.narrator_source "D:\Private books\Book.pdf" | Set-Content -Encoding utf8 "D:\Private books\Book.source.json"
```

Choose separate new destination files; PowerShell redirection can replace an existing file. The command reads the ebook without changing it, writes the manifest to stdout only and runs no inference. Keep manifests private because they contain extracted book text. On PDF use locally installed, maintained Poppler `pdfinfo` and `pdftotext` on PATH (e.g. `sudo apt-get install poppler-utils` in the isolated Ubuntu environment). No dependency is downloaded or installed by FitBaus. PDF extraction uses a private temporary copy, bounded tool output and per-command deadline; it is not a PDF security sandbox, so only prepare trusted local documents.

EPUB reuses the existing archive admission, metadata, spine order and hardened XHTML parser. It retains punctuation, case, inline text, paragraph boundaries, headings, asides and captions; whitespace is normalized. Nonlinear entries, visual/foreign elements, hidden content, executable/non-narrative elements and complex layout are explicitly recorded for review. CSS is not interpreted. PDF accepts unencrypted selectable-text documents, preserves the extractor's page order and line breaks, and records blank pages instead of silently dropping them. Scanned-only documents, malformed extraction and mismatched page counts fail closed. No OCR or semantic chapter inference is attempted.

The versioned manifest records the source byte hash, section locators, text hashes, word counts, review findings, extractor identity and deterministic manifest hash. Spine entries and PDF pages are source sections, not guaranteed chapter boundaries. Metadata for PDFs remains unset pending a reviewed metadata workflow. The entire artifact requires review and is not qualified for synthesis. No browser upload route, GPU invocation, publication, original ebook modification or Whisper dependency change is introduced. Later phases must explicitly resolve omitted content and approve the narration plan before rendering.

## N.1B optional OCR preprocessing

For trusted local scanned or mixed PDFs, use the opt-in OCR path from Linux or WSL2. Install maintained OCRmyPDF 17.x, Tesseract with the desired language packs, and Poppler in an isolated environment. See [OCRmyPDF installation](https://ocrmypdf.readthedocs.io/en/stable/installation.html) and [cookbook](https://ocrmypdf.readthedocs.io/en/stable/cookbook.html). The ordinary native extraction path remains unchanged; OCR is never triggered automatically.

```sh
python -m transcriber.narrator_source --ocr --ocr-language eng "/path/to/book.pdf" > "/private/new-book.source.json"
```

Use a new output filename. OCRmyPDF is invoked in skip mode with the Tesseract engine, rotation and deskew, ordinary PDF output, no optimization, two workers and a one-hour overall OCR deadline. The source PDF is copied to a private temporary directory and never modified. The searchable derivative is temporary, with a 256 MiB admission cap and bounded diagnostic capture. The process group is terminated on timeout, failure or interruption. This is not a security sandbox or a total disk/memory quota; OCR tools can use additional temporary resources. Only process trusted PDFs. No native Windows OCR invocation is admitted in this phase.

Extract the original and derivative independently with Poppler. Page count and extractor version must match; all existing nonempty page text must match exactly or the operation fails. Newly recognized text and still-empty pages are explicitly flagged. A scanned-only PDF must yield some text. The manifest retains the original source hash and records the derivative hash, size, OCRmyPDF/Tesseract versions, language and settings. The derivative is discarded on completion; its hash identifies that particular run, not a promise of byte-identical OCR reruns. Every result requires human review. Mixed text/image content on a single page, language pack revisions, OCR accuracy and complex reading order need separate qualification. No OCR accuracy claims, GPU speech generation or deployment are made.

OCRmyPDF is an optional externally installed MPL-2.0 tool; no source or binaries are vendored. RapidOCR and other engines remain research candidates for N.1C.
