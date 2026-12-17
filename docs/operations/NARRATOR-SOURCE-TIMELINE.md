# Narrator-derived source timeline (E.C.1)

Newly mastered Narrator books retain a private `source-timeline.json` beside the sealed book record and M4B. The normal assembly pass captures the exact 24 kHz PCM sample ranges of each segment, including the existing chapter pauses. The record binds the reviewed plan, original source digest, source text and offsets, checkpoint WAV digests, mastered book ID and M4B digest and byte count. It is sealed and size-bounded. Mastering validates segment order, complete coverage and agreement with the program duration and chapter boundaries before installing the output.

This is intended source text, not an observed speech transcript. Even an accepted checkpoint can contain mispronounced or omitted words. The ranges describe pre-encode PCM, not independently measured AAC playback positions. The artifact explicitly remains playback-unqualified. E.C.2 must qualify encoded playback timing, handle encoder delay and rounding, and convert to bounded transcript windows with explicit provenance. E.C.3 must validate remote audiobook identity and authorized publication before exposing the result to Read Along. Existing ASR model selection and precedence remain unchanged.

No additional synthesis, ASR, model loading, network delivery or audio format change occurs in E.C.1. The existing experimental preview route does not create a source timeline. Existing mastered books are not retroactively marked qualified and are not remastered automatically. A later reader must verify the timeline seal, exact plan and book identity, and actual M4B hash before use; mismatched or missing artifacts must not be used. Separate files are atomically written, not a multi-file transaction: an interrupted finalization can leave a partial output, so the book record and identity checks are still required.

Keep BOBBY's current narration workspace and running checkout unchanged. Physical playback qualification remains outstanding.

## E.C.2A: encoded timing and window candidates

On an idle Narrator host with the original configuration, FFmpeg/FFprobe on PATH and local mastered M4B, retained source/review/plan and timeline available:

```powershell
python -m transcriber.workbench.narrator_timing --job-id JOB_SHA256 > source-window-candidate.json
```

Run in a private directory and choose a new output filename (shell redirection replaces an existing file). The candidate contains private source text. The command reads the full M4B twice for integrity, rebuilds the reviewed plan and timeline, probes the single AAC-LC mono 24 kHz stream and first packet, requires a zero playback origin, 1024 priming samples marked to skip, and encoded duration within 24 frames (1 ms) of the PCM program. Unrecognized encoding or metadata is refused, not corrected by guessing. This checks container metadata and initial priming, not every packet, decoded alignment or device seek behavior. It uses integer half-up millisecond rounding and clips only the final rounding discrepancy; it never stretches the timeline. Five-minute candidate windows preserve chapter gaps and repeat the original segment text/identity across a window boundary rather than inventing word timing. Cues are not independently observed speech. Candidate schema is distinct from the ready ASR transcript; no ABS item/revision identity, publication authorization or playback qualification is claimed. No inference or network request occurs. Legacy mastered books without a retained source timeline are refused; do not remaster automatically.

E.C.2B remains physical qualification of encoded playback and seek alignment, including chapter transitions, first/last segment and window boundaries. E.C.3 must bind authenticated source/item/audio revision and content before converting any candidate into a served transcript. Keep the active BOBBY checkout unchanged.
