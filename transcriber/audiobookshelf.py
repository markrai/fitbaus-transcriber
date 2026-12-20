from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import errno
import hashlib
from http.client import HTTPException
import json
import math
import re
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .contract import AudioIdentity, MAX_TIME_MS

MAX_METADATA_BYTES = 4 * 1024 * 1024
MAX_EPUB_BYTES = 64 * 1024 * 1024
MAX_TRACK_BYTES = 512 * 1024 * 1024
MAX_TRACKS = 1000
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


class SourceError(Exception):
    def __init__(self, code):
        self.code = code
        self.local_network = False
        super().__init__(code)


def unreachable(code, error):
    """Mark a macOS "no route" failure, which is also how Local Network privacy refuses a connection."""
    failure = SourceError(code)
    reason = getattr(error, "reason", error)
    failure.local_network = (sys.platform == "darwin" and isinstance(reason, OSError)
                             and reason.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH))
    return failure


def identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("Invalid source or item identifier")
    return value


def valid_bearer(token):
    return isinstance(token, str) and 1 <= len(token) <= 8192 and all(
        33 <= ord(c) <= 126 for c in token
    )


@dataclass(frozen=True)
class SourceConfig:
    source_id: str
    base_url: str

    def __post_init__(self):
        identifier(self.source_id)
        url = urlsplit(self.base_url)
        if (
            url.scheme not in ("http", "https") or not url.hostname
            or url.username is not None or url.password is not None
            or url.query or url.fragment or url.path.rstrip("/") not in ("", "/audiobookshelf")
            or any(c.isspace() or ord(c) < 32 or c == "\\" for c in self.base_url)
            or (url.port is not None and not 1 <= url.port <= 65535)
        ):
            raise ValueError("Invalid Audiobookshelf source URL")
        object.__setattr__(self, "base_url", urlunsplit(
            (url.scheme, url.netloc, url.path.rstrip("/"), "", "")
        ))


@dataclass(frozen=True)
class Track:
    file_id: str
    offset_ms: int
    duration_ms: int
    size: int
    mtime_us: int
    ctime_us: int

    def revision_row(self):
        return [self.file_id, self.offset_ms, self.duration_ms, self.size, self.mtime_us, self.ctime_us]


@dataclass(frozen=True)
class Manifest:
    identity: AudioIdentity
    tracks: tuple[Track, ...]
    declared_english: bool = False

    @property
    def duration_ms(self):
        last = self.tracks[-1]
        return last.offset_ms + last.duration_ms

    def to_json(self):
        return {
            "source_id": self.identity.source_id,
            "item_id": self.identity.item_id,
            "audio_revision": self.identity.audio_revision,
            "duration_ms": self.duration_ms,
            "tracks": [
                {"file_id": t.file_id, "offset_ms": t.offset_ms, "duration_ms": t.duration_ms, "size": t.size}
                for t in self.tracks
            ],
        }


def _integer(value, minimum=0):
    if type(value) is not int or not minimum <= value <= 2**53 - 1:
        raise ValueError("Invalid audio file metadata")
    return value


