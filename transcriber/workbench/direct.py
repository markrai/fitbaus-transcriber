import hashlib
import http.client
import json
import re
from urllib.parse import urlsplit

from transcriber.audiobookshelf import identifier, valid_bearer
from transcriber.backends.cuda import PROFILE_PREFIX
from .coordinator import MAX_BUNDLE, TranscriberServer, WorkbenchError


class DirectTranscriberServer(TranscriberServer):
    def __init__(self, origin, operator_token):
        if not isinstance(operator_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", operator_token):
            raise ValueError("Invalid server operator token")
        url = urlsplit(origin)
        if (url.scheme not in ("http", "https") or not url.hostname
                or url.username is not None or url.password is not None
                or url.path or url.query or url.fragment
                or not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", url.netloc)
                or (url.port is not None and not 1 <= url.port <= 65535)
                or origin != url.scheme + "://" + url.netloc):
            raise ValueError("Use an exact server origin without a path")
        if url.scheme == "http" and url.hostname not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("Direct publication requires HTTPS or a loopback tunnel")
        self.url = url
        self.operator_token = operator_token

    def request(self, route, payload=None, token=None, timeout=300):
        headers = {"Authorization": "Bearer " + self.operator_token, "Host": self.url.netloc}
        if payload is not None:
            if not valid_bearer(token) or not 0 < len(payload) <= MAX_BUNDLE:
                raise ValueError("Invalid publication input")
            headers.update({"Content-Type": "application/octet-stream",
                            "X-Audiobookshelf-Token": token,
                            "X-FitBaus-Payload-SHA256": hashlib.sha256(payload).hexdigest()})
        connection_type = http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
        connection = connection_type(self.url.hostname, self.url.port, timeout=timeout)
        try:
            connection.request("GET" if payload is None else "POST",
                               "/workbench/api/publish/" + route, payload, headers)
            response = connection.getresponse()
            raw = response.read(16385)
            if len(raw) > 16384:
                raise ValueError("Invalid publication acknowledgement")
            if response.status != 200:
                code = ""
                try:
                    code = json.loads(raw).get("error", "")
                except (ValueError, AttributeError):
                    pass
                if code == "publication_conflict":
                    raise WorkbenchError("Publication conflicts with retained data; use the explicit legacy operator workflow if replacement is intended")
                raise WorkbenchError("Direct publication rejected (HTTP " + str(response.status) + ")")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError("Invalid publication acknowledgement")
            return result
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise WorkbenchError("Direct publication failed; check server, transport and credentials, then retry") from error
        finally:
            connection.close()

    def configuration(self):
        value = self.request("configuration", timeout=15)
        identifier(value["source_id"])
        if not re.fullmatch(re.escape(PROFILE_PREFIX) + r"(auto|[a-z]{2})", value["profile"]):
            raise ValueError("Incompatible transcriber server heavy profile")
        return value

    def call(self, command, data=None, timeout=180):
        if command == "python -m transcriber import-heavy --token-stdin":
            route = "transcript"
        else:
            match = re.fullmatch(r"python -m transcriber stage-(visuals|notation) --token-stdin --candidate-id ([0-9a-f]{64})", command)
            if not match:
                raise ValueError("Unsupported direct operation")
            route = match.group(1)
        if not isinstance(data, bytes):
            raise ValueError("Missing publication payload")
        credential, separator, raw = data.partition(b"\n")
        if not separator:
            raise ValueError("Missing source credential")
        if route != "transcript" and hashlib.sha256(raw).hexdigest() != match.group(2):
            raise ValueError("Candidate digest mismatch")
        return self.request(route, raw, credential.decode("ascii"), timeout)
