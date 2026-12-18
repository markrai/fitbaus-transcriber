# Narrator linguistic resources (LR.1, offline only)

Identity: `linguistic-resources-v1`. This is a data and integrity layer, not a new speech policy. No narrator module, planner, verifier, registered policy, contract or runtime dependency is changed. Do not use a mapping hit as authority to accept audio.

## Pinned inputs

| Source | Revision | License | Scope |
| --- | --- | --- | --- |
| [OpenAI Whisper](https://github.com/openai/whisper/tree/86098128c0b4f24f0e2aa2994de830614b474227/whisper/normalizers) | `86098128c0b4f24f0e2aa2994de830614b474227` | MIT | Original 1,739-entry English normalizer dictionary |
| [NVIDIA NeMo Text Processing](https://github.com/NVIDIA/NeMo-text-processing/tree/f884147ccf39f2ccac3485288ce1246f15c5bf98/nemo_text_processing/text_normalization/en/data) | `f884147ccf39f2ccac3485288ce1246f15c5bf98` | Apache-2.0 | 22 English data tables for dates, numbers, ordinals, units, money and TTS whitelist |
| [English (UK) MFA dictionary v3.1.0](https://mfa-models.readthedocs.io/en/latest/dictionary/English/English%20%28UK%29%20MFA%20dictionary%20v3_1_0.html) | `153c48994616c26baf491817f117f11f380e0c9d` (release tag `dictionary-english_uk_mfa-v3.1.0`) | CC BY 4.0 | Optional plain pronunciation dictionary; not bundled |

The 25 vendored files (including both original upstream license texts) occupy 110,471 bytes. Each is stored byte-for-byte from upstream, under `transcriber/narrator_resources/`, with source path, commit, license, byte count and upstream Git blob SHA-1 in `manifest.json`. These are Git object checksums (header plus bytes), not plain-file SHA-1 values. They detect accidental mutation and allow exact comparison against pinned upstream Git objects; they are not a signature or a substitute for source trust. The resource directory is marked non-text for Git checkout so line endings stay byte-identical on Windows and Unix.

For an explicit resource upgrade, review the upstream changes and license, fetch each declared source path at its exact new revision, retain license/notice files, update the manifest and bump the resource identity. Revalidate the resource corpus and separately qualify any new production policy. No network access or automatic resource updates occur at runtime.

## Inspect locally

```sh
python -m transcriber.narrator_linguistic_resources
python -m unittest tests.test_narrator_linguistic_resources -v
```

The optional British dictionary is the plain two-column file, not the probabilistic release asset. Obtain the exact pinned file if needed:

```text
https://raw.githubusercontent.com/MontrealCorpusTools/mfa-models/153c48994616c26baf491817f117f11f380e0c9d/dictionary/english/uk_mfa/english_uk_mfa.dict
```

Then pass the local path:

```sh
python -m transcriber.narrator_linguistic_resources --mfa-dictionary /path/to/english_uk_mfa.dict
```

The catalog verifies the 1,345,300-byte file against its pinned Git blob before parsing. No MFA package, acoustic model, GPU or network access is required. This PR does not redistribute the dictionary itself. Attribution: Michael McAuliffe and Morgan Sonderegger, *English (UK) MFA dictionary v3.1.0*, June 2024, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Upstream documents 46,163 words; local coverage has not been measured.

## Separation of concerns

- Whisper's mapping is a candidate source, not a whitelist of safe substitutions. It contains spelling variants such as tranquillity/tranquility and fulfil/fulfill, but also interjection mappings such as mhm/hmm. It does not cover every Frankenstein failure. Do not apply the complete ASR normalizer to fidelity verification.
- NeMo TSV rows are returned in their original order, without dropping alternatives, duplicates or empty columns. Tables alone do not implement NeMo's context-sensitive grammars; they must not be used as blind substitutions. US-centric defaults and historical currency, names and ambiguous dates require qualification.
- MFA readings are lexical evidence, not evidence of what a generated clip actually says. Multiple pronunciations remain distinct; a shared phone sequence is not a blanket authorization to excuse word substitutions. The British dictionary needs coverage and contrastive testing against the chosen B1 voice.
- CMUdict and complete NeMo grammar execution are deferred. No new framework or third-party Python dependency is required by LR.1.

## Next phase (LR.2)

Import a licensed, pinned selection of upstream regression fixtures (positive and negative controls), then evaluate candidate normalization and pronunciation coverage against retained Frankenstein evidence and a separate unseen literary corpus. Measure false acceptance as well as false rejection. The post-#242 full replay and acoustic adjudication remain outstanding; this resource snapshot does not recover or accept any passage. Only after qualification should a new contract-bound spoken presentation or verification policy consume the data.
