from contextlib import contextmanager
from dataclasses import dataclass, field
from http.client import HTTPException
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request

from .audiobookshelf import SourceError, valid_bearer
from .display_relay import DisplayError

AUDIO_GRANT_TTL = 60
AUDIO_CHUNK = 65536
MAX_AUDIO_BYTES = 2 * 1024 * 1024 * 1024
AUDIO_TYPES = {
    "audio/mpeg", "audio/mp3", "audio/mp4", "audio/x-m4a", "audio/x-m4b",
    "audio/aac", "audio/aacp", "audio/flac", "audio/x-flac", "audio/ogg",
    "audio/wav", "audio/x-wav", "application/octet-stream", "application/ogg",
    "video/mp4",
}


@dataclass
class AudioGrant:
    manifest: object
    token: str = field(repr=False)
    expires: float = 0


def byte_range(value, size):
    if type(size) is not int or not 0 < size <= MAX_AUDIO_BYTES:
        raise DisplayError(409, "display_audio_size")
    if value is None:
        return 0, size - 1, False
    match = re.fullmatch(r"bytes=([0-9]{0,12})-([0-9]{0,12})", value)
    if not match or not any(match.groups()):
        raise DisplayError(416, "display_audio_range")
    first, last = match.groups()
    if not first:
        count = int(last)
        if count == 0:
            raise DisplayError(416, "display_audio_range")
        return max(0, size - count), size - 1, True
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start > end or start >= size:
        raise DisplayError(416, "display_audio_range")
    return start, end, True


@contextmanager
def open_audio(source, manifest, token, index, range_value):
    if not valid_bearer(token):
        raise DisplayError(401, "display_audio_credential")
    current = source.manifest(manifest.identity.item_id, token)
    if current.identity != manifest.identity:
        raise DisplayError(409, "display_audio_revision")
    if type(index) is not int or not 0 <= index < len(current.tracks):
        raise DisplayError(404, "display_audio_not_found")
    track = current.tracks[index]
    start, end, partial = byte_range(range_value, track.size)
    headers = {"Authorization": "Bearer " + token, "Accept-Encoding": "identity"}
    if partial:
        headers["Range"] = f"bytes={start}-{end}"
    path = f"/api/items/{current.identity.item_id}/file/{track.file_id}"
    request = Request(source.config.base_url + path, headers=headers)
    try:
        with source.opener.open(request, timeout=source.timeout) as response:
            length = end - start + 1
            kind = response.headers.get_content_type()
            if (response.status != (206 if partial else 200)
                    or response.headers.get("Content-Encoding", "identity").lower() != "identity"
                    or response.headers.get_all("Content-Length") != [str(length)]
                    or kind not in AUDIO_TYPES
                    or (partial and response.headers.get_all("Content-Range") !=
                        [f"bytes {start}-{end}/{track.size}"])
                    or (not partial and response.headers.get("Content-Range") is not None)):
                raise DisplayError(502, "display_audio_invalid_source")
            yield response, kind, start, end, track.size, partial
    except HTTPError as error:
        status = error.code
        error.close()
        raise DisplayError(status if status in (401, 403, 404) else 502, "display_audio_source") from None
    except (OSError, URLError, HTTPException):
        raise DisplayError(502, "display_audio_unavailable") from None


def copy_audio(response, target, remaining, active):
    while remaining:
        if not active():
            raise DisplayError(409, "display_audio_expired")
        chunk = response.read1(min(AUDIO_CHUNK, remaining))
        if not chunk or len(chunk) > remaining:
            raise DisplayError(502, "display_audio_incomplete")
        if not active():
            raise DisplayError(409, "display_audio_expired")
        target.write(chunk)
        remaining -= len(chunk)
