import hashlib
import json
import sqlite3
import re
import threading
import time

from transcriber.audiobookshelf import SourceError, valid_bearer
from transcriber.background import heavy_profile
from transcriber.heavy_import import import_heavy, MAX_BUNDLE_BYTES
from transcriber.jobs import QueueError
from transcriber.notation_delivery import import_notation
from transcriber.visual_delivery import DeliveryError, import_delivery, MAX_CANDIDATE_BYTES


ROOT = "/workbench/api/publish/"
ROUTES = {"configuration", "transcript", "visuals", "notation", "narrator-source"}
DIGEST = re.compile(r"[0-9a-f]{64}")
QUEUE_ERRORS = {
    "publication_conflict": 409, "background_full": 429, "background_storage_full": 409,
    "background_storage_error": 503, "visual_storage_full": 409, "notation_storage_full": 409,
    "result_limit": 400,
}


class Publication:
    def __init__(self):
        self.slot = threading.BoundedSemaphore(1)

    @staticmethod
    def read_payload(handler, limit):
        lengths = handler.headers.get_all("Content-Length") or []
        types = handler.headers.get_all("Content-Type") or []
        hashes = handler.headers.get_all("X-FitBaus-Payload-SHA256") or []
        if (handler.headers.get_all("Transfer-Encoding") or handler.headers.get_all("Content-Encoding")
                or types != ["application/octet-stream"] or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,8}", lengths[0])
                or len(hashes) != 1 or not DIGEST.fullmatch(hashes[0])):
            raise ValueError("Invalid transfer headers")
        length = int(lengths[0])
        if not 0 < length <= limit:
            raise ValueError("Invalid transfer length")
        deadline = time.monotonic() + 60
        raw = bytearray()
        digest = hashlib.sha256()
        while len(raw) < length:
            if time.monotonic() >= deadline:
                raise TimeoutError
            chunk = handler.rfile.read1(min(65536, length - len(raw)))
            if not chunk:
                raise ValueError("Incomplete transfer")
            raw.extend(chunk)
            digest.update(chunk)
        if time.monotonic() >= deadline:
            raise TimeoutError
        if digest.hexdigest() != hashes[0]:
            raise ValueError("Transfer digest mismatch")
        return bytes(raw), hashes[0]

    def handle(self, hosted, handler, method):
        route = handler.path.removeprefix(ROOT)
        if route not in ROUTES or method != ("GET" if route == "configuration" else "POST"):
            return hosted._error(handler, 404, "Not available in hosted Workbench")
        if (handler.headers.get_all("Origin") or handler.headers.get_all("Cookie")
                or handler.headers.get_all("Sec-Fetch-Site") or not handler._operator_authorized()):
            return hosted._error(handler, 401, "Operator credential required")
        service = handler.server
        if service.background is None or service.dispatcher is None:
            return hosted._error(handler, 503, "worker_unavailable")
        if route == "configuration":
            return hosted._json(handler, 200, {"source_id": service.config.source.source_id,
                                              "profile": heavy_profile(service.config.engine)})
        tokens = handler.headers.get_all("X-Audiobookshelf-Token") or []
        if len(tokens) != 1 or not valid_bearer(tokens[0]):
            return hosted._error(handler, 401, "source_credential_required")
        if not self.slot.acquire(blocking=False):
            return hosted._error(handler, 429, "publication_busy")
        try:
            if route == "narrator-source":
                from transcriber.narrator_source_store import MAX_BUNDLE_BYTES as MAX_SOURCE_BUNDLE
                from transcriber.narrator_source_publication import register
                raw, _ = self.read_payload(handler, MAX_SOURCE_BUNDLE)
                binding_id = json.loads(raw)["binding"]["binding_sha256"]
                result = register(service.config.data_dir, service.source, tokens[0], raw, binding_id)
                return hosted._json(handler, 200, result)
            raw, candidate_id = self.read_payload(handler, MAX_BUNDLE_BYTES if route == "transcript"
                                                   else MAX_CANDIDATE_BYTES)
            store = service.background.store
            config = service.config.engine
            if route == "transcript":
                result = import_heavy(store, service.source, config, tokens[0],
                                      raw.decode("ascii"), preserve_existing=True)
                service.dispatcher.wake()
            else:
                importer = import_delivery if route == "visuals" else import_notation
                result = importer(store, service.source, config, tokens[0], raw, candidate_id,
                                  preserve_existing=True)
            return hosted._json(handler, 200, result)
        except TimeoutError:
            return hosted._error(handler, 408, "request_timeout")
        except SourceError as error:
            statuses = {"unauthorized": 401, "forbidden": 403, "not_found": 404, "stale_revision": 409}
            return hosted._error(handler, statuses.get(error.code, 502), error.code
                                 if error.code in statuses else "source_unavailable")
        except QueueError as error:
            code = str(error)
            return hosted._error(handler, QUEUE_ERRORS.get(code, 503),
                                 code if code in QUEUE_ERRORS else "publication_unavailable")
        except (DeliveryError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            return hosted._error(handler, 400, "invalid_publication")
        except (OSError, sqlite3.Error):
            return hosted._error(handler, 503, "publication_unavailable")
        finally:
            self.slot.release()