def _file_time(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 2**53 / 1000:
        raise ValueError("Invalid audio file timestamp")
    return math.floor(value * 1000 + 0.5)


def _milliseconds(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= MAX_TIME_MS / 1000:
        raise ValueError("Invalid audio timing")
    return math.floor(value * 1000 + 0.5)


def parse_manifest(config, item_id, payload):
    identifier(item_id)
    if payload.get("id") != item_id or payload.get("mediaType") != "book" or payload.get("isMissing") or payload.get("isInvalid"):
        raise ValueError("Unavailable audiobook")
    rows = payload["media"]["tracks"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_TRACKS:
        raise ValueError("Invalid audiobook tracks")
    tracks = []
    seen = set()
    end = 0
    for row in rows:
        file_id = identifier(row["ino"])
        if file_id in seen or row.get("exclude") or row.get("error"):
            raise ValueError("Invalid or duplicated audio track")
        seen.add(file_id)
        if row.get("contentUrl") != f"/api/items/{item_id}/file/{file_id}":
            raise ValueError("Unexpected audiobook file endpoint")
        offset = _milliseconds(row["startOffset"])
        duration = _milliseconds(row["duration"])
        if (not tracks and offset != 0) or abs(offset - end) > 1 or duration <= 0 or offset + duration > MAX_TIME_MS:
            raise ValueError("Invalid audio timeline")
        metadata = row["metadata"]
        track = Track(file_id, offset, duration, _integer(metadata["size"], 1),
                      _file_time(metadata["mtimeMs"]), _file_time(metadata["ctimeMs"]))
        tracks.append(track)
        end = offset + duration
    encoded = json.dumps(
        ["abs-manifest-v1", [track.revision_row() for track in tracks]],
        separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    identity = AudioIdentity(config.source_id, item_id, hashlib.sha256(encoded).hexdigest())
    metadata = payload["media"].get("metadata")
    language = metadata.get("language") if isinstance(metadata, dict) else None
    declared_english = isinstance(language, str) and language.strip().casefold() in {"en", "eng", "english"}
    return Manifest(identity, tuple(tracks), declared_english)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Audiobookshelf:
    def __init__(self, config, timeout=10, max_track_bytes=MAX_TRACK_BYTES, transfer_seconds=300):
        self.config = config
        self.timeout = timeout
        self.max_track_bytes = max_track_bytes
        self.transfer_seconds = transfer_seconds
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    @contextmanager
    def _get(self, path, token):
        if not valid_bearer(token):
            raise SourceError("unauthorized")
        request = Request(self.config.base_url + path, headers={
            "Authorization": "Bearer " + token,
            "Accept-Encoding": "identity",
        })
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                if response.status != 200 or response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise SourceError("invalid_response")
                yield response
        except HTTPError as error:
            status = error.code
            error.close()
            raise SourceError({401: "unauthorized", 403: "forbidden", 404: "not_found"}.get(status, "upstream_error")) from None
        except (OSError, URLError, HTTPException) as error:
            raise unreachable("upstream_unavailable", error) from None

    def _chunks(self, response, limit, deadline):
        total = 0
        while True:
            if time.monotonic() >= deadline:
                raise SourceError("transfer_timeout")
            chunk = response.read1(min(65536, limit - total + 1))
            if not chunk:
                return
            total += len(chunk)
            if total > limit:
                raise SourceError("size_limit")
            yield chunk

    def login(self, username, password):
        return self.login_session(username, password, renewable=False)[0]

    def login_session(self, username, password, renewable=True):
        if not isinstance(username, str) or not username.strip() or len(username) > 256:
            raise ValueError("Invalid Audiobookshelf username")
        if not isinstance(password, str) or len(password) > 4096:
            raise ValueError("Invalid Audiobookshelf password")
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "Accept-Encoding": "identity"}
        if renewable:
            headers["x-return-tokens"] = "true"
        request = Request(self.config.base_url + "/login",
                          data=json.dumps({"username": username, "password": password}).encode("utf-8"),
                          headers=headers, method="POST")
        return self._session_response(request, renewable)

    def refresh_session(self, refresh):
        if not valid_bearer(refresh):
            raise SourceError("login_rejected")
        request = Request(self.config.base_url + "/auth/refresh", data=b"", method="POST",
                          headers={"x-refresh-token": refresh, "Accept": "application/json",
                                   "Accept-Encoding": "identity"})
        access, replacement = self._session_response(request, True)
        if replacement is None:
            raise SourceError("invalid_login_response")
        return access, replacement

    def logout_session(self, refresh):
        if not valid_bearer(refresh):
            raise SourceError("logout_unconfirmed")
        request = Request(self.config.base_url + "/logout", data=b"", method="POST",
                          headers={"x-refresh-token": refresh, "Accept": "application/json",
                                   "Accept-Encoding": "identity"})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                if (response.status != 200 or response.headers.get_content_type() != "application/json"
                        or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                    raise SourceError("logout_unconfirmed")
                value = json.loads(b"".join(self._chunks(response, 16384, time.monotonic() + 15)))
                if not isinstance(value, dict) or "redirect_url" not in value:
                    raise SourceError("logout_unconfirmed")
        except HTTPError as error:
            error.close()
            raise SourceError("logout_unconfirmed") from None
        except (OSError, URLError, HTTPException, ValueError, TypeError, RecursionError):
            raise SourceError("logout_unconfirmed") from None

    def _session_response(self, request, renewable):
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                if response.status != 200 or response.headers.get_content_type() != "application/json" or (
                        response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                    raise SourceError("invalid_login_response")
                data = b"".join(self._chunks(response, MAX_METADATA_BYTES, time.monotonic() + 30))
            user = json.loads(data)["user"]
            token = user.get("accessToken", user.get("token"))
            if not valid_bearer(token):
                raise SourceError("invalid_login_response")
            refresh = user.get("refreshToken") if renewable else None
            if refresh is not None and not valid_bearer(refresh):
                raise SourceError("invalid_login_response")
            return token, refresh
        except HTTPError as error:
            status = error.code
            error.close()
            raise SourceError("login_rejected" if status in (400, 401, 403) else "login_unavailable") from None
        except (OSError, URLError, HTTPException) as error:
            raise unreachable("login_unavailable", error) from None
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise SourceError("invalid_login_response") from None

    def check_access(self, token):
        with self._get("/api/libraries", token) as response:
            if response.headers.get_content_type() != "application/json":
                raise SourceError("invalid_response")
            data = b"".join(self._chunks(response, MAX_METADATA_BYTES, time.monotonic() + 30))
        try:
            libraries = json.loads(data)["libraries"]
            if not isinstance(libraries, list) or any(not isinstance(row, dict) for row in libraries):
                raise ValueError
            return sum(row.get("mediaType") == "book" for row in libraries)
        except (ValueError, TypeError, KeyError, RecursionError):
            raise SourceError("invalid_response") from None

    def manifest(self, item_id, token):
        identifier(item_id)
        with self._get(f"/api/items/{item_id}?expanded=1", token) as response:
            if response.headers.get_content_type() != "application/json":
                raise SourceError("invalid_response")
            data = b"".join(self._chunks(response, MAX_METADATA_BYTES, time.monotonic() + 30))
        try:
            return parse_manifest(self.config, item_id, json.loads(data))
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            raise SourceError("invalid_manifest") from None

    def epub_metadata(self, item_id, file_id, token):
        identifier(item_id)
        identifier(file_id)
        with self._get(f"/api/items/{item_id}?expanded=1", token) as response:
            if response.headers.get_content_type() != "application/json":
                raise SourceError("invalid_response")
            raw = b"".join(self._chunks(response, MAX_METADATA_BYTES, time.monotonic() + 30))
        try:
            item = json.loads(raw)
            if (item["id"] != item_id or item["mediaType"] != "book"
                    or item.get("isMissing") or item.get("isInvalid")):
                raise ValueError()
            rows = item["libraryFiles"]
            if not isinstance(rows, list) or len(rows) > 4096:
                raise ValueError()
            matches = [row for row in rows if row.get("ino") == file_id]
            if len(matches) > 1:
                raise ValueError()
            primary = item["media"].get("ebookFile")
            is_primary = primary is not None and primary.get("ino") == file_id
            if is_primary:
                matches.append(primary)
            if not matches:
                raise SourceError("not_found")
            metadata = []
            for row in matches:
                meta = row["metadata"]
                filename, ext = meta["filename"], meta["ext"]
                if (not isinstance(filename, str) or not filename.lower().endswith(".epub")
                        or not 1 <= len(filename) <= 255
                        or any(ord(c) < 32 or c in "/\\" for c in filename)
                        or not isinstance(ext, str) or ext.lower().removeprefix(".") != "epub"
                        or row.get("fileType") not in (None, "ebook", "unknown", "text")
                        or (is_primary and row.get("isSupplementary") is True)):
                    raise ValueError()
                metadata.append((filename, _integer(meta["size"], 1), _file_time(meta["mtimeMs"])))
            if len(set(metadata)) != 1:
                raise ValueError()
            return metadata[0]
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            raise SourceError("invalid_companion") from None

    def verify_epub(self, item_id, file_id, expected_digest, token):
        before = self.epub_metadata(item_id, file_id, token)
        size = before[1]
        if size > MAX_EPUB_BYTES:
            raise SourceError("size_limit")
        digest = hashlib.sha256()
        received = 0
        with self._get(f"/api/items/{item_id}/file/{file_id}", token) as response:
            length = response.headers.get("Content-Length")
            if length is not None and length != str(size):
                raise SourceError("stale_revision")
            for chunk in self._chunks(response, size, time.monotonic() + 120):
                received += len(chunk)
                digest.update(chunk)
        if (received != size or digest.hexdigest() != expected_digest
                or self.epub_metadata(item_id, file_id, token) != before):
            raise SourceError("stale_revision")
        return before

    @contextmanager
    def materialize_track(self, identity, file_id, token, directory, *, target=None):
        if identity.source_id != self.config.source_id:
            raise SourceError("not_found")
        current = self.manifest(identity.item_id, token)
        if current.identity != identity:
            raise SourceError("stale_revision")
        track = next((t for t in current.tracks if t.file_id == file_id), None)
        if track is None:
            raise SourceError("not_found")
        if track.size > self.max_track_bytes:
            raise SourceError("size_limit")
        with (tempfile.TemporaryFile(dir=directory) if target is None else nullcontext(target)) as target:
            target.seek(0)
            target.truncate(0)
            path = f"/api/items/{identity.item_id}/file/{track.file_id}"
            with self._get(path, token) as response:
                length = response.headers.get("Content-Length")
                if length is not None and length != str(track.size):
                    raise SourceError("stale_revision")
                for chunk in self._chunks(response, track.size, time.monotonic() + self.transfer_seconds):
                    target.write(chunk)
            target.flush()
            if target.tell() != track.size:
                raise SourceError("incomplete_audio")
            if self.manifest(identity.item_id, token).identity != identity:
                raise SourceError("stale_revision")
            target.seek(0)
            yield target
