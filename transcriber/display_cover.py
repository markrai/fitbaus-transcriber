from http.client import HTTPException
import struct
from urllib.error import HTTPError, URLError
from urllib.request import Request

from .audiobookshelf import identifier, valid_bearer
from .display_relay import DisplayError

MAX_COVER_BYTES = 256 * 1024
MAX_DIMENSION = 1024


def dimensions(data, kind):
    if kind == "image/png" and data[:16] == b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" and len(data) >= 33:
        return struct.unpack(">II", data[16:24])
    if kind == "image/jpeg" and data[:2] == b"\xff\xd8":
        pos = 2
        while pos < len(data):
            if data[pos] != 255:
                break
            while pos < len(data) and data[pos] == 255:
                pos += 1
            if pos + 3 > len(data):
                break
            marker = data[pos]
            pos += 1
            if marker in (0, 0xd9, 0xda):
                break
            length = int.from_bytes(data[pos:pos + 2], "big")
            if length < 2 or pos + length > len(data):
                break
            if marker in (0xc0, 0xc1, 0xc2) and length >= 8:
                height, width = struct.unpack(">HH", data[pos + 3:pos + 7])
                return width, height
            pos += length
    raise DisplayError(502, "display_cover_invalid")


def fetch_cover(source, manifest, token):
    if not valid_bearer(token):
        raise DisplayError(401, "display_unauthorized")
    item = identifier(manifest.identity.item_id)
    request = Request(source.config.base_url + f"/api/items/{item}/cover?width=256",
                      headers={"Authorization": "Bearer " + token,
                               "Accept": "image/jpeg, image/png", "Accept-Encoding": "identity"})
    try:
        with source.opener.open(request, timeout=min(source.timeout, 3)) as response:
            kind = response.headers.get_content_type()
            if (response.status != 200 or kind not in ("image/jpeg", "image/png")
                    or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                raise DisplayError(502, "display_cover_invalid")
            lengths = response.headers.get_all("Content-Length") or []
            if len(lengths) > 1 or (lengths and (not lengths[0].isdigit() or
                    len(lengths[0]) > 6 or not 0 < int(lengths[0]) <= MAX_COVER_BYTES)):
                raise DisplayError(502, "display_cover_invalid")
            data = response.read(MAX_COVER_BYTES + 1)
            if not data or len(data) > MAX_COVER_BYTES or (lengths and len(data) != int(lengths[0])):
                raise DisplayError(502, "display_cover_invalid")
            width, height = dimensions(data, kind)
            if not 0 < width <= MAX_DIMENSION or not 0 < height <= MAX_DIMENSION:
                raise DisplayError(502, "display_cover_invalid")
            return kind, data
    except HTTPError as error:
        status = error.code
        error.close()
        raise DisplayError(status if status in (401, 403, 404) else 502, "display_cover_unavailable") from None
    except (OSError, URLError, HTTPException):
        raise DisplayError(502, "display_cover_unavailable") from None
