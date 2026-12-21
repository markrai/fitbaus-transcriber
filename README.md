# FitBaus Transcriber

A standalone, self-hosted companion for timestamped audiobook narration. Designed for Audiobookshelf and any client that can consume a book-relative transcript.

FitBaus audiobook playback does not require this service. Transcription is an optional enhancement, not a prerequisite for listening.

## Development status

The service implements authorized Audiobookshelf ingestion, bounded CPU transcription, durable live and background jobs, persistent transcript caching and asynchronous HTTP delivery. Imported Large-v3 windows take precedence over matching lower-model windows. Summary, recap, diagram, concept and STEM annotation APIs are available. Versioned Linux AMD64 container publishing is configured for GitHub releases. The first public image requires a published release and successful publishing workflow.

## Launch the Heavy Transcriber (GPU Workbench)

On the GPU workstation, from this repository's root:

```powershell
.\heavy.bat
```

On Linux with a supported NVIDIA CUDA environment, or on Apple Silicon macOS with an existing configured MLX Narrator:

```sh
bash heavy.sh
```

The launchers use the canonical local Workbench and open the browser at http://127.0.0.1:8780 after the existing server and Audiobookshelf authentication prompts. No new service is installed. Set up Python 3.12, FFmpeg, CUDA and SSH as described in [GPU workstation setup](legacy-heavy/README.md#setup). For a new Windows GPU environment, run `powershell -File legacy-heavy/setup.ps1` once.

