from pathlib import Path
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[2] / "legacy-heavy"

from transcriber.audiobookshelf import Audiobookshelf, SourceConfig, SourceError, identifier, valid_bearer
from transcriber.contract import TranscriptWindow, Cue, MAX_WINDOW_MS, SCHEMA
from transcriber.engine import FORMATS, BYTES_PER_MS
from transcriber.backends.cuda import GpuEngine, REVISION, PROFILE_PREFIX

BUNDLE_SCHEMA = "fitbaus.heavy-transcript/v1"
MAX_BUNDLE = 32 * 1024 * 1024
MAX_BOOK_MS = 100 * 60 * 60 * 1000


NOTATION_RECEIVER_REASONS = frozenset((
    "unauthorized", "forbidden", "not_found", "stale_revision", "upstream_unavailable",
    "upstream_error", "invalid_manifest", "invalid_response", "transfer_timeout", "size_limit",
    "notation_storage_full", "Complete matching Large-v3 transcript required",
    "Incomplete imported notation transcript", "Invalid imported notation transcript window",
    "Notation source window does not match imported transcript",
    "Notation source span does not match imported transcript", "Notation transcript digest mismatch",
    "Notation candidate digest or size mismatch", "Unsupported notation candidate contract",
    "Invalid notation candidate contract", "Invalid notation profile",
    "Unsupported notation recognition policy", "Unsupported notation renderer policy",
    "Invalid notation PNG count", "Invalid notation PNG encoding", "Invalid or duplicate notation PNG",
    "Notation PNG dimensions disagree", "Notation PNG quota exceeded", "Invalid notation PNG ordering",
    "Incomplete notation source windows", "Invalid notation source window coverage",
    "Notation cue quota exceeded", "Invalid notation annotation count",
    "Invalid notation annotation ordering", "Invalid notation window identity",
    "Invalid notation expression metadata", "Invalid notation image reference",
    "Invalid notation span count", "Invalid notation source span", "Invalid notation cue continuation",
    "Overlapping or unordered notation spans", "Invalid notation timing bounds",
    "Unreferenced notation PNG", "Invalid notation candidate summary",
    "Stored notation candidate is corrupt", "Invalid visual delivery fields",
    "Invalid visual delivery integer", "Invalid visual delivery digest",
    "Invalid normalized PNG", "Invalid normalized PNG structure",
))


class NotationReceiverError(RuntimeError):
    def __init__(self, reason):
        self.reason = reason if reason in NOTATION_RECEIVER_REASONS else "unclassified receiver failure"
        super().__init__(self.reason)


