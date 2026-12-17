# Narrator EPUB association audit (E.A.1)

Run this on the original Narrator host/workspace with the current audit code in an idle, separate checkout or after narration completes. Do not update BOBBY's active trial checkout or dependencies. The command uses the existing private Narrator configuration and ordinary Audiobookshelf login. It starts no GPU process, writes no delivery receipts, uploads nothing, and does not change the library.

```powershell
python -m transcriber.workbench.audiobook_epub_audit --job-id JOB_SHA256 --item-id ABS_ITEM_ID --abs-url http://YOUR_ABS_HOST:PORT
```

Use the job ID from the retained mastered record under the configured Narrator workspace's audiobooks directory and the exact Audiobookshelf item ID from its item page. Run with the original configuration (including FITBAUS_NARRATOR_CONFIG when used). For filesystem deliveries, retain the existing FITBAUS_NARRATOR_ABS_PRIVATE_LIBRARY, FITBAUS_NARRATOR_ABS_LIBRARY_ID and FITBAUS_NARRATOR_ABS_CONTAINER_PATH settings; an API receipt uses the original authenticated account and destination instead. For an older receipt-less flat delivery, the command requires a unique saved EPUB project matching the mastered plan and the deterministic flat path. It cannot recover an absent source project, an arbitrary manually relocated audiobook or a book from title alone. A missing or ambiguous binding blocks the audit.

The audit validates the retained project seal and original EPUB bytes, matches the exact library/item/audio path, streams and hashes the remote audio and same-size companion candidates, and checks the identity/metadata again. It handles one item, up to eight EPUB candidates and existing per-file bounds. A complete audiobook readback may take time and network bandwidth. Use it outside active delivery/cleanup; this is a point-in-time observation, not a filesystem transaction or future repair authorization.

| State | Meaning / next action |
| --- | --- |
| exact_primary | The original EPUB is the item's primary ebook and its bytes match. No repair. |
| exact_attached_not_primary | Exact original present in the expanded item, but not primary. Inspect Audiobookshelf's ebook selection and scanning behavior; do not upload another copy. |
| epub_not_reported | No EPUB or primary ebook reported by Audiobookshelf. Inspect the actual VEGA item directory to distinguish absent bytes from stale scanner metadata. |
| different_ebook | A different EPUB or primary ebook is reported. Preserve it; investigate edition and intended association. |
| multiple_exact_epubs | More than one byte-identical EPUB is reported. Do not delete or replace automatically. |
| blocked (exit 2) | Identity, authorization, source, metadata or integrity could not be established. Resolve the blocker before considering any repair. |

Exit 0 means exact primary; exit 1 means a completed audit with another state. The JSON includes exact job, book, project and item IDs, source digest/size, delivery route and candidate roles; no credentials, ebook text or audio payload. A reported attached file is not necessarily a primary readable ebook. A missing metadata row is not proof of absence on disk.

## E.A.2: evidence-led repair

After collecting the report, inspect the exact Audiobookshelf item and its backing folder on VEGA, with the library owner. Preserve the existing item ID, progress, audio, covers and any additional files. If the EPUB is already present, check its SHA-256 against the report and investigate scanning/association before considering a transfer. If the exact original is absent in a dedicated grouped item directory, plan an explicitly approved non-overwriting EPUB-only addition and rescan; verify the resulting primary association and remote bytes with this audit. A flat legacy item in a shared root needs a separately reviewed migration because adding a generic source.epub beside unrelated books is unsafe and moving audio may change item IDs. Never blindly re-upload the entire book, rename/move audio, replace another ebook or trigger library-wide scans. No automatic repair or migration is included in E.A.1. Record physical findings, approved steps, and before/after item identities in the Phase A evidence before closing E.A.
