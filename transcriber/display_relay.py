import hashlib
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Callable

ROOT = "/v1/display"
SCHEMA = "fitbaus.display/v1"
MAX_SESSIONS = 16
SESSION_TTL = 12 * 3600
FRAME_TTL = 8
TEXT_LIMITS = {"title": 200, "author": 160, "clock": 64,
               "narration": 480, "summary": 240, "status": 64}
READER_PATTERN = re.compile(r"tv_[0-9a-f]{32}")
SESSION_PATTERN = re.compile(r"[0-9a-f]{32}")


class DisplayError(ValueError):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status


def reader_digest(token):
    if not isinstance(token, str) or READER_PATTERN.fullmatch(token) is None:
        raise DisplayError(401, "display_unauthorized")
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def validate_frame(frame):
    if not isinstance(frame, dict) or set(frame) != set(TEXT_LIMITS) | {"progress"}:
        raise DisplayError(400, "invalid_display_frame")
    for key, limit in TEXT_LIMITS.items():
        value = frame[key]
        if (not isinstance(value, str) or len(value) > limit or
                any(ord(c) < 32 and c != "\n" or ord(c) == 127 or
                    0xd800 <= ord(c) <= 0xdfff for c in value)):
            raise DisplayError(400, "invalid_display_frame")
    if type(frame["progress"]) is not int or not 0 <= frame["progress"] <= 1000:
        raise DisplayError(400, "invalid_display_frame")
    return dict(frame)


@dataclass
class Session:
    owner: str
    reader: str
    identifier: str
    expires: float
    sequence: int = -1
    frame: dict | None = None
    frame_expires: float = 0


class DisplayRelay:
    def __init__(self, authorized: Callable[[str], bool], clock=time.monotonic):
        self.authorized = authorized
        self.clock = clock
        self.lock = threading.Lock()
        self.sessions = {}

    def _prune(self, now):
        for key, session in list(self.sessions.items()):
            if now >= session.expires:
                del self.sessions[key]
            elif now >= session.frame_expires:
                session.frame = None

    def _owner(self, owner):
        if not self.authorized(owner):
            raise DisplayError(401, "display_unauthorized")

    def start(self, owner, reader):
        digest = reader_digest(reader)
        with self.lock:
            now = self.clock()
            self._prune(now)
            self._owner(owner)
            existing = self.sessions.get(digest)
            if existing is not None and existing.owner != owner:
                raise DisplayError(409, "display_in_use")
            owned = [key for key, session in self.sessions.items() if session.owner == owner]
            if not owned and len(self.sessions) >= MAX_SESSIONS:
                raise DisplayError(429, "display_limit")
            for key in owned:
                del self.sessions[key]
            identifier = secrets.token_hex(16)
            self.sessions[digest] = Session(owner, digest, identifier, now + SESSION_TTL)
            return {"session": identifier, "expires_in": SESSION_TTL, "frame_ttl": FRAME_TTL}

    def _session(self, owner, identifier):
        self._owner(owner)
        if not isinstance(identifier, str) or SESSION_PATTERN.fullmatch(identifier) is None:
            raise DisplayError(400, "invalid_display_session")
        for session in self.sessions.values():
            if session.owner == owner and session.identifier == identifier:
                return session
        raise DisplayError(404, "display_not_found")

    def publish(self, owner, identifier, sequence, frame):
        if type(sequence) is not int or not 0 <= sequence <= 2**53 - 1:
            raise DisplayError(400, "invalid_display_sequence")
        frame = validate_frame(frame)
        with self.lock:
            now = self.clock()
            self._prune(now)
            session = self._session(owner, identifier)
            if sequence <= session.sequence:
                raise DisplayError(409, "display_stale_sequence")
            session.sequence = sequence
            session.frame = frame
            session.frame_expires = now + FRAME_TTL
            return {"accepted": True}

    def stop(self, owner, identifier):
        with self.lock:
            self._prune(self.clock())
            session = self._session(owner, identifier)
            del self.sessions[session.reader]
            return {"stopped": True}

    def read(self, reader):
        digest = reader_digest(reader)
        with self.lock:
            self._prune(self.clock())
            session = self.sessions.get(digest)
            if session is None:
                raise DisplayError(404, "display_not_found")
            if not self.authorized(session.owner):
                del self.sessions[digest]
                raise DisplayError(404, "display_not_found")
            if session.frame is None:
                raise DisplayError(404, "display_not_found")
            return {"schema": SCHEMA, **session.frame}

    def clear(self):
        with self.lock:
            self.sessions.clear()
