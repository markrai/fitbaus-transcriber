# Read Along display relay (R.2A)

An in-memory, bounded transport for a paired Trainer publisher and a read-only TV receiver. The server does not fetch audiobook material, start jobs, or store display history. It receives only the current presentation from a device that has explicitly enabled display sharing. Trainer and Roku integration are subsequent changes.

A developer receiver package generates a random 128-bit lowercase hex secret locally, prefixed with `tv_`. Supply this same reader credential to the paired Trainer when starting the display. The receiver must never receive the ordinary Trainer or operator credential. Treat the package and reader credential as private. A reader credential is a bearer capability, not a device identity.

## API

All requests use Authorization: Bearer TOKEN; publisher requests use the existing paired-device token (operator credentials excluded); receiver GET uses the distinct `tv_` credential only. POST body is JSON, limited by the existing 4096-byte request cap.

- POST /v1/display/start: {"reader":"tv_<32 lowercase hex>"}; response {"session":"<32 hex>","expires_in":43200,"frame_ttl":8}. Replaces only the caller's previous display; a reader already claimed by another owner returns 409.
- POST /v1/display/publish: {"session":"...","sequence":0,"frame":{"title":"...","author":"...","clock":"...","narration":"...","summary":"...","status":"...","progress":0}}. Strictly increasing integer sequence; progress 0–1000. Text limits 200/160/64/480/240/64 characters respectively, control characters excluded except newline. Publisher must bound the serialized UTF-8 request to 4096 bytes. 
- GET /v1/display/frame: returns the latest frame with schema "fitbaus.display/v1"; returns 404 if absent, expired, stopped or revoked. No source credentials, session identifier, or library access.
- POST /v1/display/stop: {"session":"..."}; stops that owner's exact session.
- GET /v1/capabilities: display_relay_api true for ordinary authorized clients.

At most 16 concurrent sessions, one per paired owner. Session lifetime 12 hours; frame lifetime eight seconds from server receipt. No replay history, disk persistence, or automatic publication. Expiry is enforced on access and stale frames are discarded on relay activity. Revoking paired devices clears all sessions; each access also checks owner authorization. Restart clears sessions. GET responses use no-store. A failed receiver must clear stale content. Publisher must stop on playback/account changes and must not queue unbounded old snapshots.

## Transport boundary

Use HTTPS with verified certificates for real content wherever possible; this HTTP service can sit behind the existing TLS reverse proxy. Existing trusted-LAN HTTP deployment does not provide confidentiality or server authentication. A future sender/receiver may support explicit, per-session trusted-LAN cleartext consent, but must not silently downgrade or expose this service publicly. A reader token does not encrypt the narration. A receiver ZIP is a credential-bearing artifact and must not be committed or shared. Sideload installation through Roku's local developer installer is also a trusted-LAN operation.

## Qualification

Unit tests exercise bounds, ownership, read-only scope, sequence ordering, expiry, revocation and replacement. HTTP routing and physical sender/receiver qualification are separate gates. No changes to transcription, summaries, STEM recognition or existing playback behavior.

## R.2B discovery

An open Roku receiver polls GET /v1/display/frame with its private reader bearer and X-Fitbaus-Receiver: roku-v1. This registers only a 12-second in-memory presence lease keyed by the credential digest, even when no session exists (404). At most 32 presence records. GET /v1/display/available requires the existing paired publisher token and returns only opaque digest IDs and a short disambiguating label. POST /v1/display/start also accepts {"display_id":"<64 hex>"} for an available receiver. No reader bearer is disclosed. Discovery is not authentication of a physical TV: on a trusted LAN, a local process can advertise a receiver or exhaust the presence slots. The publisher must explicitly select a display, never silently send narration to a newly discovered receiver. Do not expose the discovery service on a public/untrusted network. HTTP is not confidential. The existing secret-based start remains compatible.
