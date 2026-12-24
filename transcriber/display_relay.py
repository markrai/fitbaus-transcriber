import hashlib
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

ROOT = "/v1/display"
SCHEMA = "fitbaus.display/v1"
MAX_SESSIONS = 16
SESSION_TTL = 12 * 3600
FRAME_TTL = 8
CONTROL_TTL = 3
AUDIO_REPORT_TTL = 5
AUDIO_FORMATS = frozenset({"mp3", "mp4", "flac", "es.aac-adts"})
AUDIO_STATES = frozenset({"loading", "playing", "paused", "stopped", "finished", "error"})
MAX_AUDIO_GENERATION = 2**31 - 1
MAX_TIMED_CUES = 12
MAX_PASSAGE_CHARS = 1200
MAX_PASSAGE_REQUEST_BYTES = 16384
MAX_PASSAGE_FRAME_JSON = 22000
MAX_LEGACY_FRAME_JSON = 6500
PRESENCE_TTL = 12
MAX_RECEIVERS = 32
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


def validate_timed_cues(packet, *, long_passages=False):
    limit = MAX_PASSAGE_CHARS if long_passages else TEXT_LIMITS["narration"]
    if not isinstance(packet, dict) or set(packet) != {"track", "seek", "rows"}:
        raise DisplayError(400, "invalid_display_cues")
    track, seek, rows = packet["track"], packet["seek"], packet["rows"]
    if (type(track) is not int or not 0 <= track <= 999 or
            type(seek) is not int or not 0 <= seek <= MAX_AUDIO_GENERATION or
            not isinstance(rows, list) or len(rows) > MAX_TIMED_CUES):
        raise DisplayError(400, "invalid_display_cues")
    previous_end = 0
    clean = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"start_ms", "end_ms", "text"}:
            raise DisplayError(400, "invalid_display_cues")
        start, end, text = row["start_ms"], row["end_ms"], row["text"]
        if (type(start) is not int or type(end) is not int or
                not previous_end <= start < end <= MAX_AUDIO_GENERATION or
                not isinstance(text, str) or not text.strip() or len(text) > limit or
                any(ord(c) < 32 and c != "\n" or ord(c) == 127 or
                    0xd800 <= ord(c) <= 0xdfff for c in text)):
            raise DisplayError(400, "invalid_display_cues")
        previous_end = end
        clean.append(dict(row))
    return {"track": track, "seek": seek, "rows": clean}


def validate_frame(frame, *, long_passages=False):
    required = set(TEXT_LIMITS) | {"progress"}
    if not isinstance(frame, dict) or set(frame) not in (required, required | {"timed_cues"}):
        raise DisplayError(400, "invalid_display_frame")
    for key, limit in TEXT_LIMITS.items():
        if key == "narration" and long_passages:
            limit = MAX_PASSAGE_CHARS
        value = frame[key]
        if (not isinstance(value, str) or len(value) > limit or
                any(ord(c) < 32 and c != "\n" or ord(c) == 127 or
                    0xd800 <= ord(c) <= 0xdfff for c in value)):
            raise DisplayError(400, "invalid_display_frame")
    if type(frame["progress"]) is not int or not 0 <= frame["progress"] <= 1000:
        raise DisplayError(400, "invalid_display_frame")
    result = dict(frame)
    if "timed_cues" in result:
        result["timed_cues"] = validate_timed_cues(result["timed_cues"], long_passages=long_passages)
        if not long_passages and len(json.dumps(result, separators=(",", ":"))) > MAX_LEGACY_FRAME_JSON:
            raise DisplayError(400, "invalid_display_cues")
    if long_passages and len(json.dumps(result)) > MAX_PASSAGE_FRAME_JSON:
        raise DisplayError(400, "invalid_display_frame")
    return result