class TranscriberServer:
    def __init__(self, host, remote_dir):
        import shlex
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}", host):
            raise ValueError("Invalid SSH host")
        if not remote_dir.startswith("/"):
            raise ValueError("Use an absolute remote Compose directory")
        self.prefix = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host]
        self.remote = "cd " + shlex.quote(remote_dir) + " && docker compose exec -T transcriber "

    def call(self, command, data=None, timeout=180):
        result = subprocess.run(self.prefix + [self.remote + command], input=data,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        if result.returncode != 0:
            if re.fullmatch(r"python -m transcriber stage-notation --token-stdin --candidate-id [0-9a-f]{64}", command):
                prefix = b"Transcription failed: "
                for line in result.stderr.splitlines():
                    if line.startswith(prefix):
                        reason = line[len(prefix):].decode("ascii", errors="replace")
                        if reason in NOTATION_RECEIVER_REASONS:
                            raise NotationReceiverError(reason)
            raise RuntimeError("transcriber server command failed; check SSH, Compose and importer availability")
        return json.loads(result.stdout)

    def configuration(self):
        import shlex
        code = ("import json; from transcriber.config import Config; "
                "from transcriber.background import heavy_profile; "
                "c=Config.from_env(); print(json.dumps(dict(source_id=c.source.source_id,profile=heavy_profile(c.engine))))")
        value = self.call("python -c " + shlex.quote(code))
        identifier(value["source_id"])
        profile = value["profile"]
        if not re.fullmatch(re.escape(PROFILE_PREFIX) + r"(auto|[a-z]{2})", profile):
            raise ValueError("Incompatible transcriber server heavy profile")
        return value

    def transfer(self, kind, token, payload, candidate_id=None, timeout=180):
        if kind == "transcript":
            command = "python -m transcriber import-heavy --token-stdin"
        elif kind in ("visuals", "notation") and isinstance(candidate_id, str) and re.fullmatch(r"[0-9a-f]{64}", candidate_id):
            command = "python -m transcriber stage-" + kind + " --token-stdin --candidate-id " + candidate_id
        else:
            raise ValueError("Unsupported publication operation")
        data = token.encode("ascii") + b"\n" + payload
        if timeout == 180:
            return self.call(command, data)
        return self.call(command, data, timeout=timeout)

    def register_narrator_source(self, token, raw, binding):
        if (not valid_bearer(token) or not isinstance(raw, bytes) or not 0 < len(raw) <= 64 * 1024 * 1024
                or not re.fullmatch(r"[0-9a-f]{64}", binding["binding_sha256"])):
            raise WorkbenchError("Invalid narrator source transfer input")
        data = token.encode("ascii") + b"\n" + raw
        digest = binding["binding_sha256"]
        manifest = binding["manifest"]
        item, revision = identifier(manifest["item_id"]), manifest["audio_revision"]
        if not re.fullmatch(r"[0-9a-f]{64}", revision):
            raise WorkbenchError("Invalid narrator source revision")
        result = self.call("python -m transcriber stage-narrator-source --token-stdin --binding-id " + digest,
                           data, timeout=3600)
        if result.get("binding_sha256") != digest or result.get("state") != "staged":
            raise WorkbenchError("Invalid source staging acknowledgement")
        return self.call("python -m transcriber publish-narrator-source --token-stdin --item-id " + item
                         + " --revision " + revision + " --binding-id " + digest,
                         token.encode("ascii") + b"\n", timeout=3600)

    def publish(self, token, bundle):
        payload = json.dumps(bundle, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        if len(payload) > MAX_BUNDLE:
            raise ValueError("Transcript bundle exceeds import limit")
        value = self.transfer("transcript", token, payload)
        if (value.get("state") != "completed" or value.get("model") != "large-v3" or
                value.get("audio_revision") != bundle["audio_revision"] or
                value.get("windows") != len(bundle["windows"])):
            raise ValueError("Invalid import acknowledgement")
        return value

    def stage_visuals(self, token, artifact_id, raw, identity, count):
        return self._stage_candidate("visuals", "Visual", token, artifact_id, raw, identity, count)

    def stage_notation(self, token, artifact_id, raw, identity, count):
        return self._stage_candidate("notation", "Notation", token, artifact_id, raw, identity, count)

    def _stage_candidate(self, kind, label, token, artifact_id, raw, identity, count):
        if (not valid_bearer(token) or not isinstance(artifact_id, str)
                or not re.fullmatch(r"[0-9a-f]{64}", artifact_id)
                or not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BUNDLE
                or hashlib.sha256(raw).hexdigest() != artifact_id):
            raise WorkbenchError("Invalid " + label.lower() + " transfer input")
        try:
            value = self.transfer(kind, token, raw, artifact_id, timeout=300)
        except NotationReceiverError:
            raise
        except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError):
            raise WorkbenchError(label + " staging failed; check receiver version, source access, matching transcript and storage, then retry") from None
        parent = ["fitbaus-background-v1", identity["source_id"], identity["item_id"],
                  identity["audio_revision"], identity["profile"], 0, identity["duration_ms"]]
        expected_job = hashlib.sha256(json.dumps(parent, separators=(",", ":")).encode("ascii")).hexdigest()
        if (not isinstance(value, dict) or value.get("state") != "staged"
                or value.get("candidate_id") != artifact_id
                or value.get("audio_revision") != identity["audio_revision"]
                or type(value.get("candidate_count")) is not int or value["candidate_count"] != count
                or type(value.get("reused")) is not bool or value.get("playback_qualified") is not False
                or value.get("job_id") != expected_job):
            raise WorkbenchError("Invalid " + label.lower() + " staging acknowledgement; retry to confirm")
        return {key: value[key] for key in ("state", "candidate_id", "job_id", "audio_revision",
                                           "candidate_count", "reused", "playback_qualified")}


class Library:
    def __init__(self, address, source_id, token, refresh=None):
        self.source = Audiobookshelf(SourceConfig(source_id, address))
        self._set_session(token, refresh)
        self._lock = threading.Lock()

    @classmethod
    def login(cls, address, source_id, username, password):
        source = Audiobookshelf(SourceConfig(source_id, address))
        token, refresh = source.login_session(username, password)
        return cls(address, source_id, token, refresh)

    def _set_session(self, token, refresh):
        if not valid_bearer(token) or (refresh is not None and not valid_bearer(refresh)):
            raise ValueError("Invalid Audiobookshelf credential")
        self._session = (token, refresh)

    def authorized(self, action):
        with self._lock:
            session = self._session
        try:
            return action(session[0])
        except SourceError as error:
            if error.code != "unauthorized":
                raise
        with self._lock:
            if self._session is session:
                if session[1] is None:
                    raise SourceError("unauthorized")
                self._set_session(*self.source.refresh_session(session[1]))
            token = self._session[0]
        return action(token)

    def get_json(self, path):
        def fetch(token):
            with self.source._get(path, token) as response:
                if response.headers.get_content_type() != "application/json":
                    raise ValueError("Unexpected library response")
                data = b"".join(self.source._chunks(response, 4 * 1024 * 1024, time.monotonic() + 30))
            return json.loads(data)
        return self.authorized(fetch)

    def books(self, *, max_pages=None, max_books=None, deadline=None):
        from transcriber.enrichment.companions import FORMATS

        result = {}
        pages = 0
        for library in self.get_json("/api/libraries")["libraries"]:
            if library.get("mediaType") != "book":
                continue
            library_id = identifier(library["id"])
            for page in range(1000):
                if ((max_pages is not None and pages >= max_pages)
                        or (deadline is not None and time.monotonic() >= deadline)):
                    raise SourceError("size_limit")
                pages += 1
                data = self.get_json(f"/api/libraries/{library_id}/items?limit=100&page={page}&minified=1")
                rows = data["results"]
                if not isinstance(rows, list) or len(rows) > 100:
                    raise ValueError("Invalid library page")
                for row in rows:
                    if row.get("isMissing") or row.get("isInvalid"):
                        continue
                    item_id = identifier(row["id"])
                    media = row.get("media") or {}
                    meta = media.get("metadata") or {}
                    tracks = media.get("numTracks", media.get("numAudioTracks"))
                    if tracks == 0:
                        continue
                    ebook_format = media.get("ebookFormat")
                    if not ebook_format and isinstance(media.get("ebookFile"), dict):
                        ebook = media["ebookFile"]
                        metadata = ebook.get("metadata")
                        ebook_format = ebook.get("ebookFormat") or (
                            metadata.get("ext") if isinstance(metadata, dict) else None)
                    ebook_format = ebook_format.lower().removeprefix(".") if isinstance(ebook_format, str) else None
                    duration = media.get("duration")
                    if type(duration) not in (int, float) or not 0 <= duration <= 2**53 - 1 or not math.isfinite(duration):
                        duration = 0
                    result[item_id] = {"id": item_id, "title": str(meta.get("title") or item_id)[:300],
                                       "ebook_format": ebook_format if ebook_format in FORMATS else None,
                                       "author": str(meta.get("authorName") or "")[:200],
                                       "duration": duration}
                if max_books is not None and len(result) > max_books:
                    raise SourceError("size_limit")
                if len(rows) < 100 or (page + 1) * 100 >= data.get("total", float("inf")):
                    break
            else:
                raise ValueError("Library page limit exceeded")
        return sorted(result.values(), key=lambda book: book["title"].casefold())

    def companions(self, item_id):
        from transcriber.enrichment.companions import discover

        identifier(item_id)
        item = self.get_json(f"/api/items/{item_id}?expanded=1")
        return discover(item, item_id)

    def epub_inventory(self, item_id, file_id):
        from transcriber.enrichment.epub_inventory import inspect_epub

        return self.inspect_companion(item_id, file_id, inspect_epub)

    def epub_assets(self, item_id, file_id):
        from transcriber.enrichment.epub_assets import extract_assets

        return self.inspect_companion(item_id, file_id, extract_assets)

    def inspect_companion(self, item_id, file_id, inspect):
        from transcriber.enrichment.epub_inventory import EpubError, MAX_EPUB_BYTES

        identifier(item_id)
        identifier(file_id)
        candidate = next((row for row in self.companions(item_id) if row.file_id == file_id), None)
        if candidate is None or candidate.format != "epub":
            raise EpubError("Selected EPUB companion is unavailable or no longer an EPUB")
        if candidate.size > MAX_EPUB_BYTES:
            raise SourceError("size_limit")

        def fetch(token):
            with tempfile.TemporaryFile() as target:
                with self.source._get(f"/api/items/{item_id}/file/{file_id}", token) as response:
                    length = response.headers.get("Content-Length")
                    if length is not None and length != str(candidate.size):
                        raise SourceError("stale_revision")
                    for chunk in self.source._chunks(response, candidate.size, time.monotonic() + 120):
                        target.write(chunk)
                if target.tell() != candidate.size:
                    raise SourceError("incomplete_epub")
                current = next((row for row in self.companions(item_id) if row.file_id == file_id), None)
                if current != candidate:
                    raise SourceError("stale_revision")
                return inspect(target)

        return {"item_id": item_id, "file_id": file_id, **self.authorized(fetch)}

    def cover(self, item_id):
        identifier(item_id)
        def fetch(token):
            with self.source._get(f"/api/items/{item_id}/cover?width=256", token) as response:
                kind = response.headers.get_content_type()
                if kind not in ("image/jpeg", "image/png", "image/webp"):
                    raise ValueError("Unsupported cover")
                return kind, b"".join(self.source._chunks(response, 1024 * 1024, time.monotonic() + 15))
        return self.authorized(fetch)


def atomic_json(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=True, separators=(",", ":")), encoding="ascii")
    temporary.replace(path)


