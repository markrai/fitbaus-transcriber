from dataclasses import dataclass, field
import ipaddress
import re
from urllib.parse import urlsplit


@dataclass(frozen=True)
class HostedConfig:
    origin: str
    host: str
    peer: str
    token: str = field(repr=False)
    secure: bool = True
    direct_publication: bool = False

    @classmethod
    def from_env(cls, env, source, operator_token):
        origin = env.get("TRANSCRIBER_WORKBENCH_ORIGIN", "")
        token = env.get("TRANSCRIBER_WORKBENCH_TOKEN", "")
        peer = env.get("TRANSCRIBER_WORKBENCH_PEER", "")
        allow_http = env.get("TRANSCRIBER_WORKBENCH_ALLOW_HTTP_SOURCE", "false")
        direct = env.get("TRANSCRIBER_WORKBENCH_DIRECT_PUBLICATION", "false")
        if direct not in ("true", "false"):
            raise ValueError("Invalid direct publication setting")
        if not origin and not token and not peer and allow_http == "false" and direct == "false":
            return None
        if source is None or not origin or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
            raise ValueError("Configure Workbench origin, separate random token and Audiobookshelf source")
        if token == operator_token:
            raise ValueError("Workbench token must differ from the API operator token")
        if allow_http not in ("true", "false"):
            raise ValueError("Invalid Workbench HTTP source setting")
        if source.base_url.startswith("http://") and allow_http != "true":
            raise ValueError("Workbench requires HTTPS Audiobookshelf or explicit trusted HTTP source opt-in")
        url = urlsplit(origin)
        if (url.scheme not in ("http", "https") or not url.hostname
                or url.username is not None or url.password is not None
                or url.path or url.query or url.fragment
                or not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", url.netloc)
                or (url.port is not None and not 1 <= url.port <= 65535)
                or origin != url.scheme + "://" + url.netloc):
            raise ValueError("Invalid Workbench origin; use an exact scheme and host, without a path")
        hostname = url.hostname
        authority = f"[{hostname}]" if ":" in hostname else hostname
        if url.port is not None and url.port != (443 if url.scheme == "https" else 80):
            authority += f":{url.port}"
        if url.netloc != authority:
            raise ValueError("Use the canonical browser origin without a default port")
        if url.scheme == "http" and hostname not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("Non-loopback Workbench access requires HTTPS")
        address = ipaddress.ip_address(peer or "127.0.0.1")
        if address.is_unspecified or address.is_multicast:
            raise ValueError("Configure a single trusted Workbench peer address")
        return cls(origin, url.netloc, str(address), token, url.scheme == "https", direct == "true")