The launcher honors `FITBAUS_HEAVY_PYTHON` first (explicit executable path). On Windows and Linux it then searches the sibling `fitbaus-heavy-transcriber/.venv`, `legacy-heavy/.venv`, then the root `.venv`. On native Apple Silicon macOS, `heavy.sh` instead reads the `python` executable from the existing MLX Narrator configuration (`~/Library/Application Support/FitBaus/narrator.json` or `FITBAUS_NARRATOR_CONFIG`), checks native arm64 Python 3.12 and MLX/MLX-Audio package availability, and launches the same Workbench. If that configuration or runtime is missing, it fails with setup guidance rather than selecting a CUDA environment. See [native Apple Silicon Narrator setup](docs/NARRATOR.md#experimental-native-apple-silicon-narrator). It does not install dependencies, rewrite configuration or silently fall back to system Python. The existing sibling work directory is preferred, then `legacy-heavy/work`, then root `work`; a fresh setup defaults to root `work`. The selected default is printed at startup. Nothing is moved or deleted. Use `FITBAUS_HEAVY_WORK_DIR` or `--work-dir` to select a different directory; the explicit argument takes precedence.

Enter your Audiobookshelf server URL (including scheme and port), username and password in the local Workbench sign-in dialog. The successful address is saved in the selected Workbench data directory, independently of the optional remembered session. On Windows and macOS, Remember me saves renewable session credentials via DPAPI or Keychain, not the original password or browser storage. Explicit `--abs-url` / `FITBAUS_ABS_URL` takes precedence at startup. Existing configured transcription transport or launch addresses are bound to their workspace; use a separate workspace or explicit launch configuration to change that binding. The server's SSH/direct publication settings are still operator configuration, not Audiobookshelf credentials. The existing `FITBAUS_ABS_URL`, `FITBAUS_SSH_HOST` and `FITBAUS_REMOTE_DIR` settings are reused, or supply their equivalent options directly. For example:

```powershell
.\heavy.bat --port 8781 --work-dir "D:\Private work"
```

Run `heavy.bat --help` (Windows) or `bash heavy.sh --help` (Linux or configured Apple Silicon macOS) for the Workbench options. Direct HTTPS publication remains available via `--server-url`. Avoid running multiple workbenches against the same work directory.

## Narrator (local research foundation)

The experimental ebook-to-audiobook work begins with a single private synthetic narrator reference. See [Narrator reference binding and qualification](docs/NARRATOR.md). This phase does not expose synthesis jobs or change existing transcription behavior.

## NAS and Portainer deployment

For a GUI-based installation, use [Portainer, Synology and UGREEN instructions](docs/deployment/NAS-DEPLOYMENT.md). Portainer Docker Standalone uses [compose.release.yaml](compose.release.yaml) and its environment-variable editor. Synology Container Manager and UGREEN Docker projects can use the self-contained [compose.nas.yaml](compose.nas.yaml) template after replacing its placeholders. Pair from the container's GUI terminal without host SSH. Linux AMD64 only; physical NAS and first public image qualification remain pending.

## Guided installation (recommended)

Once a release containing the installer has been published and its public image is available, run the following on the Linux AMD64 Docker host in a new directory. Replace the illustrative tag with an available release. Review the downloaded script before running it.

```sh
mkdir -p fitbaus-transcriber
cd fitbaus-transcriber
VERSION=v0.1.0
curl -fsSLo install.sh "https://raw.githubusercontent.com/markrai/fitbaus-transcriber/$VERSION/install.sh"
bash install.sh install "$VERSION"
```

The wizard asks for the Audiobookshelf URL and the private LAN bind address/port, creates a random operator credential, resolves the published image to a digest, validates configuration, starts the service and displays the pairing code. An optional sign-in check verifies account access; neither the password nor source credential is saved. Tiny is ready without a separate model download. Docker Compose v2, Bash, curl, OpenSSL, flock and tar are required on the host; no local Python or Git checkout is needed.

```sh
bash install.sh status
bash install.sh pair
bash install.sh backup
bash install.sh upgrade v0.2.0
```

Use an actual newer published version for upgrade. The managed project identity stays fixed; upgrade takes a private cold backup before replacing the service, and preserves the volume, settings and pairing. Restart requires reauthorization of unfinished background jobs. See [guided installation and maintenance](docs/deployment/INSTALLATION.md) for all commands, recovery, and existing installations.

## Manual installation of a published container image

Published releases are distributed through [GitHub Container Registry](https://github.com/markrai/fitbaus-transcriber/pkgs/container/fitbaus-transcriber). This path requires Docker with Compose v2 on Linux AMD64, not a local Python environment, Git checkout or Docker build. ARM64 is not yet qualified.

After a release and its container publishing workflow have succeeded, choose its exact tag from [Releases](https://github.com/markrai/fitbaus-transcriber/releases). The example below uses `v0.1.0` as an illustrative tag; replace it with an available release.

```sh
mkdir -p fitbaus-transcriber
cd fitbaus-transcriber
VERSION=v0.1.0
curl -fsSLo compose.release.yaml "https://raw.githubusercontent.com/markrai/fitbaus-transcriber/$VERSION/compose.release.yaml"
(umask 077; set -C; printf 'TRANSCRIBER_TOKEN=%s\nTRANSCRIBER_IMAGE=ghcr.io/markrai/fitbaus-transcriber:%s\n' "$(openssl rand -hex 32)" "$VERSION" > .env)
```

Set `AUDIOBOOKSHELF_URL`, `AUDIOBOOKSHELF_SOURCE_ID` and, for access from the bike on a trusted LAN, `TRANSCRIBER_LAN_BIND` in `.env` as described below. The default published port is 8765 and the default bind is loopback. Do not expose plain HTTP to the public internet.

```sh
docker compose -f compose.release.yaml pull
docker compose -f compose.release.yaml up -d --wait --wait-timeout 120
docker compose -f compose.release.yaml exec transcriber python -m transcriber pair
```

Tiny is bundled in a read-only image directory. No model preparation or runtime download is required. The queue, cached transcripts, pairing records and any separately provisioned models remain in the named Compose volume. Do not run `down -v` when upgrading.

For updates, back up the data volume, download the selected release's Compose file, change only `TRANSCRIBER_IMAGE` in your existing `.env` and repeat the pull and up commands. Keep the same project name and volume. To switch from a source-build installation, use the existing installation directory and project name, retain its `.env` and volume, and set the new image variable. Do not run source and release deployments concurrently against the same volume.

Pin an image digest (`ghcr.io/markrai/fitbaus-transcriber@sha256:...`) for content-addressed deployments. Version tags are intended never to be overwritten, but registry tags are not inherently immutable. No floating `latest` tag is published in this phase.

## Optional audiobook summary provider

The server can be configured with an OpenAI-compatible chat-completions endpoint for audiobook summaries. It is disabled by default and independent of Whisper. See [summary provider configuration](docs/deployment/SUMMARY-PROVIDER.md) for local Ollama or other compatible endpoints, privacy, and current limitations. The authenticated [summary generation API](docs/api/SUMMARY-API.md) generates a summary only on an explicit request with current audiobook access. Successful summaries are cached in the data volume;

## Model policy

| Model | Distribution | Intended use |
| --- | --- | --- |
| Tiny | Bundled, default | Live Read Along |
| Base | Optional, not bundled | Candidate for live use after hardware qualification |
| Small | Optional, not bundled | Background recommended |

Only Tiny is used for uncached live inference. The authenticated capabilities response advertises the pinned model inventory and download progress. Optional model downloads may be managed by the local operator or a paired device; live model activation is a later phase. Qualified models can be selected for background jobs. Installed Base and Small automatically undergo a bounded hardware qualification when the service is configured for Audiobookshelf; the local CLI remains available for representative audiobook benchmarks. Medium and Large-v3 are not supported for on-server inference. The separate operator-only [Heavy Transcriber](https://github.com/markrai/fitbaus-heavy-transcriber) can import complete GPU-generated Large-v3 transcripts; imported matching windows take priority over Small, Base and Tiny. They are not exposed as downloadable models or ordinary background jobs. Tiny retains its previous engine ID and language profile so existing cached transcripts remain compatible. Model weights are from [Systran's Faster-Whisper Tiny](https://huggingface.co/Systran/faster-whisper-tiny/tree/d90ca5fe260221311c53c58e660288d3deb8d356), a conversion of OpenAI Whisper under the MIT license. The corresponding [license notice](licenses/whisper-MIT.txt) is included in the image.

### Manage optional models

Start a download on the server using the operator CLI. For image-based installations, use `docker compose -f compose.release.yaml` instead of `docker compose`.

```sh
docker compose exec transcriber python -m transcriber download-model base
docker compose exec transcriber python -m transcriber models
docker compose exec transcriber python -m transcriber download-model small
docker compose exec transcriber python -m transcriber cancel-model-download small
```

The start command admits a download and returns immediately. Use `models` to inspect progress and the terminal result; a second model cannot start until the first has finished. Downloads use fixed upstream revisions, verify file sizes and upstream SHA-256 (large files) or Git blob hashes, and atomically install into the data volume. Interrupted or cancelled staging is discarded; explicitly start again to retry. There is no automatic retry or partial-download resumption. The default optional-model quota is 1024 MiB (`TRANSCRIBER_MODEL_QUOTA_MIB`, accepted range 128–4096); at least 256 MiB of free disk is reserved during downloads. A 30-minute deadline bounds each download. Tiny stays the active inference model. Installed optional models are automatically queued for hardware qualification, but are not automatically activated for live inference or deleted. A download can share the server's CPU, disk and network with playback, so avoid large downloads during latency-sensitive reading.

Paired clients can inspect inventory and initiate or cancel bounded optional model downloads. The local operator command uses the existing operator token internally over loopback. Do not copy that token to ordinary clients. See [model management API](docs/api/MODEL-MANAGEMENT.md).

### Benchmark installed models

The automatic check uses the image's bundled five-minute synthetic English speech fixture and two fresh inference runs. It waits for memory admission, yields to uncached live requests, and runs before the next background window. Valid records are reused across restart, and stale records are rechecked. Failed checks can be retried from the bike. This measures hardware feasibility, not transcription accuracy or real-audiobook throughput. For a representative manual benchmark, run during a maintenance interval with no active Read Along jobs. Use a representative five-minute 16 kHz mono PCM16 WAV file. The benchmark uses the same model revisions and inference configuration as the service, two fresh subprocesses per installed model, and the configured inference deadline. It does not download models, activate them or store audiobook text.

```sh
docker compose exec -T transcriber python -m transcriber benchmark --model all --wav-stdin < sample.wav
docker compose exec -T transcriber python -m transcriber qualification
```

See [hardware qualification](docs/operations/QUALIFICATION.md) for the timing and memory admission policy. The benchmark shares the exclusive inference lock with playback, and should not be run during a workout. Tiny remains the default and only live inference model; qualified optional models can run background jobs.

### Prepare an audiobook in the background

```sh
docker compose exec transcriber python -m transcriber background-start --item-id BOOK_ID --model small
docker compose exec transcriber python -m transcriber background-status --job-id JOB_ID
docker compose exec transcriber python -m transcriber background-resume --job-id JOB_ID
```

Choose username/password (default) or an existing access token/API key at the interactive prompt. Passwords are exchanged directly with the configured Audiobookshelf server and are never saved. HTTPS is recommended; HTTP login requires explicit confirmation. Each job can process a whole book or start at an aligned five-minute offset using `--start-ms`. Live Read Along takes priority and can preempt background work. Completed windows and progress are stored together in a separate bounded database and served directly to Read Along on matching requests, preferring compatible prepared Large-v3, Small, Base and Tiny windows in that order. Background start and resume authorize the job for its lifetime in memory, automatically requesting renewable credentials when supported by Audiobookshelf. A restart or rejected source authorization requires an explicit resume. Pause, cancellation, completion and terminal failure release credentials. Use `background-list --item-id BOOK_ID`, `background-pause`, `background-cancel` or `background-discard` as needed. See [background job API](docs/api/BACKGROUND-JOBS.md).

## Publishing releases

Maintainers publish a GitHub release with a tag such as `v0.1.0`. The container workflow validates the tag, tests source, builds the Linux AMD64 image, and runs the image-based Compose smoke test, pairing check and real offline CPU transcription probes before pushing the version tag. It checks for an existing tag and refuses an observed overwrite. The image includes the AGPL license and OCI labels identifying the exact source revision, source repository and version. Corresponding source is available in this repository at the labeled revision.

On the first successful publication, verify the package is public in GitHub package settings; a public source repository does not guarantee public package visibility. Confirm an unauthenticated pull from a clean machine before announcing availability. PR CI exercises the same image verification path without publishing or requiring package write access.

## Run CI locally

The root launchers expose the three [ordinary CI jobs](.github/workflows/ci.yml) and the two [STEM research qualification jobs](.github/workflows/research.yml), using the current working tree, including uncommitted changes. The existing default and `all` remain production-only for compatibility; `full` explicitly runs all five suites.

Linux (or WSL2):

```sh
./ci.sh
./ci.sh tests
./ci.sh container
./ci.sh workbench
./ci.sh stem
./ci.sh renderer
./ci.sh full
```

Windows Command Prompt or PowerShell:

```bat
ci.bat
ci.bat tests
ci.bat container
ci.bat workbench
ci.bat stem
ci.bat renderer
ci.bat full
```

On Windows, production tests and container qualification use the default WSL2 distribution because the tests require Linux facilities such as PTYs and file locks. Install Python 3.12 in that distribution and enable Docker Desktop WSL integration or configure a local Linux AMD64 Docker engine. On Linux, install Python 3.12, Bash, Docker Engine with Compose v2, curl, espeak-ng and standard coreutils. On Ubuntu 24.04, the non-Docker dependencies can be installed with `sudo apt-get install python3.12 curl espeak-ng`. The production scripts do not install host dependencies or request elevated privileges. Workbench (`core` is an alias), STEM and renderer use native Windows Python 3.12 when invoked via ci.bat; on Linux they use Python 3.12 on the host. Workbench and renderer need Node.js 24 and npm and install their existing pinned decoder and committed renderer dependency graphs with `npm ci` as applicable. STEM tests do not need Node.js. No CUDA runtime, credentials or model weights are required for these three suites. Research and renderer remain separate from ordinary CI. Full mode continues after ordinary failures and returns nonzero if any suite fails; interrupts stop the run. Each root invocation emits one aggregate RESULT and TOC, colored in supported terminals. Existing legacy-heavy launchers and their core default and all selector remain available.

With no argument, both jobs run sequentially and the final exit status is nonzero if either fails. The tests job runs the complete unittest discovery, Python compilation and shell checks. The container job builds and deploys the source image, checks health, readiness, pairing and capabilities, then builds the release image and runs the existing synthetic-speech, offline CPU, API, persistence and NAS Compose verification scripts. The release-image build and verification share a 15-minute Docker-command deadline (bounded cleanup is separate). CI Docker probes close stdin, use bounded execution and emit stage headings. Short pairing and exec checks time out after 30 seconds; HTTP checks time out after 15 seconds. Release publishing, registry authentication and pushes are deliberately not part of CI.

The container job copies its build and test inputs to a disposable directory, ignores deployment environment settings and .env files, uses unique Compose project names and volumes, and binds only to loopback ports 18764, 18765 and 18766. These ports must be free. It uses a CI-only token and removes only its own containers, volumes and temporary image tags. It does not change the permissions of your real checkout or deploy to your existing project. Docker build cache is retained. Run against a local Docker engine; host networking and bind mounts must be accessible to it. Host hardware, Docker versions, network availability and build cache can affect timing and results.

## Run from source

Requirements: Docker and Docker Compose, or Python 3.12 for development.

```sh
git clone https://github.com/markrai/fitbaus-transcriber.git
cd fitbaus-transcriber
(umask 077; printf 'TRANSCRIBER_TOKEN=%s\n' "$(openssl rand -hex 32)" > .env)
docker compose up --build -d
curl http://127.0.0.1:8765/healthz
```

The default host binding is loopback. To use the service from another device on a trusted LAN, set `TRANSCRIBER_LAN_BIND` to the server's LAN address in `.env` and recreate the container. For remote use, put the service behind HTTPS with appropriate access controls. Never expose the unencrypted bearer-token endpoint publicly.

```sh
set -a
. ./.env
set +a
curl -H "Authorization: Bearer $TRANSCRIBER_TOKEN" http://127.0.0.1:8765/v1/capabilities
unset TRANSCRIBER_TOKEN
```

Keep `.env` private. Environment variables are visible to Docker administrators. The process also supports `TRANSCRIBER_TOKEN_FILE` instead of `TRANSCRIBER_TOKEN` for file-based secret management. The Compose example uses the environment variable.

The container runs as a non-root user, with a read-only root filesystem and persistent data volume. The CPU profile defaults to two CPU threads, a two-core CPU quota and a 2 GiB memory limit. These are initial configuration defaults, not measured minimum requirements.

## Update an existing deployment

From your cloned repository:

```sh
git pull --ff-only
./deploy.sh
```

The deployment script builds the current checkout, recreates the service if needed, waits for Docker health, and reports transcription readiness separately. It retains the existing Compose data volume and does not change `.env`, download the model again, or pull Git changes automatically. A healthy service without a configured source or prepared model reports a readiness warning. A failed build or unhealthy container exits unsuccessfully. Run `bash deploy.sh` if your checkout does not preserve executable permissions.

## Configure Audiobookshelf

Set these optional variables in `.env`:

```dotenv
AUDIOBOOKSHELF_URL=http://192.168.1.10:13378
AUDIOBOOKSHELF_SOURCE_ID=home-library
```

Use the address reachable from inside the container. A Docker service name on a shared network also works. HTTPS and the standard `/audiobookshelf` subpath are supported. For HTTP, use only a trusted private network. Assign a new source ID if you replace the underlying server with a different library. Restart with `docker compose up -d` after configuration changes.

The transcriber does not store an Audiobookshelf admin key. Each manifest request requires both the transcriber access token and the caller's own Audiobookshelf access token or API key. The source validates the caller's permission to access that exact item. Unauthorized responses are not bypassed by cache hits. Source credentials must not be put in URLs or logs.

A client can now request `GET /v1/items/{item_id}/manifest` with `Authorization: Bearer <transcriber-token>` and `X-Audiobookshelf-Token: <audiobookshelf-token>`. No arbitrary source URL or audio path can be supplied by a client. Audio is not exposed through a public download endpoint; ingestion is an internal adapter for the forthcoming engine.

## CPU transcription qualification

The Docker image includes the pinned multilingual Faster-Whisper Tiny checkpoint. Inference uses local CTranslate2 CPU INT8; audiobook audio is not sent to any third-party service. The legacy `prepare-model` command remains available for non-container development and is a no-op when the bundled model is present. Existing downloaded Tiny files remain untouched.

Run a 60-second test on a book (substitute its library item ID):

```sh
docker compose run --rm --no-deps transcriber transcribe --item-id YOUR_BOOK_ID --start-ms 0 --end-ms 60000
```

Choose username/password or an existing access token/API key at the interactive prompt. For scripted use, `--token-stdin` reads the credential from standard input; never put it in command-line arguments. The CLI returns a JSON transcript window to standard output. If the book is shorter than 60 seconds, reduce the end time. A failed operation produces no ready transcript. Each invocation processes at most five minutes of book time. Audio ingestion still downloads the relevant complete source track(s), subject to the 512 MiB per-track limit; partial remote audio reads are a future optimization.

Optional environment settings:

| Variable | Default | Purpose |
| --- | --- | --- |
| TRANSCRIBER_CPU_THREADS | 2 | Inference threads (1–8) |
| TRANSCRIBER_CPU_LIMIT | 2.0 | Docker CPU quota |
| TRANSCRIBER_MEMORY_LIMIT | 2g | Docker memory cap |
| TRANSCRIBER_LANGUAGE | auto | Detect language or set a lowercase two-letter code such as en |
| TRANSCRIBER_DECODE_TIMEOUT | 120 | FFmpeg timeout per track slice, in seconds (10–600) |

This slice targets Linux containers with a seekable local audio file, FFmpeg and CPU wheels. Only one inference worker is admitted per shared data directory. The service retains the queue lock until the worker exits; source credentials are passed through an anonymous memory-backed input descriptor, not persisted or placed on the command line. Fresh workers reload Tiny for every uncached window; cache hits do not spawn a worker. The job runner supervises each uncached window in a fresh process group with a configurable 120-second deadline (`TRANSCRIBER_INFERENCE_TIMEOUT`, 10–600 seconds). The worker is terminated on timeout or cancellation, and a subsequent window can start a new process. This is process isolation, not a separate memory cgroup; container-wide OOM remains possible. The default model is deliberately small for an initial CPU baseline; accuracy and throughput need measurement on the actual server before selecting production profiles.

## Durable jobs and cache

The existing `transcribe` command now submits an idempotent job, runs it, and returns its transcript. Repeating the same authorized request reuses the cached result if available.

For separate submission and execution:

```sh
docker compose run --rm --no-deps transcriber submit --item-id YOUR_BOOK_ID --start-ms 0 --end-ms 60000
docker compose run --rm --no-deps transcriber run-job --job-id YOUR_JOB_ID
docker compose run --rm --no-deps transcriber read-job --job-id YOUR_JOB_ID
```

Each command prompts for an Audiobookshelf credential (or accepts `--token-stdin`). The queue stores job identities, state, attempt counts and results in SQLite under the persistent data volume. It never persists upstream credentials. Access and revision are checked before execution and before returning any cached transcript. Changing the engine profile, language, audio revision or window produces a different job ID.

An exclusive Linux file lock prevents concurrent inference against the same data directory. On acquiring the worker lock, interrupted running jobs are recovered as queued unless their three-attempt budget is exhausted. Resume explicitly using `run-job` or repeat an authorized HTTP submission with a fresh credential; credentials are never recovered from disk. A failed job can be retried up to three total attempts.

| Variable | Default |
| --- | --- |
| TRANSCRIBER_MAX_JOBS | 512 |
| TRANSCRIBER_MAX_ACTIVE_JOBS | 64 |
| TRANSCRIBER_CACHE_MIB | 128 |

Completed and failed jobs are evicted by recency when admission or result storage reaches its limits. Queued and running jobs are never evicted. Each result is capped at 1 MiB. The cache limit counts serialized transcript payloads; SQLite metadata, transaction journal, model files and temporary audio are additional disk usage. SQLite retains allocated pages for reuse after eviction. Use the same queue limits for all invocations sharing the data directory. Do not run this experimental queue on a network filesystem without reliable Linux file locking.

The HTTP dispatcher runs one inference job at a time, prioritizing live requests over background work. Live pending credentials expire after ten minutes; background credentials remain in memory until the authorized job ends or is stopped, and supported local login sessions renew automatically. Running inference supports supervised cancellation. Use `discard-job --job-id YOUR_JOB_ID` locally (when no worker owns the data directory) to remove abandoned queued or failed jobs for deleted or inaccessible items.

## API

| Endpoint | Authentication | Purpose |
| --- | --- | --- |
| GET /healthz | None | Process liveness |
| GET /readyz | None | HTTP job admission readiness |
| GET /v1/capabilities | Bearer token | Version, source ID and available functionality |
| GET /v1/items/{item_id}/manifest | Both credentials | Authorized audio identity and timeline |
| POST /v1/jobs | Both credentials | Submit or resume an exact transcript window |
| GET /v1/jobs/{job_id} | Both credentials | Job status and dispatch state |
| GET /v1/jobs/{job_id}/transcript | Both credentials | Completed transcript window |
| DELETE /v1/jobs/{job_id} | Both credentials | Discard queued or failed job |

See [the transcript contract](docs/api/TRANSCRIPT-CONTRACT.md). The transcriber token is not an Audiobookshelf user credential. See [the job API](docs/api/JOB-API.md) for request examples, retry rules and response semantics. Readiness means a configured source, present model files and live dispatcher; it is not a guarantee of upstream connectivity or successful model loading.

## Development

```sh
python -m unittest discover -s tests -v
```

## Roadmap

See the [canonical roadmap](docs/ROADMAP.md) and [documentation index](docs/README.md). The GPU Workbench is now in this repository; lightweight CPU installations remain first-class. The separate Heavy Transcriber remains supported during the transition.

### Server-hosted Workbench (opt-in)

The integrated browser Workbench exposes the authorized audiobook catalog, covers, companion metadata and existing CPU background jobs. Start, pause, resume and cancel from the selected book; matching complete imported Large-v3 transcripts suppress inferior submissions. Native GPU/SSH execution remains available. The local `prepare-epub` command prepares enrichment from a complete retained CPU or imported Large-v3 transcript without GPU dependencies. Browser-triggered heavy parsing and direct publication are not yet exposed. See [hosted Workbench setup and security boundaries](docs/architecture/WORKBENCH.md). Native Workbench also supports optional direct publication with `--server-url` through the authenticated hosted receiver; SSH remains supported.

No cloud service or FitBaus installation is required by the transcriber itself. Ordinary playback remains independent of transcription.

## License

AGPL-3.0. See [LICENSE](LICENSE).


## Pair a FitBaus bike

With the service running, use `docker compose exec transcriber python -m transcriber pair`. Enter the displayed XXXX-XXXX code in Settings → Transcriber on the bike. Codes expire after ten minutes, are single-use, and are invalidated after five incorrect attempts. Issuing another code replaces the previous code. Restarting the service invalidates outstanding codes, not paired credentials. The bike receives its own random 256-bit bearer credential; the operator token stays on the server. Device credential hashes persist in the data volume (maximum 32 credentials). Pair only trusted devices: they may request or cancel bounded optional model downloads and authorize background preparation for items they can access. To revoke all paired credentials, run `docker compose exec transcriber python -m transcriber revoke-pairings`; the operator token and cached transcripts remain unaffected. Paired live and background grants are revoked and their running inference interrupted; completed windows are retained. Queued live jobs need fresh authorization; cancelled active live jobs can be retried within the existing attempt budget. An already admitted model download may finish. Disconnect on the bike removes its local credential; revoke-pairings also invalidates credentials from lost devices.

Use HTTPS for untrusted networks. Plain HTTP pairing and bearer traffic are not encrypted; bind only to a trusted LAN address for local testing and do not expose the port publicly. Pairing does not grant Audiobookshelf access: each item/job request still requires the caller's Audiobookshelf credential.

### Original ebook visuals

See [visual delivery staging](docs/api/VISUAL-DELIVERY.md) for the operator-only candidate ingestion contract. Authenticated staged-preview retrieval is available; candidate qualification does not prove edition equivalence or playback timing.

### Shared STEM recognition engine

The model-independent, standard-library-only mathematical recognizer is maintained in `transcriber.stem`. See [Shared STEM engine](docs/architecture/STEM-ENGINE.md) for recognition, scheduling, caching and relevance boundaries. Authorized narration requests can trigger bounded asynchronous annotation generation; staged candidates remain supported.

### Staged spoken-math annotations (S.2E.1)

Heavy Transcriber notation candidates (fitbaus.notation-annotation-candidate/v1) can be admitted locally using `python -m transcriber stage-notation --token-stdin --candidate-id SHA256` inside the configured server container. The first stdin line is the authorized Audiobookshelf access token; the remaining stdin bytes are the unchanged canonical candidate JSON. Do not pass credentials on the command line. Admission checks the current source manifest, completed matching Large-v3 parent, complete canonical transcript digest, each source-window digest, exact original code-point spans, cue timing, ordered nonoverlapping annotations, supported policies and bounded normalized PNG payloads. The server does not interpret or execute LaTeX or prove mathematical correctness. PNGs are validated structurally, not semantically compared to the equation. No ebook is required. One independent notation candidate per transcript parent; replacement is transactional, reimport/delete cascades, and identical retries reuse the candidate. Limits: 32 candidates, 64 MiB aggregate candidate bytes, 32 MiB individual artifact, 2048 annotations, 16 MiB unique PNG payload per candidate. All qualification flags remain false. The CLI returns a redacted staging acknowledgement. HTTP retrieval is described below; staging alone does not qualify playback.

#### Notation retrieval (S.2E.2)

Authenticated capabilities advertise notation_preview_api. GET /v1/items/{item_id}/notation/{audio_revision}/{window_start_ms} returns fitbaus.notation-window/v1 for an aligned five-minute transcript window (including a shorter final window). Both the existing operator/paired-device credential and Audiobookshelf token are required. No EPUB access is needed. The response contains revision, exact source window digest, profile, cue count, candidate identity, original source spans/timestamps, image dimensions/digests and policy identifiers, with no raw TeX or embedded image bytes. Unavailable candidates and staged empty windows are distinguished. Manifest size is capped at 1 MiB. GET /v1/items/{item_id}/notation/{audio_revision}/{window_start_ms}/{candidate_id}/png/{png_sha256} returns only an image referenced by that window. Both endpoints use no-store; PNGs have nosniff and exact content length. Source authorization is rechecked even on a cached snapshot, paired-device revocation is rechecked, and replacement/reimport invalidates candidate identity. A single validated notation snapshot expires after 60 seconds; notation and EPUB retrieval share the existing single-request admission slot. Unknown images/windows return 404, changed candidates/revisions 409, busy 429. No equation execution or playback qualification. The Android client must verify exact cue spans and current transcript window before presenting images.

On Apple Silicon macOS, an optional native menu-bar launcher can be built locally for the existing Workbench environment. See [macOS Workbench launcher](docs/operations/MACOS-WORKBENCH-LAUNCHER.md). Login-item startup and native permission handling require physical qualification.