def read_window(path, identity, start, end):
    with path.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("Checkpoint exceeds result limit")
    value = json.loads(raw)
    window = TranscriptWindow(identity, start, end, tuple(
        Cue(c["start_ms"], c["end_ms"], c["text"]) for c in value["cues"]))
    if value != window.to_json():
        raise ValueError("Checkpoint identity or coverage mismatch")
    return window.to_json()


def checkpoint_directory(root, identity, profile):
    key = hashlib.sha256(profile.encode("ascii")).hexdigest()[:16]
    return root / identity.cache_key() / key


def preview_alignment(library, profile, item_id, file_id, root):
    from transcriber.enrichment.epub_alignment import preview

    return preview_retained(library, profile, item_id, file_id, root, preview)


def preview_visual_timing(library, profile, item_id, file_id, root):
    from transcriber.enrichment.epub_timing import preview_timing

    return preview_retained(library, profile, item_id, file_id, root, preview_timing)


def prepare_enrichment(library, profile, item_id, file_id, root):
    from transcriber.enrichment.epub_enrichment import prepare_artifact
    from transcriber.enrichment.epub_timing import collect_timing

    result = preview_retained(library, profile, item_id, file_id, root, collect_timing)
    return prepare_artifact(root, result)


def preview_retained(library, profile, item_id, file_id, root, preview):
    from transcriber.enrichment.epub_alignment import AlignmentError

    identifier(item_id)
    identifier(file_id)
    source = library.source
    manifest = library.authorized(lambda token: source.manifest(item_id, token))
    identity, duration = manifest.identity, manifest.duration_ms
    if not 0 < duration <= MAX_BOOK_MS:
        raise AlignmentError("Audio duration exceeds preview limit")
    directory = checkpoint_directory(root, identity, profile)

    def windows():
        for start in range(0, duration, MAX_WINDOW_MS):
            try:
                yield read_window(directory / f"{start}.json", identity, start,
                                  min(start + MAX_WINDOW_MS, duration))
            except FileNotFoundError:
                raise AlignmentError("Complete local narration checkpoints are required; transcribe this revision first") from None
            except (ValueError, TypeError, KeyError, OSError, RecursionError):
                raise AlignmentError("Retained narration checkpoint is invalid") from None

    if not all((directory / f"{start}.json").is_file() for start in range(0, duration, MAX_WINDOW_MS)):
        raise AlignmentError("Complete local narration checkpoints are required; transcribe this revision first")
    result = library.inspect_companion(item_id, file_id, lambda stream: preview(stream, windows()))
    current = library.authorized(lambda token: source.manifest(item_id, token))
    if current.identity != identity or current.duration_ms != duration:
        raise AlignmentError("Audio revision changed during alignment preview")
    return {**result, "source_id": identity.source_id, "audio_revision": identity.audio_revision,
            "profile": profile, "duration_ms": duration}


