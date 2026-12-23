from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import threading
import re
import sqlite3
import sys
import time
from dataclasses import replace

from .pairing import Pairing, TTL_SECONDS
from .display_relay import DisplayRelay, DisplayError, MAX_PASSAGE_REQUEST_BYTES, ROOT as DISPLAY_ROOT

from .audiobookshelf import Audiobookshelf, SourceError, valid_bearer, identifier
from .display_audio import open_audio, copy_audio
from .display_cover import fetch_cover

from .contract import AudioIdentity, SCHEMA, MAX_WINDOW_MS
from .dispatcher import Dispatcher
from .background import Background, BackgroundStore, PreparedSpec
from .jobs import JobStore, QueueError, MAX_ATTEMPTS
from .runner import JobRunner
from .engine import ENGINE_ID, WhisperCpuEngine
from .model import DEFAULT_MODEL, model_directory, model_present
from .model_downloads import ModelDownloads, DownloadError
from .qualification import inventory as qualification_inventory
from .automatic_qualification import AutomaticQualification
from .summary_provider import OpenAIChatProvider, SummaryProviderError, summary_capability
from .summary_management import ADMIN_HEADER, ROOT, ManagementError, SummaryManagement, describe
from .summaries import RecapRequest, SummaryError, SummaryRequest, authorize_interval, generate_summary
from .summary_cache import SummaryCache, SummaryCacheError
from .provider_admission import ProviderAdmission
from .section_diagrams import DiagramCache, DiagramRequest, generate_diagram
from .section_concepts import (ConceptCache, ConceptRequest, ElaborationRequest,
                               generate_concepts, generate_elaboration)
from .section_plan import SectionPlanRequest, section_plan
from .cumulative_recap import CumulativeRecapRequest, cumulative_recap, MAX_POSITION_MS
from .visual_delivery import DeliveryError
from .visual_retrieval import VisualRetrieval
from .notation_retrieval import NotationRetrieval
from .notation_scheduler import NotationScheduler
from .local_notation_retrieval import LocalNotationRetrieval
from .notation_cache import NotationCacheError
from .stem_relevance_retrieval import RelevanceRetrieval


class Service(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, address, config, runner=None, model_available=None):
        self.config = config
        self.workbench = None
        if config.workbench is not None:
            from .workbench.hosted import HostedWorkbench
            self.workbench = HostedWorkbench(config.workbench, config.source)
        self.pairing = Pairing(config.data_dir)
        self.display_relay = DisplayRelay(self.pairing.authorized_digest)
        self.source = Audiobookshelf(config.source) if config.source else None
        self.slots = threading.BoundedSemaphore(8)
        self.display_audio_slots = threading.BoundedSemaphore(2)
        self.display_cover_slots = threading.BoundedSemaphore(1)
        self.summary_slot = ProviderAdmission()
        self.section_plan_slot = threading.BoundedSemaphore(1)
        self.visual_slot = threading.BoundedSemaphore(1)
        self.narrator_source_slot = threading.BoundedSemaphore(2)
        self.relevance_slot = threading.BoundedSemaphore(1)
        self.relevance_retrieval = RelevanceRetrieval()
        self.visual_retrieval = VisualRetrieval()
        self.notation_retrieval = NotationRetrieval()
        self.local_notation_retrieval = LocalNotationRetrieval()
        self.summary_management = SummaryManagement(config.data_dir)
        self.summary_settings_error = False
        try:
            active = self.summary_management.settings.load(config.summary_provider)
            self.summary_provider = OpenAIChatProvider(active) if active else None
        except (OSError, ValueError, TypeError, RecursionError):
            active = None
            self.summary_provider = None
            self.summary_settings_error = True
        self.config = replace(config, summary_provider=active)
        self.summary_cache = SummaryCache(config.data_dir / "summaries")
        self.diagram_cache = DiagramCache(config.data_dir / "diagrams")
        self.concept_cache = ConceptCache(config.data_dir / "concepts")
        self.model_available = model_available or (lambda: model_present(model_directory(config.data_dir)))
        self.downloads = ModelDownloads(config.data_dir, config.model_quota_mib)
        self.dispatcher = None
        self.background = None
        self.qualification = None
        self.runner = runner
        if self.source is not None and self.runner is None:
            self.runner = JobRunner(JobStore(config.data_dir / "queue", config.queue),
                                    self.source, WhisperCpuEngine(config.data_dir, config.engine), config.data_dir)
        super().__init__(address, Handler)
        if self.runner is not None:
            try:
                with self.runner.store.worker():
                    pass
            except QueueError as error:
                if str(error) != "worker_busy":
                    super().server_close()
                    raise
            prepared = BackgroundStore(config.data_dir / "background")
            self.runner.prepared = prepared
            self.background = Background(self.runner, prepared)
            self.qualification = AutomaticQualification(self.runner)
            self.dispatcher = Dispatcher(self.runner, config.queue.max_active, background=self.background,
                                         qualification=self.qualification, notation=NotationScheduler(self.runner))

    def activate_summary_provider(self, config, provider):
        self.config = replace(self.config, summary_provider=config)
        self.summary_provider = provider
        self.summary_settings_error = False

    def readiness(self):
        if self.source is None:
            return "source_not_configured"
        if not self.model_available():
            return "model_not_prepared"
        if self.dispatcher is None or not self.dispatcher.thread.is_alive() or self.dispatcher.closed:
            return "worker_unavailable"
        return None

    def server_close(self):
        self.downloads.close()
        if self.dispatcher is not None:
            self.dispatcher.close()
        super().server_close()

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(5)
        return sock, address

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass


