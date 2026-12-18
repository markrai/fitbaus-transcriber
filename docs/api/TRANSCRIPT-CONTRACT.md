# Transcript contract v1

The transcriber and its consumers share the following data model. The service validates and serializes this model. Completed windows are available through the [job API](JOB-API.md).

## Audio identity

- `source_id`: stable operator-assigned Audiobookshelf source identifier; never an arbitrary URL supplied by a client.
- `item_id`: library item identifier.
- `audio_revision`: 64-character lowercase SHA-256 digest of a canonical, ordered audio manifest. The manifest algorithm is defined below. Do not use title, duration, or item ID alone as a revision.
- The cache namespace includes all three fields. Authentication and authorization must be checked independently of cache hits.

## Audiobookshelf manifest revision v1

The adapter reads `GET /api/items/{item_id}?expanded=1` using the caller's bearer credential. It uses the ordered `media.tracks` array, not the order of raw audio files or a playback session. No listening history is modified.

The revision is SHA-256 of compact ASCII JSON with no whitespace:

```json
["abs-manifest-v1",[["123",0,10125,123456,1700000000000125,1700000000000500]]]
```

Each row contains the file inode ID, book-relative offset in milliseconds, duration in milliseconds, size in bytes, modification time in microseconds, and change time in microseconds. Seconds and fractional millisecond file timestamps are rounded half-up to the respective integer unit. Only valid included tracks, contiguous within 1 ms of rounding error, are accepted. The first offset must be zero. Metadata-only title and cover changes do not affect the revision.

This revision fingerprints upstream file metadata, not audio bytes. It detects ordinary file and ordering changes after Audiobookshelf rescans; it cannot guarantee detection of a byte change hidden from the upstream manifest. A content digest can supplement metadata identity in future work; it is not part of this revision algorithm.

The internal ingestion adapter checks authorization and revision before and after copying a track, verifies the expected byte count, and deletes temporary audio when its context closes. Maximum metadata response: 4 MiB; maximum track: 512 MiB; maximum tracks: 1,000. Transfer limits and timeouts bound individual ingestion; the durable queue and worker admission policy bound aggregate work. No redirects or environment proxies are used.

## Ready window

```json
{
  "schema": "fitbaus.transcript/v1",
  "source_id": "home-library",
  "item_id": "book-1",
  "audio_revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "coverage": {"start_ms": 60000, "end_ms": 65000},
  "cues": [
    {"start_ms": 61000, "end_ms": 64000, "text": "A new chapter begins."}
  ]
}
```

All timing is integer milliseconds from the start of the entire audiobook, regardless of the number of source tracks. Coverage is a half-open interval of at most 300,000 ms. Cues are ordered, non-overlapping, contained within coverage, and half-open. Gaps are valid. A ready window with zero cues means the interval was processed and contained no narration. Missing coverage does not mean silence.

Text is Unicode plain text, not HTML. A cue may contain at most 1,200 characters. The contract admits up to 5,000 cues per window; serialized results are independently bounded by the job store.

The renderer selects cues from the current audio position rather than a separate wall clock. Seek and playback speed therefore require no transcript retiming.

## CPU engine qualification

The initial engine uses pinned Faster-Whisper 1.2.1 and the multilingual tiny model, with CPU INT8 inference, one model worker, configurable CPU threads and voice activity detection. The engine identifier is exposed in capabilities; cached results distinguish model and inference configuration (including requested language).

Each requested window is intersected with the ordered source tracks. FFmpeg decodes only the requested local slice to 16 kHz mono signed 16-bit PCM. Each slice is transcribed independently and segment timestamps are rebased into absolute book time. Cues are clipped to the window and normalized into non-overlapping intervals. Track rounding gaps of up to one millisecond are allowed. Decoder padding/truncation tolerance is bounded; malformed or substantially short audio fails instead of publishing a ready result. Adjacent windows can cut sentences; overlap-aware stitching is deferred.

Permissions and manifest revision are checked again before returning the complete window. The operator-only CLI is the qualification entry point. The engine does not expose a public synchronous transcription endpoint; durable job processing, cancellation and aggregate resource limits are described in the job API and background jobs documentation.

## Transport

The [job API](JOB-API.md) exposes authorized bounded windows and distinguishes queued, running, ready, failed, and stale revisions. Job submissions must be idempotent and bounded. The service must never accept an arbitrary media URL from a client or forward credentials to a redirected origin.

Do not enable access to cached transcripts merely because the caller knows an item ID. Each request must be scoped to the configured source and the caller's authorized library access. The operator token in the foundation is not a substitute for this authorization model.

Engine or network failure must not interfere with audiobook audio playback.

## Published narrator source windows

Servers advertising `narrator_source_api: true` support a separate read-only endpoint:

```text
GET /v1/items/{item_id}/narrator-source/{audio_revision}/{start_ms}/{end_ms}
```

Use the same operator or paired-device bearer authorization and `X-Audiobookshelf-Token` header as the existing job API. Request exact canonical five-minute windows (final short window allowed). The source is the server-configured ABS instance. The service authorizes the item, checks the current revision, publication marker and exact window digest, then rechecks remote audio/primary EPUB metadata and device authorization before responding. Full remote byte readback is performed at explicit publication, not per window. Metadata-hidden upstream changes are not detectable on every request.

A 200 response is an envelope with schema `fitbaus.narrator-published-source/v1`, `state: published`, `binding_sha256`, `text_basis: intended-source-text`, `timing_granularity` (`accepted-piece` or `pause-refined-piece`), `publication_authorized: true`, `playback_qualified: false`, optional `refinement_provenance`, and `window` containing the ordinary `fitbaus.transcript/v1` object. The window is intended source text and is not an observed ASR result. Do not assign it a Whisper profile or a synthetic job ID. Its provenance and selection must remain separate from job-bound summary/notation/visual features unless those features explicitly support it.

A 404 with `error: narrator_source_unavailable` means no active publication for the exact authorized revision (including withdrawal). A client may fall back to its ordinary ASR path in that case or when the capability is absent. Other errors (including authentication, stale revision, busy or corrupt data) must retain their existing meaning; do not interpret them as silence or successful publication. Clients must validate the envelope, identity and bounds, prevent stale cached publication use, and avoid mixing source types within an active book revision without an explicit selection transition. This endpoint does not implement client selection, change existing prepared ASR precedence or expose a public publication mutation API.
