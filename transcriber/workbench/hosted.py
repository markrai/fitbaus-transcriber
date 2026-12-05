from collections import deque
from dataclasses import dataclass, field
import hmac
import ipaddress
import json
from pathlib import Path
import re
import secrets
import threading
import time

from transcriber.audiobookshelf import SourceError
from transcriber.enrichment.companions import CompanionError
from transcriber.jobs import QueueError
from .execution import describe_book, change_book
from .publication import Publication, ROOT as PUBLICATION_ROOT
from .coordinator import Library


ROOT = "/workbench"
COOKIE = "fitbaus_workbench"
SESSION_SECONDS = 3600
LOGIN_LIMIT = 5
LOGIN_WINDOW = 60
WEB = Path(__file__).resolve().parent / "web"
ITEM_ROUTE = re.compile(r"/workbench/api/(cover|companions|jobs)/([A-Za-z0-9_-]{1,128})")
ASSETS = {
    ROOT + "/login": ("login.html", "text/html; charset=utf-8"),
    ROOT + "/login.js": ("login.js", "text/javascript; charset=utf-8"),
    ROOT + "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    ROOT + "/style.css": ("style.css", "text/css; charset=utf-8"),
}


@dataclass(eq=False)
class Session:
    token: str = field(repr=False)
    library: Library = field(repr=False)
    expires: float
    catalog: frozenset = field(default_factory=frozenset)