class Handler(BaseHTTPRequestHandler):
    server_version = "FitBausTranscriber"
    sys_version = ""

    def log_message(self, format, *args):
        pass

    def _json(self, status, data):
        if getattr(self, "_elaboration_stream_started", False):
            self._elaboration_event(data if status == 200 else {"state": "error", "error": data.get("error", "unavailable")})
            print(f"concept_elaboration stream_terminal status={status}", file=sys.stderr, flush=True)
            return
        if self.path in ("/v1/section-diagrams", "/v1/section-concepts", "/v1/concept-elaboration", "/v1/concept-elaboration/stream"):
            kind = {"/v1/section-diagrams": "section_diagram", "/v1/section-concepts": "section_concepts"}.get(self.path, "concept_elaboration")
            code = data.get("error")
            if code in ("diagram_parent_unavailable", "invalid_diagram", "diagram_cache_unavailable",
                        "diagram_response_too_large", "concept_parent_unavailable", "invalid_concepts",
                        "concept_cache_unavailable", "concept_response_too_large", "invalid_elaboration",
                        "provider_authentication", "provider_rate_limited",
                        "provider_http_error", "provider_unavailable", "provider_timeout",
                        "response_too_large", "invalid_response", "invalid_completion",
                        "summary_provider_not_configured", "source_not_configured",
                        "source_credential_required", "worker_unavailable", "invalid_request",
                        "request_timeout", "unauthorized", "forbidden", "not_found"):
                outcome = code
            elif status == 200:
                outcome = "cache_hit" if data.get("cache_hit") is True else "ready"
            elif status == 202:
                outcome = "deferred"
            else:
                outcome = "rejected"
            print(f"{kind} response status={status} outcome={outcome}", file=sys.stderr, flush=True)
        body = json.dumps(data, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _operator_authorized(self):
        values = self.headers.get_all("Authorization") or []
        if len(values) != 1:
            return False
        supplied = values[0].encode("utf-8")
        expected = ("Bearer " + self.server.config.token).encode("utf-8")
        return hmac.compare_digest(supplied, expected)

    def _authorized(self):
        if self._operator_authorized():
            return True
        values = self.headers.get_all("Authorization") or []
        if len(values) != 1 or not values[0].startswith("Bearer "):
            return False
        try:
            return self.server.pairing.authorized(values[0][7:])
        except (OSError, sqlite3.Error):
            return False

    def _device_guard(self):
        if self._operator_authorized():
            return None
        pairing = self.server.pairing
        device_token = self.headers["Authorization"][7:]
        def guard():
            try:
                return pairing.authorized(device_token)
            except (OSError, sqlite3.Error):
                return False
        return guard

    def _pairing_request(self):
        if self.path in ("/v1/pairing/issue", "/v1/pairing/revoke-all"):
            if self.client_address[0] not in ("127.0.0.1", "::1") or not self._operator_authorized():
                return self._json(401, {"error": "unauthorized"})
            if self.path.endswith("/issue"):
                return self._json(200, {"code": self.server.pairing.issue(), "expires_in": TTL_SECONDS})
            try:
                self.server.pairing.revoke_all()
                self.server.display_relay.clear()
                if self.server.dispatcher is not None:
                    self.server.dispatcher.revoke_paired()
                if self.server.background is not None:
                    self.server.background.revoke_paired()
                return self._json(200, {"revoked": True})
            except (OSError, sqlite3.Error):
                return self._json(503, {"error": "pairing_storage_error"})
        try:
            body = self._body()
            if not isinstance(body, dict) or set(body) != {"code"} or not isinstance(body["code"], str):
                raise ValueError("invalid_request")
            status, result = self.server.pairing.redeem(body["code"])
            return self._json(status, result)
        except TimeoutError:
            return self._json(408, {"error": "request_timeout"})
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return self._json(400, {"error": "invalid_request"})
        except (OSError, sqlite3.Error):
            return self._json(503, {"error": "pairing_storage_error"})

    def _display_request(self, action):
        values = self.headers.get_all("Authorization") or []
        if len(values) != 1 or not values[0].startswith("Bearer "):
            return self._json(401, {"error": "display_unauthorized"})
        token = values[0][7:]
        relay = self.server.display_relay
        try:
            if action == "read":
                announce = self.headers.get_all("X-Fitbaus-Receiver") or []
                if announce and announce != ["roku-v1"]:
                    return self._json(400, {"error": "invalid_request"})
                audio = self.headers.get_all("X-Fitbaus-Audio-Receiver") or []
                if audio and (audio != ["v1"] or not announce):
                    return self._json(400, {"error": "invalid_request"})
                passages = self.headers.get_all("X-Fitbaus-Long-Passages") or []
                if passages and (passages != ["v1"] or not announce):
                    return self._json(400, {"error": "invalid_request"})
                return self._json(200, relay.read(token, announce=bool(announce), audio_receiver=bool(audio),
                                                  long_passages=bool(passages)))
            if action == "audio-report":
                body = self._body()
                if not isinstance(body, dict) or set(body) != {"session", "report"}:
                    return self._json(400, {"error": "invalid_request"})
                return self._json(200, relay.report_audio(token, body["session"], body["report"]))
            if action == "control":
                body = self._body()
                if not isinstance(body, dict) or set(body) != {"session", "epoch", "playing"}:
                    return self._json(400, {"error": "invalid_request"})
                return self._json(200, relay.command(token, body["session"], body["epoch"], body["playing"]))
            if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token) or self._operator_authorized():
                return self._json(401, {"error": "display_unauthorized"})
            owner = self.server.pairing.digest(token)
            if not self.server.pairing.authorized_digest(owner):
                return self._json(401, {"error": "display_unauthorized"})
            if action == "available":
                return self._json(200, relay.available(owner))
            passages = self.headers.get_all("X-Fitbaus-Long-Passages") or []
            if passages and (passages != ["v1"] or action != "publish"):
                return self._json(400, {"error": "invalid_request"})
            body = self._body(max_bytes=MAX_PASSAGE_REQUEST_BYTES) if passages else self._body()
            if action == "audio-command":
                if not isinstance(body, dict) or set(body) != {"session", "command"}:
                    return self._json(400, {"error": "invalid_request"})
                return self._json(200, relay.set_audio_command(owner, body["session"], body["command"]))
            if action == "audio":
                if not isinstance(body, dict) or set(body) != {"session", "item_id", "audio_revision"}:
                    return self._json(400, {"error": "invalid_request"})
                source_token = self._source_token()
                if source_token is None:
                    return
                item = identifier(body["item_id"])
                if not isinstance(body["audio_revision"], str) or not re.fullmatch(r"[0-9a-f]{64}", body["audio_revision"]):
                    return self._json(400, {"error": "invalid_request"})
                manifest = self.server.source.manifest(item, source_token)
                if manifest.identity.audio_revision != body["audio_revision"]:
                    return self._json(409, {"error": "display_audio_revision"})
                return self._json(200, relay.attach_audio(owner, body["session"], manifest, source_token))
            if action == "start" and isinstance(body, dict) and set(body) == {"display_id"}:
                return self._json(200, relay.start_discovered(owner, body["display_id"]))
            expected = {"start": {"reader"}, "publish": {"session", "sequence", "frame"},
                        "stop": {"session"}}[action]
            if not isinstance(body, dict) or set(body) != expected:
                return self._json(400, {"error": "invalid_request"})
            control = self.headers.get_all("X-Fitbaus-Playback-Control") or []
            if control and control != ["v1"]:
                return self._json(400, {"error": "invalid_request"})
            result = getattr(relay, action)(owner, **body) if action == "start" else (
                relay.publish(owner, body["session"], body["sequence"], body["frame"], control=bool(control),
                              long_passages=bool(passages)) if action == "publish"
                else relay.stop(owner, body["session"]))
            return self._json(200, result)
        except DisplayError as error:
            return self._json(error.status, {"error": str(error)})
        except SourceError as error:
            return self._job_error(error)
        except TimeoutError:
            return self._json(408, {"error": "request_timeout"})
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return self._json(400, {"error": "invalid_request"})
        except (OSError, sqlite3.Error):
            return self._json(503, {"error": "display_unavailable"})

    def _display_audio(self, session, index, *, head=False):
        values = self.headers.get_all("Authorization") or []
        if len(values) != 1 or not values[0].startswith("Bearer "):
            return self._json(401, {"error": "display_unauthorized"})
        reader = values[0][7:]
        ranges = self.headers.get_all("Range") or []
        if len(ranges) > 1:
            return self._json(416, {"error": "display_audio_range"})
        relay = self.server.display_relay
        if not self.server.display_audio_slots.acquire(blocking=False):
            return self._json(503, {"error": "display_audio_busy"})
        sent = False
        try:
            grant, manifest, token = relay.audio_snapshot(reader, session)
            if self.server.source is None:
                raise DisplayError(503, "source_not_configured")
            with open_audio(self.server.source, manifest, token, index, ranges[0] if ranges else None) as audio:
                response, kind, start, end, size, partial = audio
                active = lambda: relay.audio_active(reader, session, grant)
                if not active():
                    raise DisplayError(404, "display_audio_not_found")
                sent = True
                self.send_response(206 if partial else 200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(end - start + 1))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cache-Control", "no-store")
                if partial:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if not head:
                    copy_audio(response, self.wfile, end - start + 1, active)
        except (DisplayError, SourceError, OSError, sqlite3.Error) as error:
            if sent:
                self.close_connection = True
            elif isinstance(error, DisplayError):
                self._json(error.status, {"error": str(error)})
            elif isinstance(error, SourceError):
                self._job_error(error)
            else:
                self._json(503, {"error": "display_audio_unavailable"})
        finally:
            self.server.display_audio_slots.release()

    def _display_cover(self, session):
        values = self.headers.get_all("Authorization") or []
        if len(values) != 1 or not values[0].startswith("Bearer "):
            return self._json(401, {"error": "display_unauthorized"})
        reader = values[0][7:]
        relay = self.server.display_relay
        if not self.server.display_cover_slots.acquire(blocking=False):
            return self._json(503, {"error": "display_cover_busy"})
        sent = False
        try:
            grant, manifest, token = relay.audio_snapshot(reader, session)
            if self.server.source is None:
                raise DisplayError(503, "source_not_configured")
            kind, data = fetch_cover(self.server.source, manifest, token)
            if not relay.audio_active(reader, session, grant):
                raise DisplayError(404, "display_audio_not_found")
            sent = True
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except (DisplayError, OSError, sqlite3.Error) as error:
            if sent:
                self.close_connection = True
            elif isinstance(error, DisplayError):
                self._json(error.status, {"error": str(error)})
            else:
                self._json(503, {"error": "display_cover_unavailable"})
        finally:
            self.server.display_cover_slots.release()

    def do_HEAD(self):
        match = re.fullmatch(DISPLAY_ROOT + r"/audio/([0-9a-f]{32})/([0-9]{1,4})", self.path)
        if match:
            return self._display_audio(match.group(1), int(match.group(2)), head=True)
        self.send_error(404)

    def do_GET(self):
        cover = re.fullmatch(DISPLAY_ROOT + r"/cover/([0-9a-f]{32})", self.path)
        if cover:
            return self._display_cover(cover.group(1))
        match = re.fullmatch(DISPLAY_ROOT + r"/audio/([0-9a-f]{32})/([0-9]{1,4})", self.path)
        if match:
            return self._display_audio(match.group(1), int(match.group(2)))
        if self.path == DISPLAY_ROOT + "/frame":
            return self._display_request("read")
        if self.path == DISPLAY_ROOT + "/available":
            return self._display_request("available")
        if self.path == "/workbench" or self.path.startswith("/workbench/"):
            if self.server.workbench is None:
                return self._json(404, {"error": "not_found"})
            return self.server.workbench.handle(self, "GET")
        if self.path == "/healthz":
            return self._json(200, {"status": "alive"})
        if self.path == "/readyz":
            reason = self.server.readiness()
            return self._json(503, {"status": "not_ready", "reason": reason}) if reason else self._json(200, {"status": "ready"})
        if not self._authorized():
            return self._json(401, {"error": "unauthorized"})
        if self.path == "/v1/capabilities":
            return self._json(200, {
                "api_version": 1,
                "transcript_schema": SCHEMA,
                "engine_ready": self.server.readiness() is None,
                "transcription": self.server.readiness() is None,
                "engine_id": ENGINE_ID,
                "model_present": self.server.model_available(),
                "default_model": DEFAULT_MODEL,
                "models": self.server.downloads.inventory(),
                "model_download_api": True,
                "model_qualification_api": True,
                "automatic_model_qualification": bool(self.server.qualification and self.server.qualification.available),
                "model_quota_mib": self.server.config.model_quota_mib,
                "job_api": True,
                "background_job_api": True,
                "superior_transcript_availability": True,
                "visual_preview_api": True,
                "notation_preview_api": True,
                "job_notation_preview_api": bool(self.server.dispatcher and self.server.dispatcher.notation),
                "stem_relevance_api": bool(self.server.dispatcher and self.server.dispatcher.notation),
                "prepared_transcripts": True,
                "narrator_source_api": True,
                "unattended_background_local": True,
                "background_job_lifetime_authorization": True,
                "paired_model_management": True,
                "paired_background_refresh": True,
                "background_reauthorize": True,
                "source_url": self.server.config.source.base_url if self.server.config.source else None,
                "running_job_cancel": True,
                "inference_timeout_seconds": self.server.config.engine.inference_timeout,
                "pairing_api": True,
                "display_relay_api": True,
                "display_discovery_api": True,
                "display_playback_control_api": True,
                "display_audio_transport_api": True,
                "display_audio_clock_api": True,
                "display_timed_cues_api": True,
                "display_long_passages_api": True,
                "display_cover_api": True,
                "summary_provider": summary_capability(self.server.config.summary_provider),
                "summary_api": True,
                "summary_diagram_api": True,
                "summary_diagram_formats": ["flowchart"],
                "summary_concept_api": True,
                "concept_elaboration_api": True,
                "concept_elaboration_stream_api": True,
                "summary_provider_admin_probe_api": True,
                "summary_provider_management_api": True,
                "summary_provider_selection_api": True,
                "summary_provider_admin_required": self.server.summary_management.settings.admin_required(),
                "summary_lobo_trust_registry": True,
                "recap_api": True,
                "cumulative_recap_api": True,
                "cumulative_recap_max_position_ms": MAX_POSITION_MS,
                "section_plan_api": True,
                "max_window_ms": MAX_WINDOW_MS,
                "source_configured": self.server.source is not None,
                "source_id": self.server.config.source.source_id if self.server.config.source else None,
            })
        if self.path == "/v1/admin/summary-provider":
            if not self._summary_admin_authorized():
                return self._json(401, {"error": "unauthorized"})
            return self._json(200, {**describe(self.server.config.summary_provider),
                "storage_error": self.server.summary_settings_error})
        if self.path == ROOT + "/selection":
            guard = self._device_guard()
            if guard is None or not guard():
                return self._json(401, {"error": "paired_device_required"})
            service = self.server
            return self._json(200, {**describe(service.config.summary_provider),
                "storage_error": service.summary_settings_error,
                "admin_required": service.summary_management.settings.admin_required()})
        if self.path == ROOT + "/session":
            return self._summary_management("status")
        if self.path == "/v1/qualification":
            result = (self.server.qualification.inventory() if self.server.qualification is not None else
                      qualification_inventory(self.server.config.data_dir, self.server.config.engine))
            return self._json(200, result)
        if self.path == "/v1/models":
            return self._json(200, {"models": self.server.downloads.inventory(), "quota_mib": self.server.config.model_quota_mib})
        match = re.fullmatch(r"/v1/items/([A-Za-z0-9_-]{1,128})/narrator-source/([0-9a-f]{64})/(0|[1-9][0-9]{0,9})/([1-9][0-9]{0,9})", self.path)
        if match:
            item, revision, start, end = match.groups()
            return self._narrator_source_request(item, revision, int(start), int(end))
        match = re.fullmatch(r"/v1/items/([A-Za-z0-9_-]{1,128})/visuals/([0-9a-f]{64})(?:/([0-9a-f]{64})/png/([0-9a-f]{64}))?", self.path)
        if match:
            return self._visual_request(*match.groups())
        match = re.fullmatch(r"/v1/items/([A-Za-z0-9_-]{1,128})/notation/([0-9a-f]{64})/(0|[1-9][0-9]{0,8})(?:/([0-9a-f]{64})/png/([0-9a-f]{64}))?", self.path)
        if match:
            item, revision, window, candidate, image = match.groups()
            return self._visual_request(item, revision, candidate, image, window_start=int(window))
        match = re.fullmatch(r"/v1/background/([0-9a-f]{64})", self.path)
        if match:
            return self._background_request("status", match.group(1))
        match = re.fullmatch(r"/v1/items/([A-Za-z0-9_-]{1,128})/background", self.path)
        if match:
            return self._background_request("list", match.group(1))
        match = re.fullmatch(r"/v1/items/([A-Za-z0-9_-]{1,128})/manifest", self.path)
        if match:
            return self._manifest(match.group(1))
        match = re.fullmatch(r"/v1/jobs/([0-9a-f]{64})/stem-relevance/([0-9a-f]{64})", self.path)
        if match:
            return self._stem_relevance_request(*match.groups())
        match = re.fullmatch(r"/v1/jobs/([0-9a-f]{64})/notation/([0-9a-f]{64})(?:/([0-9a-f]{64})/png/([0-9a-f]{64}))?", self.path)
        if match:
            return self._local_notation_request(*match.groups())
        match = re.fullmatch(r"/v1/jobs/([0-9a-f]{64})(/transcript)?", self.path)
        if match:
            return self._job_request(match.group(1), "transcript" if match.group(2) else "status")
        return self._json(404, {"error": "not_found"})

    def _stem_relevance_request(self, job_id, window_sha256):
        token = self._source_token()
        if token is None:
            return
        service = self.server
        if service.dispatcher is None or service.dispatcher.notation is None:
            return self._json(503, {"error": "worker_unavailable"})
        if not service.relevance_slot.acquire(blocking=False):
            return self._json(429, {"error": "stem_relevance_busy"})
        try:
            guard = self._device_guard()
            result = service.relevance_retrieval.retrieve(
                service.runner, service.dispatcher.notation, token, job_id, window_sha256, guard=guard)
            if guard is not None and not guard():
                return self._json(401, {"error": "unauthorized"})
            return self._json(200, result)
        except (SourceError, QueueError) as error:
            return self._job_error(error)
        except (RuntimeError, ValueError, TypeError, KeyError, OSError, RecursionError, sqlite3.Error):
            return self._json(503, {"error": "stem_relevance_unavailable"})
        finally:
            service.relevance_slot.release()

    def _local_notation_request(self, job_id, window_sha256, candidate_id, image_id):
        token = self._source_token()
        if token is None:
            return
        service = self.server
        if service.dispatcher is None or service.dispatcher.notation is None:
            return self._json(503, {"error": "worker_unavailable"})
        if not service.visual_slot.acquire(blocking=False):
            return self._json(429, {"error": "notation_preview_busy"})
        try:
            guard = self._device_guard()
            result = service.local_notation_retrieval.retrieve(
                service.runner, service.dispatcher.notation, token, job_id, window_sha256,
                candidate_id=candidate_id, image_id=image_id, guard=guard,
                offer=service.dispatcher.offer_notation)
            if guard is not None and not guard():
                return self._json(401, {"error": "unauthorized"})
            if image_id is None:
                return self._json(200, result)
            self._preview_png(result)
        except (SourceError, QueueError) as error:
            return self._job_error(error)
        except (DeliveryError, NotationCacheError, RuntimeError, ValueError, TypeError,
                KeyError, OSError, RecursionError):
            return self._json(503, {"error": "notation_preview_unavailable"})
        finally:
            service.visual_slot.release()

    def _preview_png(self, result):
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(result)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(result)
        self.close_connection = True

    def _narrator_source_request(self, item_id, revision, start, end):
        from .narrator_source_publication import published_window, UNAVAILABLE
        token = self._source_token()
        if token is None:
            return
        service = self.server
        if not service.narrator_source_slot.acquire(blocking=False):
            return self._json(429, {"error": "narrator_source_busy"})
        try:
            guard = self._device_guard()
            result = published_window(service.config.data_dir, service.source, token,
                                      item_id, revision, start, end)
            if guard is not None and not guard():
                return self._json(401, {"error": "unauthorized"})
            return self._json(200, result)
        except SourceError as error:
            if error.code == UNAVAILABLE:
                return self._json(404, {"error": UNAVAILABLE})
            return self._job_error(error)
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error, RecursionError, AttributeError, OverflowError):
            return self._json(503, {"error": "narrator_source_invalid"})
        finally:
            service.narrator_source_slot.release()

    def _visual_request(self, item_id, revision, candidate_id, image_id, *, window_start=None):
        token = self._source_token()
        if token is None:
            return
        service = self.server
        if service.background is None:
            return self._json(503, {"error": "worker_unavailable"})
        if not service.visual_slot.acquire(blocking=False):
            return self._json(429, {"error": "notation_preview_busy" if window_start is not None else "visual_preview_busy"})
        try:
            guard = self._device_guard()
            retrieval = service.visual_retrieval if window_start is None else service.notation_retrieval
            options = {} if window_start is None else {"window_start": window_start}
            result = retrieval.retrieve(
                service.background.store, service.source, service.config.engine, token, item_id, revision,
                candidate_id=candidate_id, image_id=image_id, guard=guard, **options)
            if guard is not None and not guard():
                return self._json(401, {"error": "unauthorized"})
            if image_id is None:
                return self._json(200, result)
            self._preview_png(result)
        except (SourceError, QueueError) as error:
            return self._job_error(error)
        except (DeliveryError, ValueError, TypeError, KeyError, OSError, RecursionError):
            return self._json(503, {"error": "notation_preview_unavailable" if window_start is not None else "visual_preview_unavailable"})
        finally:
            service.visual_slot.release()

    def _manage_model(self, name, cancel=False):
        if not self._authorized():
            return self._json(401, {"error": "unauthorized"})
        if self._operator_authorized() and self.client_address[0] not in ("127.0.0.1", "::1"):
            return self._json(401, {"error": "unauthorized"})
        try:
            accepted = self.server.downloads.cancel(name) if cancel else self.server.downloads.start(name)
            return self._json(202 if accepted else 200, {"accepted": accepted, "models": self.server.downloads.inventory()})
        except ValueError:
            return self._json(400, {"error": "unsupported_model"})
        except DownloadError as error:
            return self._json(409, {"error": str(error)})
        except (OSError, RuntimeError):
            return self._json(503, {"error": "download_unavailable"})

    def do_POST(self):
        if self.path in (DISPLAY_ROOT + "/start", DISPLAY_ROOT + "/publish", DISPLAY_ROOT + "/stop", DISPLAY_ROOT + "/control", DISPLAY_ROOT + "/audio", DISPLAY_ROOT + "/audio-command", DISPLAY_ROOT + "/audio-report"):
            return self._display_request(self.path.rsplit("/", 1)[1])
        if self.path == "/workbench" or self.path.startswith("/workbench/"):
            if self.server.workbench is None:
                return self._json(404, {"error": "not_found"})
            return self.server.workbench.handle(self, "POST")
        match = re.fullmatch(r"/v1/models/(base|small)/qualify", self.path)
        if match:
            if not self._authorized() or (self._operator_authorized() and self.client_address[0] not in ("127.0.0.1", "::1")):
                return self._json(401, {"error": "unauthorized"})
            if self.server.qualification is None:
                return self._json(503, {"error": "qualification_unavailable"})
            try:
                accepted = self.server.qualification.retry(match.group(1))
                self.server.dispatcher.wake()
                return self._json(202 if accepted else 200, {"accepted": accepted})
            except QueueError as error:
                return self._job_error(error)
        match = re.fullmatch(r"/v1/models/([a-z0-9-]{1,32})/(download|cancel)", self.path)
        if match:
            return self._manage_model(match.group(1), match.group(2) == "cancel")
        if self.path in ("/v1/pairing/issue", "/v1/pairing/redeem", "/v1/pairing/revoke-all"):
            return self._pairing_request()
        if not self._authorized():
            return self._json(401, {"error": "unauthorized"})
        if self.path == ROOT + "/issue":
            if not self._summary_admin_authorized():
                return self._json(401, {"error": "unauthorized"})
            manager = self.server.summary_management
            if not manager.lock.acquire(blocking=False):
                return self._json(429, {"error": "summary_busy"})
            try:
                return self._json(200, manager.issue())
            finally:
                manager.lock.release()
        if self.path in (ROOT + "/redeem", ROOT + "/discover", ROOT + "/test-candidate",
                         ROOT + "/save", ROOT + "/disable", ROOT + "/cancel", ROOT + "/forget-lobo",
                         ROOT + "/open", ROOT + "/policy"):
            return self._summary_management(self.path.rsplit("/", 1)[1])
        if self.path in ("/v1/admin/summary-provider/models", "/v1/admin/summary-provider/test"):
            return self._summary_admin_probe(self.path.endswith("/models"))
        if self.path == "/v1/section-plan":
            return self._section_plan_request()
        if self.path == "/v1/concept-elaboration/stream":
            return self._section_visualization_request(concepts=True, elaboration=True, streaming=True)
        if self.path == "/v1/concept-elaboration":
            return self._section_visualization_request(concepts=True, elaboration=True)
        if self.path in ("/v1/section-diagrams", "/v1/section-concepts"):
            return self._section_visualization_request(concepts=self.path == "/v1/section-concepts")
        if self.path == "/v1/summaries":
            return self._summary_request()
        if self.path == "/v1/recaps":
            return self._summary_request(recap=True)
        if self.path == "/v1/cumulative-recaps":
            return self._summary_request(cumulative=True)
        if self.path == "/v1/background":
            return self._background_request("submit")
        match = re.fullmatch(r"/v1/background/([0-9a-f]{64})/(resume|pause|cancel|discard|reauthorize)", self.path)
        if match:
            return self._background_request(match.group(2), match.group(1))
        if self.path != "/v1/jobs":
            return self._json(404, {"error": "not_found"})
        token = self._source_token()
        if token is None:
            return
        reason = self.server.readiness()
        if reason:
            return self._json(503, {"error": reason})
        try:
            body = self._body()
            required = {"source_id", "item_id", "audio_revision", "start_ms", "end_ms"}
            if not isinstance(body, dict) or not required <= body.keys() or body.keys() - required - {"retry"}:
                raise ValueError("invalid_request")
            identity = AudioIdentity(body["source_id"], body["item_id"], body["audio_revision"])
            if type(body.get("retry", False)) is not bool:
                raise ValueError("invalid_request")
            job = self.server.runner.submit(identity.item_id, token, body["start_ms"], body["end_ms"],
                                            identity.audio_revision, identity.source_id)
            job, accepted = self.server.dispatcher.schedule(job, token, body.get("retry", False),
                                                            guard=self._device_guard())
            return self._json(202 if accepted else 200, self._status(job))
        except TimeoutError:
            return self._json(408, {"error": "request_timeout"})
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return self._json(400, {"error": "invalid_request"})
        except (SourceError, QueueError) as error:
            return self._job_error(error)

    def do_DELETE(self):
        if self.path == "/workbench" or self.path.startswith("/workbench/"):
            if self.server.workbench is None:
                return self._json(404, {"error": "not_found"})
            return self.server.workbench.handle(self, "DELETE")
        if not self._authorized():
            return self._json(401, {"error": "unauthorized"})
        match = re.fullmatch(r"/v1/jobs/([0-9a-f]{64})", self.path)
        if not match:
            return self._json(404, {"error": "not_found"})
        return self._job_request(match.group(1), "cancel")

    def _section_plan_request(self):
        token = self._source_token()
        if token is None:
            return
        service = self.server
        if service.runner is None:
            return self._json(503, {"error": "worker_unavailable"})
        try:
            request = SectionPlanRequest.parse(self._body())
        except TimeoutError:
            return self._json(408, {"error": "request_timeout"})
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return self._json(400, {"error": "invalid_request"})
        if not service.section_plan_slot.acquire(blocking=False):
            return self._json(429, {"error": "section_plan_busy"})
        try:
            result = section_plan(request, token, service.runner, self._device_guard())
        except (SourceError, QueueError) as error:
            return self._job_error(error)
        except SummaryError as error:
            return self._json(error.status, {"error": error.code})
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return self._json(400, {"error": "invalid_request"})
        finally:
            service.section_plan_slot.release()
        return self._json(200, result)

    def _summary_management(self, action):
        if self._operator_authorized():
            return self._json(401, {"error": "paired_device_required"})
        guard = self._device_guard()
        if guard is None or not guard():
            return self._json(401, {"error": "unauthorized"})
        device = self.headers["Authorization"][7:]
        values = self.headers.get_all(ADMIN_HEADER) or []
        if action not in ("redeem", "open") and (len(values) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{43}", values[0])):
            return self._json(401, {"error": "summary_admin_unavailable"})
        service = self.server
        manager = service.summary_management
        if not service.summary_slot.acquire_foreground():
            return self._json(429, {"error": "summary_busy"})
        try:
            if action == "status":
                body = {}
            else:
                body = self._body()
                if not isinstance(body, dict):
                    raise ValueError()
            if action == "redeem":
                if set(body) != {"code"}:
                    raise ValueError()
                result = manager.redeem(body["code"], device)
            elif action == "open":
                if body:
                    raise ValueError()
                result = manager.open_session(device, guard)
            else:
                result = manager.execute("test" if action == "test-candidate" else action,
                    body, values[0], device, guard, service.config.summary_provider, service.activate_summary_provider)
                if action == "status":
                    result["storage_error"] = service.summary_settings_error
            return self._json(200, result)
        except ManagementError as error:
            return self._json(error.status, {"error": str(error)})
        except SummaryProviderError as error:
            code = str(error)
            if code not in ("provider_authentication", "provider_rate_limited", "provider_http_error",
                            "provider_unavailable", "provider_timeout", "response_too_large",
                            "invalid_response", "invalid_completion"):
                code = "provider_unavailable"
            return self._json(504 if code == "provider_timeout" else 502, {"error": code})
        except TimeoutError:
            return self._json(408, {"error": "request_timeout"})
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return self._json(400, {"error": "invalid_request"})
        except OSError:
            return self._json(503, {"error": "summary_settings_unavailable"})
        finally:
            service.summary_slot.release()

    def _summary_admin_authorized(self):
        return self.client_address[0] in ("127.0.0.1", "::1") and self._operator_authorized()

    def _summary_admin_probe(self, models):
        if not self._summary_admin_authorized():
            return self._json(401, {"error": "unauthorized"})
        service = self.server
        if not service.summary_slot.acquire_foreground():
            return self._json(429, {"error": "summary_busy"})
        try:
            if service.summary_provider is None:
                return self._json(503, {"error": "summary_provider_not_configured"})
            start = time.monotonic()
            if models:
                result = {"models": service.summary_provider.models()}
            else:
                service.summary_provider.complete("Summarize the supplied text in one sentence.",
                    "Regular aerobic exercise improves cardiovascular fitness.")
                result = {"ok": True, "model": service.config.summary_provider.model,
                          "elapsed_ms": round((time.monotonic() - start) * 1000)}
            return self._json(200, result)
        except SummaryProviderError as error:
            code = str(error)
            if code not in ("provider_authentication", "provider_rate_limited", "provider_http_error",
                            "provider_unavailable", "provider_timeout", "response_too_large",
                            "invalid_response", "invalid_completion"):
                code = "provider_unavailable"
            return self._json(504 if code == "provider_timeout" else 502, {"error": code})
        finally:
            service.summary_slot.release()

    def _summary_request(self, recap=False, cumulative=False):
        token = self._source_token()
        if token is None:
            return
        service = self.server
        if service.summary_provider is None:
            return self._json(503, {"error": "summary_provider_not_configured"})
        if service.runner is None or service.dispatcher is None:
            return self._json(503, {"error": "worker_unavailable"})
        try:
            request_type = CumulativeRecapRequest if cumulative else RecapRequest if recap else SummaryRequest
            request = request_type.parse(self._body())
        except TimeoutError:
            return self._json(408, {"error": "request_timeout"})
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return self._json(400, {"error": "invalid_request"})
        if not service.summary_slot.acquire_foreground():
            return self._json(429, {"error": "summary_busy"})
        try:
            if service.summary_provider is None:
                return self._json(503, {"error": "summary_provider_not_configured"})
            if cumulative:
                result = cumulative_recap(request, token, service.runner,
                                          service.summary_provider, service.config.summary_provider,
                                          self._device_guard(), cache=service.summary_cache,
                                          source_url=service.config.source.base_url)
            else:
                result = generate_summary(request, token, service.runner, service.dispatcher,
                                          service.summary_provider, service.config.summary_provider,
                                          service.readiness, self._device_guard(), cache=service.summary_cache,
                                          source_url=service.config.source.base_url)
        except (SourceError, QueueError) as error:
            return self._job_error(error)
        except SummaryError as error:
            return self._json(error.status, {"error": error.code})
        except SummaryCacheError:
            return self._json(503, {"error": "summary_cache_unavailable"})
        except SummaryProviderError as error:
            code = str(error)
            if code not in ("provider_authentication", "provider_rate_limited", "provider_http_error",
                            "provider_unavailable", "provider_timeout", "response_too_large",
                            "invalid_response", "invalid_completion"):
                code = "provider_unavailable"
            return self._json(504 if code == "provider_timeout" else 502, {"error": code})
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return self._json(400, {"error": "invalid_request"})
        finally:
            service.summary_slot.release()
        status = 409 if result["state"] == "missing_transcript" else (
            202 if result["state"] in ("pending_transcript", "pending_summary") else 200)
        return self._json(status, result)

    def _elaboration_event(self, value):
        self.wfile.write(json.dumps(value, separators=(",", ":")).encode("utf-8") + b"\n")
        self.wfile.flush()

    def _elaboration_delta(self, request, delta):
        if not getattr(self, "_elaboration_stream_started", False):
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self._elaboration_stream_started = True
            self._elaboration_event(request.response(state="streaming"))
        self._elaboration_event({"state": "delta", "text": delta})

    def _section_visualization_request(self, concepts, elaboration=False, streaming=False):
        token = self._source_token()
        if token is None:
            return
        service = self.server
        guard = self._device_guard()
        if service.runner is None:
            return self._json(503, {"error": "worker_unavailable"})
        try:
            request_type = ElaborationRequest if elaboration else (ConceptRequest if concepts else DiagramRequest)
            request = request_type.parse(self._body())
        except TimeoutError:
            return self._json(408, {"error": "request_timeout"})
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return self._json(400, {"error": "invalid_request"})
        if not service.summary_slot.acquire_diagram():
            try:
                authorize_interval(request.section, token, service.runner, guard)
            except SourceError as error:
                return self._job_error(error)
            except (ValueError, TypeError, UnicodeError, RecursionError):
                return self._json(400, {"error": "invalid_request"})
            return self._json(202, request.response(state="deferred", retry_after_seconds=3))
        try:
            provider = service.summary_provider
            config = service.config.summary_provider
            if provider is None or config is None:
                return self._json(503, {"error": "summary_provider_not_configured"})
            options = dict(
                summary_cache=service.summary_cache, source_url=service.config.source.base_url,
                provider_current=lambda: service.summary_provider is provider and service.config.summary_provider is config,
                dispatch_allowed=service.summary_slot.diagram_dispatch_allowed)
            if elaboration:
                result = generate_elaboration(request, token, service.runner, provider, config, guard,
                                              concept_cache=service.concept_cache,
                                              on_delta=(lambda delta: self._elaboration_delta(request, delta)) if streaming else None,
                                              **options)
            elif concepts:
                result = generate_concepts(request, token, service.runner, provider, config, guard,
                                           concept_cache=service.concept_cache, **options)
            else:
                result = generate_diagram(request, token, service.runner, provider, config, guard,
                                          diagram_cache=service.diagram_cache, **options)
        except (SourceError, QueueError) as error:
            return self._job_error(error)
        except SummaryError as error:
            return self._json(error.status, {"error": error.code})
        except SummaryCacheError:
            return self._json(503, {"error": "concept_cache_unavailable" if concepts else "diagram_cache_unavailable"})
        except SummaryProviderError as error:
            code = str(error)
            if code not in ("provider_authentication", "provider_rate_limited", "provider_http_error",
                            "provider_unavailable", "provider_timeout", "response_too_large",
                            "invalid_response", "invalid_completion"):
                code = "provider_unavailable"
            return self._json(504 if code == "provider_timeout" else 502, {"error": code})
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return self._json(400, {"error": "invalid_request"})
        finally:
            service.summary_slot.release()
        return self._json(202 if result["state"] == "deferred" else 200, result)

    def _background_request(self, action, identifier=None):
        token = self._source_token()
        if token is None:
            return
        background = self.server.background
        if background is None:
            return self._json(503, {"error": "worker_unavailable"})
        try:
            leases = self.headers.get_all("X-FitBaus-Background-Lease") or []
            refreshes = self.headers.get_all("X-FitBaus-Background-Refresh") or []
            operator = self._operator_authorized()
            guard = self._device_guard()
            if leases or refreshes:
                if operator and self.client_address[0] not in ("127.0.0.1", "::1"):
                    return self._json(401, {"error": "unauthorized"})
                if leases and not operator:
                    return self._json(401, {"error": "unauthorized"})
                if action not in ("submit", "resume") or leases not in ([], ["24h"]) or len(refreshes) > 1 or (
                        refreshes and not valid_bearer(refreshes[0])):
                    raise ValueError("invalid_request")
            refresh = refreshes[0] if refreshes else None
            if action == "submit":
                body = self._body()
                required = {"source_id", "item_id", "audio_revision", "model"}
                if not isinstance(body, dict) or not required <= body.keys() or body.keys() - required - {"start_ms"}:
                    raise ValueError("invalid_request")
                identity = AudioIdentity(body["source_id"], body["item_id"], body["audio_revision"])
                result = background.submit(identity, body["model"], token, body.get("start_ms", 0),
                                           refresh=refresh, guard=guard)
            elif action == "list":
                manifest = background.runner.source.manifest(identifier, token)
                result = {"jobs": [background.status(job) for job in background.store.for_item(
                    manifest.identity.source_id, manifest.identity.item_id)],
                    "superior_transcript": background.store.superior_for_item(manifest, background.config)}
            elif action == "status":
                job = background.store.get(identifier)
                background.authorize(job, token, exact=False)
                result = background.status(job)
            else:
                result = background.action(identifier, token, action, refresh=refresh, guard=guard)
            self.server.dispatcher.wake()
            return self._json(202 if action in ("submit", "resume", "reauthorize") and
                              result.get("state") in ("queued", "processing", "waiting_resources") else 200, result)
        except TimeoutError:
            return self._json(408, {"error": "request_timeout"})
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return self._json(400, {"error": "invalid_request"})
        except (SourceError, QueueError) as error:
            return self._job_error(error)

    def _body(self, *, max_bytes=4096):
        if self.headers.get_all("Transfer-Encoding"):
            raise ValueError("invalid_request")
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1," + str(len(str(max_bytes))) + r"}", lengths[0]):
            raise ValueError("invalid_request")
        length = int(lengths[0])
        if not 1 <= length <= max_bytes or self.headers.get_content_type() != "application/json":
            raise ValueError("invalid_request")
        payload = self.rfile.read(length)
        if len(payload) != length:
            raise ValueError("invalid_request")
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate_key")
                result[key] = value
            return result
        return json.loads(payload.decode("utf-8"), object_pairs_hook=unique)

    def _source_token(self):
        if self.server.source is None:
            self._json(503, {"error": "source_not_configured"})
            return None
        tokens = self.headers.get_all("X-Audiobookshelf-Token") or []
        if len(tokens) != 1 or not valid_bearer(tokens[0]):
            self._json(401, {"error": "source_credential_required"})
            return None
        return tokens[0]

    def _status(self, job):
        spec = job.spec
        return {
            "job_id": spec.id, "source_id": spec.identity.source_id,
            "item_id": spec.identity.item_id, "audio_revision": spec.identity.audio_revision,
            "start_ms": spec.start_ms, "end_ms": spec.end_ms, "profile": spec.profile,
            "state": job.state, "dispatch": self.server.dispatcher.dispatch_state(job),
            "prepared": isinstance(spec, PreparedSpec),
            "attempts": job.attempts, "max_attempts": MAX_ATTEMPTS, "error": job.error,
        }

    def _job_request(self, job_id, action):
        token = self._source_token()
        if token is None:
            return
        try:
            if action == "cancel":
                active = self.server.dispatcher.cancel(job_id, token)
                if active:
                    return self._json(202, {"job_id": job_id, "cancel_requested": True})
                return self._json(200, {"job_id": job_id, "cancelled": True})
            if action == "transcript":
                guard = self._device_guard()
                result = self.server.runner.result(
                    job_id, token, on_ready=lambda job, duration: self.server.dispatcher.offer_notation(
                        job, duration, guard))
                return self._json(200, result)
            return self._json(200, self._status(self.server.runner.status(job_id, token)))
        except (SourceError, QueueError) as error:
            return self._job_error(error)

    def _job_error(self, error):
        code = str(error)
        statuses = {
            "unauthorized": 401, "forbidden": 403, "not_found": 404, "job_not_found": 404,
            "stale_revision": 409, "profile_changed": 409, "job_not_ready": 409,
            "visual_not_found": 404, "visual_candidate_changed": 409,
            "notation_not_found": 404, "notation_candidate_changed": 409,
            "job_not_cancellable": 409, "queue_full": 429, "worker_busy": 503,
            "worker_unavailable": 503, "queue_storage_error": 503,
            "background_not_found": 404, "background_full": 429, "background_storage_full": 409,
            "background_not_discardable": 409, "background_busy": 409,
            "superior_transcript_available": 409, "external_transcript_read_only": 409,
            "background_storage_error": 503, "background_disk_full": 409, "model_not_prepared": 409,
            "model_not_qualified": 409, "resource_unavailable": 503, "qualification_unavailable": 503,
        }
        return self._json(statuses.get(code, 502), {"error": code})

    def _manifest(self, item_id):
        source = self.server.source
        if source is None:
            return self._json(503, {"error": "source_not_configured"})
        tokens = self.headers.get_all("X-Audiobookshelf-Token") or []
        if len(tokens) != 1 or not valid_bearer(tokens[0]):
            return self._json(401, {"error": "source_credential_required"})
        try:
            manifest = source.manifest(item_id, tokens[0])
        except SourceError as error:
            status = {"unauthorized": 401, "forbidden": 403, "not_found": 404}.get(error.code, 502)
            return self._json(status, {"error": error.code})
        return self._json(200, manifest.to_json())
