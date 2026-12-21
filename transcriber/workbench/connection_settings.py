import json
import os
from pathlib import Path
import tempfile

from transcriber.audiobookshelf import SourceConfig


NAME = "audiobookshelf-connection.json"
MAX_BYTES = 8192


def checked_url(value):
    if not isinstance(value, str) or not 0 < len(value) <= 2048:
        raise ValueError("Enter an Audiobookshelf URL including http:// or https://.")
    try:
        return SourceConfig("local", value).base_url
    except ValueError:
        raise ValueError("Enter a valid Audiobookshelf URL including http:// or https:// and port if needed.") from None


def load_url(root):
    path = Path(root) / NAME
    if path.is_symlink():
        raise ValueError("Linked connection settings are unsupported.")
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    if not 0 < len(raw) <= MAX_BYTES:
        raise ValueError("Invalid saved connection settings.")
    value = json.loads(raw)
    if not isinstance(value, dict) or set(value) != {"abs_url"}:
        raise ValueError("Invalid saved connection settings.")
    return checked_url(value["abs_url"])


def save_url(root, url):
    root = Path(root)
    url = checked_url(url)
    root.mkdir(parents=True, exist_ok=True)
    path = root / NAME
    if path.is_symlink():
        raise ValueError("Linked connection settings are unsupported.")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps({"abs_url": url}, ensure_ascii=True).encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