class WorkbenchError(RuntimeError):
    pass


def require_ffmpeg():
    executable = shutil.which("ffmpeg")
    if executable is None:
        raise WorkbenchError("FFmpeg executable not found on PATH. Install FFmpeg or restore its bin directory, then restart the workbench.")
    return executable


def decode(path, start, end):
    expected = (end - start) * BYTES_PER_MS
    command = [require_ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
               "-protocol_whitelist", "file,pipe", "-format_whitelist", FORMATS, "-threads", "1",
               "-ss", f"{start / 1000:.3f}", "-i", str(path), "-t", f"{(end-start)/1000:.3f}",
               "-map", "0:a:0", "-vn", "-sn", "-dn", "-ac", "1", "-ar", "16000",
               "-c:a", "pcm_s16le", "-f", "s16le", "-fs", str(expected + 4096), "pipe:1"]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, check=True, timeout=120)
    except FileNotFoundError:
        raise WorkbenchError("FFmpeg executable disappeared or could not be launched. Check PATH.") from None
    except subprocess.CalledProcessError:
        raise WorkbenchError("FFmpeg could not decode the downloaded audio window.") from None
    except subprocess.TimeoutExpired:
        raise WorkbenchError("FFmpeg audio decoding timed out.") from None
    pcm = result.stdout
    if not pcm or len(pcm) % 2 or len(pcm) > expected + 4096 or len(pcm) < expected - min(expected // 10, 8000):
        raise WorkbenchError("FFmpeg returned incomplete or invalid decoded audio.")
    return pcm[:expected]


def process_book(library, server, engine, profile, item_id, root, report):
    source = library.source
    report("Checking FFmpeg", 0, 0)
    require_ffmpeg()
    report("Checking audio revision", 0, 0)
    manifest = library.authorized(lambda token: source.manifest(item_id, token))
    identity, duration = manifest.identity, manifest.duration_ms
    if not 0 < duration <= MAX_BOOK_MS:
        raise ValueError("Book exceeds import duration limit")
    directory = checkpoint_directory(root, identity, profile)
    directory.mkdir(parents=True, exist_ok=True)
    windows = []
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        files = {}
        for start in range(0, duration, MAX_WINDOW_MS):
            end = min(start + MAX_WINDOW_MS, duration)
            path = directory / f"{start}.json"
            if path.exists():
                value = read_window(path, identity, start, end)
            else:
                cues = []
                previous = start
                for track in manifest.tracks:
                    left = max(start, track.offset_ms, previous)
                    right = min(end, track.offset_ms + track.duration_ms)
                    if left >= right:
                        continue
                    if track.file_id not in files:
                        report("Downloading audio", start, duration)
                        if shutil.disk_usage(directory).free < track.size + 256 * 1024 * 1024:
                            raise RuntimeError("Insufficient temporary disk space")
                        destination = Path(scratch) / track.file_id
                        def download(token):
                            with destination.open("w+b") as target:
                                with source.materialize_track(identity, track.file_id, token, directory, target=target):
                                    pass
                        library.authorized(download)
                        files[track.file_id] = destination
                    report("Decoding audio", start, duration)
                    pcm = decode(files[track.file_id], left - track.offset_ms, right - track.offset_ms)
                    report("Loading model / transcribing on GPU", start, duration)
                    cues.extend(engine.transcribe(pcm, left, right))
                    previous = right
                value = TranscriptWindow(identity, start, end, tuple(cues)).to_json()
                if len(json.dumps(value, ensure_ascii=True).encode("ascii")) > 1024 * 1024:
                    raise ValueError("Window exceeds import limit")
                atomic_json(path, value)
            windows.append(value)
            report("Transcribing on GPU", end, duration)
            for track in manifest.tracks:
                if track.offset_ms + track.duration_ms <= end and track.file_id in files:
                    files.pop(track.file_id).unlink()
    report("Publishing to transcriber server", duration, duration)
    bundle = {"schema": BUNDLE_SCHEMA, "profile": profile, "source_id": identity.source_id,
              "item_id": identity.item_id, "audio_revision": identity.audio_revision,
              "duration_ms": duration, "windows": windows}
    def publish(token):
        current = source.manifest(item_id, token)
        if current.identity != identity or current.duration_ms != duration:
            raise ValueError("Audio revision changed; select the book again")
        return server.publish(token, bundle)
    result = library.authorized(publish)
    atomic_json(directory / "published.json", result)
    report("Imported", duration, duration)
