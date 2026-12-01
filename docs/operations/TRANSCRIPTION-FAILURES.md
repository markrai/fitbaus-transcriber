# Transcription failure diagnosis and retry

Live and background inference retain allowlisted engine failure codes across the worker boundary. Existing generic failures remain readable. Logs include the mode, model, audiobook-relative window, processing stage, safe exception classification, exit status when available, and elapsed time. They omit raw exception messages, subprocess stderr, tokens, audio, transcript text, source URLs and file paths.

`docker compose logs --tail=100 transcriber` displays terminal failures. The persisted job error distinguishes decode errors, incomplete PCM, model loading, invalid timestamps/text, inference exceptions, timeouts and process crashes. Diagnostics are not a claim that the underlying audio or model problem has been repaired.

The existing authenticated `POST /v1/jobs` retry flag now requeues failed live jobs before returning the accepted response. Below the three-attempt budget, attempts are retained; at exhaustion a new explicitly requested retry starts a fresh budget. Requests without retry do not reopen failed jobs. Duplicate requests while queued or running do not reset attempts. Source authorization, queue capacity, identity checks and ready results are preserved. The summary and recent recap endpoints use the same retry semantics. A background book resume still continues from its last committed window.

Older Trainer versions use the same retry flag for a bounded prefetch recovery as well as manual Retry narration, so the server cannot distinguish these origins. No automatic repeating retry loop is introduced by this change.

## Timestamp normalization and recovered windows

The engine accepts finite timestamps within one second of actual decoded audio duration, clamps permitted boundary excursions, preserves ordered valid cues and drops malformed segments. An all-invalid nonempty result fails; empty speech remains valid. Redacted normalization logs include decoded duration, accepted/discarded/invalid/clamped counts and first invalid segment timing, not narration.

On deployed Vega, previously failed Tiny windows (25–30 and 30–35 minutes) were retried successfully. The first retained 58 cues and discarded one final cue with end 301.210 s against 299.985 s of decoded audio: 1.225 s beyond actual audio and 0.225 s beyond tolerance. Up to 1.775 s of tail speech may have been omitted; actual speech was not checked. The second succeeded without a warning; original causation remains unproven. Do not widen global timestamp tolerance or invent timing without audio evidence.

Inspect logs before redeployment; container recreation may discard historical logs. Retry an exact failed job with `python -m transcriber run-job --job-id JOB_ID` using current source authorization, sequentially while idle. This can execute inference and update the retained job; it is not a read-only diagnostic.
