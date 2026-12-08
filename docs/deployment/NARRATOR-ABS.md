# Deploy Narrator to a private Audiobookshelf library

This runbook covers the local Windows/WSL2 Narrator and an existing Audiobookshelf deployment. It does not provision a public audiobook service, change existing library permissions, or require a new administrator token in FitBaus.

## 1. Inventory the existing server

On the Audiobookshelf host, inspect the actual container and its mounts before choosing a path:

```sh
docker ps --format '{{.Names}} {{.Image}}'
docker inspect YOUR_ABS_CONTAINER --format '{{range .Mounts}}{{println .Source "->" .Destination}}{{end}}'
```

Replace YOUR_ABS_CONTAINER with the actual container name. Identify the Compose or Portainer stack that owns it and back up its configuration before any change. Do not print the full container environment or copy credentials into a report.

Choose a dedicated private directory on the same filesystem as a writable staging parent. The parent must be outside **all** existing watched Audiobookshelf library folders. Prefer an already authorized private SMB share if its layout and permissions meet this requirement. If not, configure a narrowly scoped private share using the host's existing administration process. Do not publish a new share anonymously, change permissions recursively, or expose the service to the internet.

Add the dedicated directory as a bind mount using the actual existing stack configuration (read-only in the Audiobookshelf container is sufficient if its configuration and metadata storage remain separately writable and the operator does not require server-side file edits). Preserve every other mount and setting. Do not run a second container against the same Audiobookshelf database. Do not assume that a watched filesystem event from SMB will be received; indexing must be observed.

## 2. Configure the private library

In Audiobookshelf administration, add a **Books** library named FitBaus Narrated, selecting the exact new folder path inside the container. Restrict access to authorized users; verify access using the actual playback account on the bike. Enable filesystem watching or a suitable periodic scan. If the installed server does not support the expected watcher, an administrator may perform an initial scan from the Audiobookshelf UI; do not silently grant FitBaus administrator permissions.

Record the library ID from the library administration UI or the authenticated read-only API. Record the actual Windows path to the same directory and the exact POSIX container path. The three values must refer to the same private destination. Example values below are placeholders, not known infrastructure facts:

| Variable | Value |
| --- | --- |
| FITBAUS_NARRATOR_ABS_PRIVATE_LIBRARY | `\\server\private-share\narrated` |
| FITBAUS_NARRATOR_ABS_LIBRARY_ID | Actual private library ID |
| FITBAUS_NARRATOR_ABS_CONTAINER_PATH | `/fitbaus-narrated` |

## 3. Preflight from Titan

Use PowerShell in the canonical repository. Replace all placeholders with observed values. These changes initially affect only the current shell.

```powershell
$env:FITBAUS_NARRATOR_ABS_PRIVATE_LIBRARY = '\\server\private-share\narrated'
$env:FITBAUS_NARRATOR_ABS_LIBRARY_ID = 'ACTUAL_LIBRARY_ID'
$env:FITBAUS_NARRATOR_ABS_CONTAINER_PATH = '/fitbaus-narrated'
.\heavy.bat --check-delivery
```

The existing Narrator JSON and configured Audiobookshelf URL are required. If the URL is not configured through the environment, supply the actual URL using `--abs-url`.

The preflight creates uniquely named disposable directories in the staging parent and the destination, writes a tiny non-media file, checks non-replacement behavior, verifies promotion and exact bytes, and cleans up its own probes. It does not create a library, authenticate, run synthesis, scan the server or transfer actual book content. A crash or cleanup failure may leave uniquely named probe directories; inspect those specific directories before removing them. `LOCAL_PREFLIGHT_PASS` proves local filesystem behavior only.

After the preflight succeeds and the administrator verifies the actual private mount and library, persist the three non-secret destination variables for the current Windows user:

```powershell
$names = @(
    'FITBAUS_NARRATOR_ABS_PRIVATE_LIBRARY',
    'FITBAUS_NARRATOR_ABS_LIBRARY_ID',
    'FITBAUS_NARRATOR_ABS_CONTAINER_PATH'
)
foreach ($name in $names) {
    [Environment]::SetEnvironmentVariable($name, [Environment]::GetEnvironmentVariable($name, 'Process'), 'User')
}
.\heavy.bat
```

Run in the same shell or start a fresh shell afterward. Do not persist ABS credentials in environment variables or in the repository. In Workbench, Narrator can generate and deliver while signed out; index confirmation uses the existing authenticated Transcriber session.

## 4. Physical acceptance

Use a short disposable EPUB with content and artwork you have the right to transfer. Select its chapters, acknowledge the research/non-commercial terms, and explicitly approve transfer of both the generated audio and complete original EPUB. Start creation.

Record the local sealed book identity, M4B and EPUB SHA-256 values, and confirm the copied files match on the actual server. Observe the actual indexed library item in Audiobookshelf, including title, author, cover, chapter boundaries, AI narrator identification, audio playback, ebook reading and access by the Trainer account. Confirm both files belong to one item. Retry delivery and verify that neither the source nor the destination is overwritten or duplicated. Verify an unavailable destination leaves the completed local book usable and can subsequently be retried; exercise this on a disposable isolated destination, not by disrupting an active household library.

Do not mark the deployment complete on CI success, filesystem preflight, or transfer receipt alone. The physical acceptance record should include the commit, observed paths, library/item IDs, byte/hash comparison, playback result, retry result and remaining defects. Keep private network paths and credentials out of the public repository.

## 5. Rollback

If the deployment is not ready, stop Workbench normally and remove only the three user-level destination variables that were added for this integration (restore previous values instead if any existed). Remove or disable the dedicated library from Audiobookshelf only after confirming that it contains no other data and that the administrator understands whether removal deletes files. Revert only the dedicated mount/share changes using the saved stack configuration. Preserve all original EPUBs, generated M4Bs and checkpoint workspaces. Do not delete the entire Audiobookshelf database or any existing library.