def legacy_frame(frame):
    result = dict(frame)
    result["narration"] = result["narration"][:TEXT_LIMITS["narration"]]
    packet = result.get("timed_cues")
    if packet is not None:
        result["timed_cues"] = {**packet, "rows": []}
    while len(json.dumps(result)) > MAX_LEGACY_FRAME_JSON:
        key = "narration" if result["narration"] else "summary"
        if not result[key]:
            raise DisplayError(400, "invalid_display_frame")
        result[key] = result[key][:len(result[key]) // 2]
    if packet is not None:
        rows = result["timed_cues"]["rows"]
        for row in packet["rows"]:
            text = row["text"][:TEXT_LIMITS["narration"]]
            if not text.strip():
                break
            rows.append({**row, "text": text})
            if len(json.dumps(result)) > MAX_LEGACY_FRAME_JSON:
                rows.pop()
                break
    return result


def playback_intent(status):
    if status in ("PLAYING", "BUFFERING"):
        return True
    if status == "PAUSED":
        return False
    return None


@dataclass
class Session:
    owner: str
    reader: str
    identifier: str
    expires: float
    sequence: int = -1
    frame: dict | None = None
    frame_expires: float = 0
    long_passages: bool = False
    control: bool = False
    control_epoch: int = 0
    intent: bool | None = None
    pending: tuple[bool, float] | None = None
    control_after: float = 0
    audio: object | None = field(default=None, repr=False)
    audio_generation: int = -1
    audio_command: dict | None = None
    audio_report: dict | None = None
    audio_report_expires: float = 0
    audio_resume_position: int | None = None


class DisplayRelay:
    def __init__(self, authorized: Callable[[str], bool], clock=time.monotonic):
        self.authorized = authorized
        self.clock = clock
        self.lock = threading.Lock()
        self.sessions = {}
        self.receivers = {}
        self.audio_receivers = {}
        self.passage_receivers = {}

    def _prune(self, now):
        for key, deadline in list(self.receivers.items()):
            if now >= deadline:
                del self.receivers[key]
        for key, deadline in list(self.audio_receivers.items()):
            if now >= deadline:
                del self.audio_receivers[key]
        for key, deadline in list(self.passage_receivers.items()):
            if now >= deadline:
                del self.passage_receivers[key]
        for key, session in list(self.sessions.items()):
            if now >= session.expires:
                del self.sessions[key]
            elif now >= session.frame_expires:
                session.frame = None
                session.pending = None
                session.intent = None
                session.control = False
                self._withdraw_audio(session)
            elif session.audio is not None and now >= session.audio.expires:
                self._withdraw_audio(session)

    @staticmethod
    def _withdraw_audio(session):
        session.audio = None
        session.audio_command = None
        session.audio_report = None
        session.audio_report_expires = 0
        session.audio_resume_position = None

    def _owner(self, owner):
        if not self.authorized(owner):
            raise DisplayError(401, "display_unauthorized")

    def start(self, owner, reader):
        return self._start(owner, reader_digest(reader), False)

    def start_discovered(self, owner, display_id):
        if not isinstance(display_id, str) or re.fullmatch(r"[0-9a-f]{64}", display_id) is None:
            raise DisplayError(400, "invalid_display_id")
        return self._start(owner, display_id, True)

    def available(self, owner):
        with self.lock:
            self._prune(self.clock())
            self._owner(owner)
            return {"displays": [
                {"id": key, "name": "Roku · " + key[-6:].upper(),
                 **({"audio": True} if key in self.audio_receivers else {}),
                 **({"long_passages": True} if key in self.passage_receivers else {})}
                for key in sorted(self.receivers)
                if key not in self.sessions or self.sessions[key].owner == owner
            ]}

    def _start(self, owner, digest, discovered):
        with self.lock:
            now = self.clock()
            self._prune(now)
            self._owner(owner)
            if discovered and digest not in self.receivers:
                raise DisplayError(404, "display_not_found")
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

    def publish(self, owner, identifier, sequence, frame, *, control=False, long_passages=False):
        if type(sequence) is not int or not 0 <= sequence <= 2**53 - 1:
            raise DisplayError(400, "invalid_display_sequence")
        frame = validate_frame(frame, long_passages=long_passages)
        with self.lock:
            now = self.clock()
            self._prune(now)
            session = self._session(owner, identifier)
            if sequence <= session.sequence:
                raise DisplayError(409, "display_stale_sequence")
            intent = playback_intent(frame["status"]) if control else None
            if intent != session.intent or control != session.control:
                session.control_epoch += 1
                session.pending = None
                session.control_after = 0
            if not control or intent is None:
                self._withdraw_audio(session)
            session.control = control
            session.intent = intent
            session.sequence = sequence
            session.frame = frame
            session.long_passages = long_passages
            session.frame_expires = now + FRAME_TTL
            result = {"accepted": True}
            if control and session.pending is not None:
                desired, deadline = session.pending
                session.pending = None
                if now < deadline and intent is not None and desired != intent:
                    result["playback_control"] = {"playing": desired}
            if session.audio_report is not None and now < session.audio_report_expires:
                result["audio_report"] = dict(session.audio_report)
            return result

    def stop(self, owner, identifier):
        with self.lock:
            self._prune(self.clock())
            session = self._session(owner, identifier)
            del self.sessions[session.reader]
            return {"stopped": True}

    def read(self, reader, announce=False, *, audio_receiver=False, long_passages=False):
        digest = reader_digest(reader)
        with self.lock:
            now = self.clock()
            self._prune(now)
            if announce:
                if digest not in self.receivers and len(self.receivers) >= MAX_RECEIVERS:
                    raise DisplayError(429, "display_receiver_limit")
                self.receivers[digest] = now + PRESENCE_TTL
                if audio_receiver:
                    self.audio_receivers[digest] = now + PRESENCE_TTL
                else:
                    self.audio_receivers.pop(digest, None)
                if long_passages:
                    self.passage_receivers[digest] = now + PRESENCE_TTL
                else:
                    self.passage_receivers.pop(digest, None)
            session = self.sessions.get(digest)
            if session is None:
                raise DisplayError(404, "display_not_found")
            if not self.authorized(session.owner):
                del self.sessions[digest]
                raise DisplayError(404, "display_not_found")
            if session.frame is None:
                raise DisplayError(404, "display_not_found")
            frame = legacy_frame(session.frame) if session.long_passages and not long_passages else session.frame
            result = {"schema": SCHEMA, **frame}
            if session.control and session.intent is not None:
                result["control"] = {"session": session.identifier, "epoch": session.control_epoch}
            if audio_receiver and session.audio is not None and session.audio_command is not None:
                track = session.audio.manifest.tracks[session.audio_command["track"]]
                result["audio"] = {"session": session.identifier, **session.audio_command,
                                   "duration_ms": min(track.duration_ms, MAX_AUDIO_GENERATION)}
                if session.audio_resume_position is not None:
                    result["audio"]["position_ms"] = session.audio_resume_position
                result["cover_available"] = True
            return result

    def command(self, reader, identifier, epoch, playing):
        digest = reader_digest(reader)
        if (not isinstance(identifier, str) or SESSION_PATTERN.fullmatch(identifier) is None or
                type(epoch) is not int or epoch < 0 or type(playing) is not bool):
            raise DisplayError(400, "invalid_display_control")
        with self.lock:
            now = self.clock()
            self._prune(now)
            session = self.sessions.get(digest)
            if session is None or not self.authorized(session.owner) or session.identifier != identifier:
                raise DisplayError(404, "display_not_found")
            if (not session.control or session.frame is None or session.intent is None or
                    session.control_epoch != epoch):
                raise DisplayError(409, "display_control_unavailable")
            if playing == session.intent or now < session.control_after:
                raise DisplayError(409, "display_control_stale")
            session.pending = (playing, now + CONTROL_TTL)
            session.control_after = now + CONTROL_TTL
            return {"accepted": True}

    def attach_audio(self, owner, identifier, manifest, token):
        from .display_audio import AudioGrant, AUDIO_GRANT_TTL, MAX_AUDIO_BYTES
        from .audiobookshelf import valid_bearer
        if not valid_bearer(token) or any(track.size > MAX_AUDIO_BYTES for track in manifest.tracks):
            raise DisplayError(409, "display_audio_unavailable")
        with self.lock:
            now = self.clock()
            self._prune(now)
            session = self._session(owner, identifier)
            if session.frame is None or not session.control or session.intent is None:
                raise DisplayError(409, "display_audio_inactive")
            if session.audio is None:
                session.audio = AudioGrant(manifest, token, now + AUDIO_GRANT_TTL)
            elif session.audio.manifest.identity != manifest.identity:
                raise DisplayError(409, "display_audio_revision")
            else:
                session.audio.token = token
                session.audio.expires = now + AUDIO_GRANT_TTL
            return {"session": identifier, "expires_in": AUDIO_GRANT_TTL,
                    "manifest": manifest.to_json()}

    def audio_snapshot(self, reader, identifier):
        digest = reader_digest(reader)
        with self.lock:
            self._prune(self.clock())
            session = self.sessions.get(digest)
            if (session is None or session.identifier != identifier or not self.authorized(session.owner)
                    or session.frame is None or not session.control or session.intent is None or session.audio is None):
                raise DisplayError(404, "display_audio_not_found")
            grant = session.audio
            return grant, grant.manifest, grant.token

    def audio_active(self, reader, identifier, grant):
        try:
            current, _, _ = self.audio_snapshot(reader, identifier)
            return current is grant
        except DisplayError:
            return False

    def set_audio_command(self, owner, identifier, command):
        if (not isinstance(command, dict) or set(command) !=
                {"generation", "seek", "track", "position_ms", "mode", "format"}):
            raise DisplayError(400, "invalid_display_audio_command")
        generation, seek, index, position = (command[k] for k in ("generation", "seek", "track", "position_ms"))
        mode, fmt = command["mode"], command["format"]
        if (type(generation) is not int or not 0 <= generation <= MAX_AUDIO_GENERATION
                or type(seek) is not int or not 0 <= seek <= generation
                or type(index) is not int or type(position) is not int
                or not isinstance(mode, str) or mode not in {"playing", "paused", "stopped"}
                or not isinstance(fmt, str) or fmt not in AUDIO_FORMATS):
            raise DisplayError(400, "invalid_display_audio_command")
        with self.lock:
            now = self.clock()
            self._prune(now)
            session = self._session(owner, identifier)
            if (session.reader not in self.audio_receivers or session.audio is None or session.frame is None
                    or not session.control or session.intent is None):
                raise DisplayError(409, "display_audio_inactive")
            tracks = session.audio.manifest.tracks
            if not 0 <= index < len(tracks) or not 0 <= position <= min(tracks[index].duration_ms, MAX_AUDIO_GENERATION):
                raise DisplayError(400, "invalid_display_audio_position")
            if generation <= session.audio_generation:
                if generation == session.audio_generation and command == session.audio_command:
                    return {"accepted": True}
                raise DisplayError(409, "display_audio_stale_generation")
            previous = session.audio_command
            if previous is not None and (seek < previous["seek"] or
                    (seek == previous["seek"] and
                     (index != previous["track"] or fmt != previous["format"] or
                      position != previous["position_ms"]))):
                raise DisplayError(409, "display_audio_stale_seek")
            if previous is None or seek != previous["seek"]:
                session.audio_resume_position = None
            session.audio_generation = generation
            session.audio_command = dict(command)
            session.audio_report = None
            session.audio_report_expires = 0
            return {"accepted": True}

    def report_audio(self, reader, identifier, report):
        digest = reader_digest(reader)
        if (not isinstance(report, dict) or set(report) != {"generation", "track", "position_ms", "state"}
                or any(type(report[k]) is not int for k in ("generation", "track", "position_ms"))
                or not isinstance(report["state"], str) or report["state"] not in AUDIO_STATES):
            raise DisplayError(400, "invalid_display_audio_report")
        with self.lock:
            now = self.clock()
            self._prune(now)
            session = self.sessions.get(digest)
            if (session is None or session.identifier != identifier or not self.authorized(session.owner)
                    or session.audio is None or session.audio_command is None or session.frame is None):
                raise DisplayError(404, "display_audio_not_found")
            command = session.audio_command
            if report["generation"] != command["generation"] or report["track"] != command["track"]:
                raise DisplayError(409, "display_audio_stale_report")
            duration = session.audio.manifest.tracks[command["track"]].duration_ms
            if not 0 <= report["position_ms"] <= min(duration, MAX_AUDIO_GENERATION):
                raise DisplayError(400, "invalid_display_audio_position")
            session.audio_report = dict(report)
            session.audio_report_expires = now + AUDIO_REPORT_TTL
            if report["state"] in ("playing", "paused") and report["state"] == command["mode"]:
                session.audio_resume_position = report["position_ms"]
            return {"accepted": True}

    def clear(self):
        with self.lock:
            self.sessions.clear()
            self.receivers.clear()
            self.audio_receivers.clear()
            self.passage_receivers.clear()