class HostedWorkbench:
    def __init__(self, config, source):
        if source is None:
            raise ValueError("Workbench requires a configured source")
        self.config = config
        self.source = source
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(2)
        self.publication = Publication()
        self.attempts = deque()
        self.session = None
        self.assets = {route: (kind, (WEB / name).read_bytes())
                       for route, (name, kind) in ASSETS.items()}
        self.index = (WEB / "index.html").read_bytes().replace(b"<body>", b'<body class="hosted">', 1)

    def _send(self, handler, status, body=b"", kind="application/json; charset=utf-8", headers=()):
        handler.send_response(status)
        handler.send_header("Content-Type", kind)
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Referrer-Policy", "no-referrer")
        handler.send_header("Cross-Origin-Resource-Policy", "same-origin")
        handler.send_header("Content-Security-Policy",
                            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        handler.send_header("Connection", "close")
        for key, value in headers:
            handler.send_header(key, value)
        handler.end_headers()
        handler.close_connection = True
        handler.wfile.write(body)

    def _json(self, handler, status, value, headers=()):
        return self._send(handler, status, json.dumps(value, ensure_ascii=True).encode("ascii"), headers=headers)

    def _error(self, handler, status, message):
        return self._json(handler, status, {"error": message})

    def _redirect(self, handler, path):
        return self._send(handler, 303, headers=(("Location", path),))

    def _cookie(self, token="", expires=0):
        secure = "; Secure" if self.config.secure else ""
        return (f"{COOKIE}={token}; Path={ROOT}/; Max-Age={expires}; "
                f"HttpOnly; SameSite=Strict{secure}")

    def _active(self):
        if self.session is not None and time.monotonic() >= self.session.expires:
            self.session = None
        return self.session

    def _session(self, handler):
        values = handler.headers.get_all("Cookie") or []
        if len(values) != 1:
            return None
        tokens = []
        for part in values[0].split(";"):
            key, sep, value = part.strip().partition("=")
            if key == COOKIE and sep:
                tokens.append(value)
        if len(tokens) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{43}", tokens[0]):
            return None
        with self.lock:
            session = self._active()
            if session is not None and hmac.compare_digest(session.token, tokens[0]):
                return session
        return None

    def _current(self, session):
        with self.lock:
            return self._active() is session

    def _login(self, handler):
        body = handler._body()
        if (not isinstance(body, dict) or set(body) != {"token", "username", "password"}
                or not all(isinstance(body[key], str) for key in body)
                or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", body["token"])
                or not 1 <= len(body["username"].strip()) <= 256
                or not 1 <= len(body["password"]) <= 2048):
            return self._error(handler, 400, "Invalid login request")
        now = time.monotonic()
        with self.lock:
            while self.attempts and self.attempts[0] <= now - LOGIN_WINDOW:
                self.attempts.popleft()
            limited = len(self.attempts) >= LOGIN_LIMIT
            if not limited:
                self.attempts.append(now)
        if limited:
            return self._error(handler, 429, "Too many login attempts; retry later")
        if not hmac.compare_digest(body["token"], self.config.token):
            return self._error(handler, 401, "Login failed")
        try:
            library = Library.login(self.source.base_url, self.source.source_id,
                                    body["username"], body["password"])
            library.authorized(library.source.check_access)
        except (SourceError, ValueError, OSError):
            return self._error(handler, 401, "Login failed; check Workbench and Audiobookshelf credentials")
        session = Session(secrets.token_urlsafe(32), library, time.monotonic() + SESSION_SECONDS)
        with self.lock:
            self.session = session
        return self._json(handler, 200, {"authenticated": True},
                          (("Set-Cookie", self._cookie(session.token, SESSION_SECONDS)),))

    def _logout(self, handler, session):
        if handler._body() != {}:
            return self._error(handler, 400, "Invalid logout request")
        with self.lock:
            if self._active() is session:
                self.session = None
        return self._json(handler, 200, {"authenticated": False},
                          (("Set-Cookie", self._cookie()),))

    def handle(self, handler, method):
        try:
            peer = str(ipaddress.ip_address(handler.client_address[0]))
        except ValueError:
            return self._error(handler, 403, "Request rejected")
        if peer != self.config.peer or handler.headers.get_all("Host") != [self.config.host]:
            return self._error(handler, 403, "Request rejected")
        if handler.path.startswith(PUBLICATION_ROOT):
            if not self.config.direct_publication:
                return self._error(handler, 404, "Direct publication is disabled")
            return self.publication.handle(self, handler, method)
        if method == "POST" and (handler.headers.get_all("Origin") != [self.config.origin]
                or len(handler.headers.get_all("Content-Type") or []) != 1
                or handler.headers.get_content_type() != "application/json"):
            return self._error(handler, 403, "Request rejected")
        if method not in ("GET", "POST"):
            return self._error(handler, 405, "Method not allowed")
        path = handler.path
        if method == "GET":
            if path == ROOT:
                return self._redirect(handler, ROOT + "/")
            if path in self.assets:
                kind, raw = self.assets[path]
                return self._send(handler, 200, raw, kind)
        if not self.slots.acquire(blocking=False):
            return self._error(handler, 429, "Workbench is busy; retry")
        try:
            if method == "POST" and path == ROOT + "/login":
                return self._login(handler)
            session = self._session(handler)
            if session is None:
                if method == "GET" and path == ROOT + "/":
                    return self._redirect(handler, ROOT + "/login")
                return self._error(handler, 401, "Workbench login required")
            if method == "POST" and path == ROOT + "/logout":
                return self._logout(handler, session)
            match = ITEM_ROUTE.fullmatch(path)
            if match and match.group(1) == "jobs":
                item = match.group(2)
                with self.lock:
                    allowed = self._active() is session and item in session.catalog
                if not allowed:
                    return self._error(handler, 404, "Book not in current catalog")
                background = handler.server.background
                if background is None or handler.server.dispatcher is None:
                    return self._error(handler, 503, "worker_unavailable")
                guard = lambda: self._current(session)
                if method == "POST":
                    body = handler._body()
                    result = session.library.authorized(lambda token: change_book(
                        background, self.source.source_id, item, token, body, guard))
                    handler.server.dispatcher.wake()
                else:
                    result = session.library.authorized(lambda token: describe_book(
                        background, self.source.source_id, item, token))
                if not guard():
                    return self._error(handler, 401, "Workbench login required")
                return self._json(handler, 200, result)
            if method != "GET":
                return self._error(handler, 404, "Not available in hosted Workbench")
            if path == ROOT + "/":
                return self._send(handler, 200, self.index, "text/html; charset=utf-8")
            if path == ROOT + "/api/books":
                books = session.library.books(max_pages=100, max_books=10000,
                                              deadline=time.monotonic() + 45)
                with self.lock:
                    current = self._active() is session
                    if current:
                        session.catalog = frozenset(book["id"] for book in books)
                if not current:
                    return self._error(handler, 401, "Workbench login required")
                return self._json(handler, 200, books)
            match = ITEM_ROUTE.fullmatch(path)
            if match:
                kind, item = match.groups()
                with self.lock:
                    allowed = self._active() is session and item in session.catalog
                if not allowed:
                    return self._error(handler, 404, "Book not in current catalog")
                if kind == "cover":
                    media_type, raw = session.library.cover(item)
                    if media_type not in ("image/png", "image/jpeg", "image/webp") or len(raw) > 1024 * 1024:
                        return self._error(handler, 502, "Cover unavailable")
                    if not self._current(session):
                        return self._error(handler, 401, "Workbench login required")
                    return self._send(handler, 200, raw, media_type)
                companions = session.library.companions(item)
                if not self._current(session):
                    return self._error(handler, 401, "Workbench login required")
                return self._json(handler, 200, {"item_id": item, "files": [row.public() for row in companions]})
            return self._error(handler, 404, "Not available in hosted Workbench")
        except QueueError as error:
            code = str(error)
            statuses = {"background_not_found": 404, "background_full": 429,
                        "background_storage_full": 409, "background_busy": 409,
                        "external_transcript_read_only": 409, "superior_transcript_available": 409,
                        "profile_changed": 409, "model_not_prepared": 409, "model_not_qualified": 409,
                        "resource_unavailable": 503, "worker_unavailable": 503,
                        "background_storage_error": 503, "background_disk_full": 409}
            return self._error(handler, statuses.get(code, 502),
                               code if code in statuses else "background_unavailable")
        except SourceError as error:
            if error.code == "stale_revision":
                return self._error(handler, 409, "stale_revision")
            if error.code in ("unauthorized", "forbidden", "not_found"):
                return self._error(handler, 403, "Audiobookshelf access denied")
            return self._error(handler, 502, "Audiobookshelf request failed or exceeded limits")
        except CompanionError:
            return self._error(handler, 422, "Invalid companion metadata")
        except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError):
            return self._error(handler, 400, "Invalid request or source response")
        except TimeoutError:
            return self._error(handler, 408, "Request timed out")
        except OSError:
            return self._error(handler, 502, "Workbench request failed")
        finally:
            self.slots.release()
