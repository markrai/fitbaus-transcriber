import argparse
from copy import copy
import json
import os
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from subprocess import TimeoutExpired
import threading
import time
import webbrowser

from contextlib import contextmanager

from .abs_auth import authenticate, getpass, LocalLibrary, LocalAuthError, validated_credentials
from .remembered_auth import RememberedLogin, CredentialStorageError
from . import connection_settings
from transcriber.audiobookshelf import Audiobookshelf, SourceConfig, valid_bearer
from .gpu_batch import BatchGpuEngine as GpuEngine, GpuBatchError
from transcriber.gpu_ownership import GpuOwnershipError
from .coordinator import TranscriberServer, process_book, ROOT, atomic_json, SourceError, WorkbenchError, require_ffmpeg, preview_alignment, preview_visual_timing, prepare_enrichment
from transcriber.enrichment.epub_alignment import AlignmentError
from transcriber.enrichment.epub_inventory import EpubError
from transcriber.enrichment.epub_enrichment import EnrichmentError
from transcriber.enrichment.epub_delivery import DeliveryError, prepare_delivery
from transcriber.enrichment.companions import CompanionError, choose_epub
from .visual_review import VisualReview, ReviewError, stage_retained_delivery
from .narrator import NarratorWorkbench, NarratorUIError, MAX_UPLOAD_BYTES, read_config
from . import audiobook_delivery_worker, audiobook_derived_delivery, narrator_auto_source
from . import audiobook_api_delivery as api_delivery
from .web_assets import render_local_workbench


class WorkbenchSelectionError(ValueError):
    pass


class WorkbenchBusyError(ValueError):
    pass


class Workbench:
    def __init__(self, library, server, profile, root, narrator=None, *, transcription_error=None):
        self.library = library
        self.server = server
        self.profile = profile
        self.root = root
        self.transcription_error = transcription_error
        self.review = None
        self.engine = None
        if transcription_error is None:
            root.mkdir(parents=True, exist_ok=True)
            self.review = VisualReview(root)
            self.engine = GpuEngine(profile.rsplit(":", 1)[1])
        self.narrator = narrator if narrator is not None else NarratorWorkbench()
        self.lock = threading.Lock()
        self.catalog = {}
        self.jobs = {}
        self.running = False
        self.gpu_error = None
        self.inspecting_epub = False
        self.history_path = root / "history.json"
        self.history = (json.loads(self.history_path.read_text("ascii"))
                        if transcription_error is None and self.history_path.exists() else {})

    def require_transcription(self):
        if self.transcription_error is not None:
            raise LocalAuthError(self.transcription_error, 503)

    def books(self):
        books = self.library.books()
        with self.lock:
            self.catalog = {book["id"]: book for book in books}
            return [{**book, "previously_imported": book["id"] in self.history} for book in books]

    def companions(self, item):
        with self.lock:
            if item not in self.catalog:
                raise WorkbenchSelectionError("Unknown book; refresh the library")
        return {"item_id": item, "files": [row.public() for row in self.library.companions(item)]}

    def epub_inventory(self, item, file_id):
        return self.inspect_companion(item, lambda: self.library.epub_inventory(item, file_id), "spine")

    def epub_alignment(self, item, file_id):
        return self.inspect_companion(
            item, lambda: preview_alignment(self.library, self.profile, item, file_id, self.root), "anchors")

    def epub_assets(self, item, file_id):
        return self.inspect_companion(item, lambda: self.library.epub_assets(item, file_id), "assets", "occurrences")

    def epub_timing(self, item, file_id):
        return self.inspect_companion(
            item, lambda: preview_visual_timing(self.library, self.profile, item, file_id, self.root), "occurrences")

    def epub_enrichment(self, item, file_id):
        return self.inspect_companion(
            item, lambda: prepare_enrichment(self.library, self.profile, item, file_id, self.root))

    def inspect_companion(self, item, inspect, *private_fields):
        self.require_transcription()
        with self.lock:
            if not isinstance(item, str) or item not in self.catalog:
                raise WorkbenchSelectionError("Unknown book; refresh the library")
            if self.running or self.inspecting_epub:
                raise WorkbenchBusyError("Workbench is busy; wait for the current operation")
            self.inspecting_epub = True
        try:
            return {key: value for key, value in inspect().items() if key not in private_fields}
        finally:
            with self.lock:
                self.inspecting_epub = False

    def review_open(self, artifact_id):
        self.require_transcription()
        result = self.review.open(artifact_id)
        with self.lock:
            title = self.catalog.get(result["item_id"], {}).get("title")
        config = self.library.source.config
        source_id = result.pop("source_id")
        book_url = config.base_url + "/item/" + result["item_id"] if config.source_id == source_id else None
        return {**result, "title": title if book_url else None, "book_url": book_url}

    def stage_visuals(self, artifact_id):
        self.require_transcription()
        with self.lock:
            if self.running or self.inspecting_epub:
                raise WorkbenchBusyError("Workbench is busy; wait for the current operation")
            self.inspecting_epub = True
        try:
            return stage_retained_delivery(self.root, self.library, self.server, self.profile, artifact_id)
        finally:
            with self.lock:
                self.inspecting_epub = False

    def cover(self, item):
        with self.lock:
            if item not in self.catalog:
                raise WorkbenchSelectionError("Unknown book; refresh the library")
        return self.library.cover(item)

    def start(self, ids, include_ebook=True):
        self.require_transcription()
        if type(include_ebook) is not bool:
            raise ValueError("Invalid enrichment preference")
        with self.lock:
            if self.running or self.inspecting_epub:
                raise WorkbenchBusyError("Workbench is busy; wait for the current operation")
            if (not isinstance(ids, list) or not 1 <= len(ids) <= 32 or
                    any(not isinstance(item, str) or item not in self.catalog for item in ids) or
                    len(set(ids)) != len(ids)):
                raise ValueError("Select between 1 and 32 known books")
            try:
                self.engine.start()
            except (GpuOwnershipError, GpuBatchError) as error:
                raise WorkbenchBusyError(str(error)) from None
            self.gpu_error = None
            self.jobs = {item: {"title": self.catalog[item]["title"], "state": "Queued", "done": 0, "total": 0,
                                "enrichment_state": "Pending discovery" if include_ebook else "Disabled"}
                         for item in ids}
            self.running = True
        try:
            threading.Thread(target=self.run, args=(ids, include_ebook), daemon=False).start()
        except BaseException:
            try:
                self.engine.close()
            finally:
                with self.lock:
                    self.running = False
            raise

    def enrichment_update(self, item, state, **fields):
        with self.lock:
            self.jobs[item].update(enrichment_state=state, **fields)

    @staticmethod
    def enrichment_error(error):
        if isinstance(error, SourceError):
            return "Audiobookshelf: " + error.code
        if isinstance(error, (CompanionError, EpubError, AlignmentError, EnrichmentError, DeliveryError, ReviewError, WorkbenchError)):
            return str(error)
        return "Unexpected enrichment failure (" + type(error).__name__ + ")"

    def run(self, ids, include_ebook=True):
        try:
            for item in ids:
                def report(state, done, total):
                    with self.lock:
                        self.jobs[item].update(state=state, done=done, total=total)
                candidate = None
                if include_ebook:
                    self.enrichment_update(item, "Checking companion ebook")
                    try:
                        candidate = choose_epub(self.library.companions(item))
                        self.enrichment_update(item, "Enrichment begins after transcription" if candidate else "No supported EPUB")
                    except Exception as error:
                        self.enrichment_update(item, "Failed", enrichment_error=self.enrichment_error(error))
                try:
                    process_book(self.library, self.server, self.engine, self.profile, item, self.root, report)
                    with self.lock:
                        self.history[item] = True
                        atomic_json(self.history_path, self.history)
                except Exception as error:
                    with self.lock:
                        stage = self.jobs[item]["state"]
                        if isinstance(error, (WorkbenchError, GpuBatchError, GpuOwnershipError)):
                            detail = str(error)
                        elif isinstance(error, SourceError):
                            detail = "Audiobookshelf: " + error.code
                        elif isinstance(error, FileNotFoundError):
                            detail = "Required file or executable not found"
                        else:
                            detail = type(error).__name__
                        message = stage + ": " + detail
                        self.jobs[item].update(state="Failed", error=message)
                    print("Transcription failed: " + message, flush=True)
                    if candidate is not None:
                        self.enrichment_update(item, "Skipped: transcription failed")
                    continue
                if candidate is not None:
                    try:
                        self.enrichment_update(item, "Preparing enrichment")
                        artifact = prepare_enrichment(self.library, self.profile, item, candidate.file_id, self.root)
                        self.enrichment_update(item, "Rendering visuals", enrichment_artifact=artifact)
                        delivery = prepare_delivery(self.root, artifact["artifact_id"])
                        state = "Prepared locally" if delivery["candidate_count"] else "No synchronized visuals"
                        self.enrichment_update(item, state, delivery_candidate=delivery)
                        if delivery["candidate_count"]:
                            self.enrichment_update(item, "Staging visuals")
                            try:
                                staged = stage_retained_delivery(self.root, self.library, self.server, self.profile,
                                                                 delivery["artifact_id"], expected_item=item)
                                self.enrichment_update(item, "Staged on server", visual_stage=staged)
                            except Exception as error:
                                self.enrichment_update(item, "Visual staging failed", enrichment_error=self.enrichment_error(error))
                    except Exception as error:
                        message = self.enrichment_error(error)
                        self.enrichment_update(item, "Failed", enrichment_error=message)
                        print("Enrichment failed: " + message, flush=True)
        finally:
            failure = None
            try:
                self.engine.close()
            except (GpuOwnershipError, GpuBatchError) as error:
                failure = str(error)
                print("GPU worker cleanup failed: " + failure, flush=True)
            finally:
                with self.lock:
                    self.gpu_error = failure
                    self.running = False

    def status(self):
        with self.lock:
            value = {"running": self.running, "jobs": {k: dict(v) for k, v in self.jobs.items()}}
            if self.gpu_error:
                value["gpu_error"] = self.gpu_error
            return value


class LocalWorkbench:
    def __init__(self, args, root):
        self.args = args
        self.root = root
        self.narrator = NarratorWorkbench()
        self.lock = threading.Lock()
        self.connected = None
        self.connecting = False
        self.requests = 0
        self.configuration_error = None
        self.transcription_configuration_error = None
        if sys.platform == "darwin":
            self.transcription_configuration_error = "Local CUDA transcription is unavailable on macOS. Narrator uses native MLX."
        elif not args.server_url and (not args.ssh_host or not args.remote_dir):
            self.transcription_configuration_error = "Configure --server-url or --ssh-host and --remote-dir for transcription."
        self.explicit_abs_url = False
        self.connection_notice = ""
        try:
            if args.abs_url:
                self.args.abs_url = connection_settings.checked_url(args.abs_url)
                self.explicit_abs_url = True
            else:
                self.args.abs_url = connection_settings.load_url(root)
        except (OSError, ValueError, TypeError, RecursionError):
            self.args.abs_url = None
            self.connection_notice = "The previous Audiobookshelf address is invalid or unreadable. Enter it again to connect."
        if not self.args.abs_url:
            self.configuration_error = "Enter your Audiobookshelf server address to connect."
        self.remembered_login = RememberedLogin(self.args)
        self.remember_notice = ""

    def address_locked(self):
        return bool(self.args.abs_url and (self.explicit_abs_url or self.args.server_url
                    or self.args.ssh_host or self.args.remote_dir or self.connected is not None
                    or self.remembered_login.exists()))

    def remember_available(self):
        if self.args.abs_url:
            return self.remembered_login.available
        local = os.environ.get("LOCALAPPDATA")
        return sys.platform == "darwin" or (os.name == "nt" and bool(local) and Path(local).is_absolute())

    def restore_login(self):
        if self.configuration_error:
            return
        try:
            credentials = self.remembered_login.load()
            if credentials is not None:
                self.login({**credentials, "remember": True}, restoring=True)
        except CredentialStorageError:
            with self.lock:
                self.remember_notice = "Saved login unavailable. Sign in again or forget the saved login."
        except LocalAuthError as error:
            with self.lock:
                self.remember_notice = "Automatic sign-in failed: " + str(error)

    def _busy(self):
        if self.connecting or self.requests:
            return True
        if self.connected is not None:
            with self.connected.lock:
                return self.connected.running or self.connected.inspecting_epub
        return False

    def _state(self):
        if self.connecting:
            return "connecting"
        if self.configuration_error:
            return "unconfigured"
        if self.connected is None:
            return "signed_out"
        return "expired" if self.connected.library.expired.is_set() else "connected"

    def status(self):
        with self.lock:
            state = self._state()
            value = self.connected.status() if self.connected is not None else {"running": False, "jobs": {}}
            if state != "connected" and not value["running"]:
                value = {"running": False, "jobs": {}}
            transcription_error = (self.connected.transcription_error if self.connected is not None
                                   else self.transcription_configuration_error)
            storage_failed = self.connected is not None and self.connected.library.storage_failed.is_set()
            notice = ("Connected, but the current session could not be saved. Automatic sign-in after restart may fail."
                      if storage_failed else self.remember_notice)
            value["auth"] = {"state": state, "configuration_error": self.configuration_error,
                             "transcription_ready": state == "connected" and transcription_error is None,
                             "transcription_error": transcription_error,
                             "insecure_http": bool(self.args.abs_url and self.args.abs_url.startswith("http://")),
                             "operator_token": bool(self.args.server_url), "can_change": not self._busy(),
                             "abs_url": self.args.abs_url or "",
                             "address_locked": self.address_locked(),
                             "connection_notice": self.connection_notice,
                             "remember_available": self.remember_available(),
                             "remembered": self.remembered_login.exists(),
                             "remember_notice": notice}
            return value

    @contextmanager
    def transcriber(self):
        with self.lock:
            if self._state() != "connected":
                raise LocalAuthError("Connect Audiobookshelf first.", 401)
            instance = self.connected
            self.requests += 1
        try:
            yield instance
        finally:
            with self.lock:
                self.requests -= 1

    def login(self, value, *, restoring=False):
        if not isinstance(value, dict):
            raise LocalAuthError("Invalid authentication request.", 400)
        remember = value.get("remember", False)
        if type(remember) is not bool:
            raise LocalAuthError("Invalid remember-login preference.", 400)
        supplied = {k: v for k, v in value.items() if k not in ("remember", "abs_url")}
        if restoring and "abs_url" in value:
            raise LocalAuthError("Invalid saved authentication request.", 400)
        if self.args.server_url and supplied.get("operator_token") == "":
            supplied.pop("operator_token")
        saved_session = restoring and supplied.get("method") == "session"
        refresh = None
        if saved_session:
            if "refresh" not in supplied:
                raise LocalAuthError("Invalid saved Audiobookshelf session.", 400)
            refresh = supplied.pop("refresh")
            if refresh is not None and not valid_bearer(refresh):
                raise LocalAuthError("Invalid saved Audiobookshelf session.", 400)
            supplied["method"] = "token"
        with self.lock:
            if self._busy():
                raise LocalAuthError("Wait for the current Transcriber operation to finish.", 409)
            if self._state() == "connected":
                raise LocalAuthError("Sign out before connecting another account.", 409)
            try:
                address = connection_settings.checked_url(value.get("abs_url", self.args.abs_url))
            except ValueError as error:
                raise LocalAuthError(str(error), 400) from None
            changed = address != self.args.abs_url
            if changed and self.address_locked():
                raise LocalAuthError("This workspace is bound to its current server. Sign out and forget the saved login first; for a configured transcription transport or launch address, use a separate workspace or change the launch configuration.", 409)
            candidate = copy(self.args)
            candidate.abs_url = address
            storage = RememberedLogin(candidate) if changed else self.remembered_login
            if remember and not storage.available:
                raise LocalAuthError("Remembering login requires macOS Keychain or Windows user protection.", 400)
            credentials = validated_credentials(supplied,
                                                bool(candidate.server_url and "operator_token" in supplied),
                                                address.startswith("http://"))
            self.connecting = True
        try:
            try:
                if credentials["method"] == "password":
                    library = LocalLibrary.login(address, "local",
                                                 credentials["username"], credentials["password"])
                else:
                    library = LocalLibrary(address, "local", credentials["token"], refresh)
                library.authorized(library.source.check_access)
            except SourceError as error:
                rejected = error.code in ("unauthorized", "forbidden", "login_rejected")
                if rejected:
                    message = "Audiobookshelf rejected the credentials or access."
                elif error.local_network:
                    message = ("Audiobookshelf is unreachable from this Mac (no route to host). If FitBaus was "
                               "started by its app or at login, allow it in System Settings > Privacy & Security "
                               "> Local Network; otherwise check the configured address and retry.")
                else:
                    message = "Audiobookshelf is unavailable. Check its configured address and retry."
                raise LocalAuthError(message, 401 if rejected else 502) from None
            except ValueError:
                raise LocalAuthError("Invalid Audiobookshelf credentials or configuration.", 400) from None
            instance = self.initialize_transcription(library, credentials)
            instance.source_transport = instance.server if instance.server is not None else self.source_transport(credentials)
            instance.source_connect_after = 0
            with self.lock:
                self.args.abs_url = address
                self.configuration_error = None
                self.remembered_login = storage
                self.connected = instance
                self.remember_notice = ""
                address_saved = True
                if not restoring:
                    try:
                        connection_settings.save_url(self.root, address)
                        self.connection_notice = ""
                    except (OSError, ValueError):
                        address_saved = False
                        self.connection_notice = "Connected, but the server address could not be saved. Automatic sign-in may not work after restart."
                if remember and (address_saved or self.explicit_abs_url):
                    library.remember(self.remembered_login, credentials)
                    if not library.renewable():
                        self.remember_notice = "Session saved without a refresh token; sign in again if it expires."
                elif not restoring and not remember:
                    try:
                        self.remembered_login.forget()
                    except CredentialStorageError:
                        self.remember_notice = "Connected, but the saved-login preference could not be applied. Use Sign out and forget to remove any previous saved login."
        finally:
            with self.lock:
                self.connecting = False

    def source_transport(self, credentials):
        try:
            if self.args.server_url and credentials.get("operator_token"):
                from .direct import DirectTranscriberServer
                return DirectTranscriberServer(self.args.server_url, credentials["operator_token"])
            if not self.args.server_url and self.args.ssh_host and self.args.remote_dir:
                return TranscriberServer(self.args.ssh_host, self.args.remote_dir)
        except (ValueError, TypeError):
            pass
        return None

    def source_connection(self, instance, now):
        if instance.server is not None:
            return instance.library, instance.server
        transport = getattr(instance, "source_transport", None)
        if transport is None or now < getattr(instance, "source_connect_after", 0):
            return None
        instance.source_connect_after = now + 60
        try:
            configuration = transport.configuration()
            source = Audiobookshelf(SourceConfig(configuration["source_id"], instance.library.source.config.base_url))
            library = SimpleNamespace(source=source, authorized=instance.library.authorized,
                                      get_json=instance.library.get_json)
            return library, transport
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, TimeoutExpired):
            return None

    def initialize_transcription(self, library, credentials):
        error = self.transcription_configuration_error
        if error is None:
            try:
                require_ffmpeg()
            except WorkbenchError:
                error = "FFmpeg is unavailable. Install it or restore PATH, then reconnect."
        if error is None:
            try:
                if self.args.server_url:
                    if not credentials.get("operator_token"):
                        raise ValueError("Missing operator credential")
                    from .direct import DirectTranscriberServer
                    destination = DirectTranscriberServer(self.args.server_url, credentials["operator_token"])
                else:
                    destination = TranscriberServer(self.args.ssh_host, self.args.remote_dir)
                config = destination.configuration()
                source = SourceConfig(config["source_id"], library.source.config.base_url)
                profile = config["profile"]
            except Exception:
                error = "Transcriber server unavailable. Check transport and operator access, then reconnect."
        if error is None:
            original = library.source.config
            try:
                library.source.config = source
                return Workbench(library, destination, profile, self.root, narrator=self.narrator)
            except Exception:
                library.source.config = original
                error = "Cannot open Transcriber workspace. Check local storage and configuration, then reconnect."
        return Workbench(library, None, None, self.root, narrator=self.narrator, transcription_error=error)

    def delivery_cycle(self):
        narrator = self.narrator
        try:
            with self.transcriber() as instance:
                if not narrator.delivery_lock.acquire(blocking=False):
                    return
                started = False
                try:
                    with narrator.lock:
                        if narrator.running:
                            return
                        config = read_config()
                        narrator.require_clean_storage(config)
                        now = int(time.time())
                        ordinary = audiobook_delivery_worker.candidates(config, now)
                        derived = audiobook_derived_delivery.due(config, now)
                        source_due = narrator_auto_source.due(config, now)
                        if not ordinary and not derived and not source_due:
                            return
                        narrator.running = started = True
                    result = audiobook_delivery_worker.tick(config, instance.library) if ordinary else None
                    completed = None
                    if not result and derived:
                        completed = audiobook_derived_delivery.tick(config, instance.library)
                        if completed:
                            from . import narrator_local_edition
                            with narrator.lock:
                                book = narrator.book
                                if book and book.get("job_id") == completed["parent_job_id"]:
                                    book["local_edition"] = narrator_local_edition.saved(book)
                    if not result and not completed and source_due:
                        connection = self.source_connection(instance, now)
                        if connection is not None:
                            narrator_auto_source.tick(config, *connection)
                    if result:
                        with narrator.lock:
                            book = narrator.book
                            if (book and book.get("job_id") == result["job_id"]
                                    and (book.get("assembled") or {}).get("book_id") == result["book_id"]):
                                book["delivery"] = "transferred" if result["state"] == "indexed" else result["state"]
                finally:
                    if started:
                        with narrator.lock:
                            narrator.running = False
                    narrator.delivery_lock.release()
        except (LocalAuthError, SourceError, OSError, ValueError, TypeError, KeyError, RecursionError):
            return

    def narrator_api_send(self, config, job, book_id, project_id, target, progress):
        with self.transcriber() as instance:
            return api_delivery.deliver_api(config, instance.library, job, book_id, project_id, target, progress)

    def logout(self):
        with self.lock:
            if self._busy():
                raise LocalAuthError("Wait for the current Transcriber operation to finish.", 409)
            library = self.connected.library if self.connected is not None else None
            refresh = library.logout_refresh() if library is not None else None
            unreadable = False
            if library is None and self.remembered_login.available:
                try:
                    saved = self.remembered_login.load()
                    if isinstance(saved, dict) and saved.get("method") == "session":
                        refresh = saved.get("refresh")
                        if refresh is not None and not valid_bearer(refresh):
                            refresh, unreadable = None, True
                except CredentialStorageError:
                    unreadable = True
            try:
                self.remembered_login.forget()
            except CredentialStorageError:
                raise LocalAuthError("Cannot remove the saved login. Check local credential storage.", 500) from None
            if library is not None:
                library.stop_remembering()
            self.connected = None
            self.connecting = True
            self.remember_notice = ""
        notice = ("Signed out locally and forgot the saved login. Server session could not be identified."
                  if unreadable else "Signed out locally. No renewable session to revoke; any supplied API key or access token remains valid until revoked or expired.")
        try:
            if refresh is not None:
                source = library.source if library is not None else Audiobookshelf(SourceConfig("local", self.args.abs_url))
                try:
                    source.logout_session(refresh)
                    notice = "Signed out locally. Audiobookshelf acknowledged logout of this session. Previously issued access tokens may remain valid until expiry."
                except (SourceError, ValueError, OSError):
                    notice = "Signed out locally and forgot the saved login. Audiobookshelf logout could not be confirmed; revoke the session on the server if needed."
        finally:
            with self.lock:
                self.remember_notice = notice
                self.connecting = False
        return notice


def load_static_assets():
    assets = {route: (kind + "; charset=utf-8", (Path(__file__).resolve().parent / "web" / path).read_bytes())
              for route, (path, kind) in {"/app.js": ("app.js", "text/javascript"),
                                          "/style.css": ("style.css", "text/css"),
                                          "/review": ("review.html", "text/html"),
                                          "/review.js": ("review.js", "text/javascript"),
                                          "/narrator.js": ("narrator.js", "text/javascript"),
                                          "/workbench.js": ("workbench.js", "text/javascript"),
                                          "/narrator-index.mjs": ("narrator-index.mjs", "text/javascript")}.items()}
    assets["/"] = ("text/html; charset=utf-8", render_local_workbench())
    assets["/narrator"] = ("text/html; charset=utf-8", render_local_workbench(narrator=True))
    return assets


class WorkbenchHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    allow_reuse_port = False

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def send(self, status, content_type, data):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def json(self, value, status=200):
        self.send(status, "application/json", json.dumps(value, ensure_ascii=True).encode("ascii"))

    def valid_host(self):
        return self.headers.get_all("Host") == [self.server.host]

    def do_GET(self):
        if not self.valid_host():
            return self.json({"error": "Invalid host"}, 403)
        try:
            if self.path in ("/", "/app.js", "/style.css", "/review", "/review.js", "/narrator", "/narrator.js", "/workbench.js", "/narrator-index.mjs"):
                kind, raw = self.server.static_assets[self.path]
                self.send(200, kind, raw)
            elif self.path.startswith("/api/narrator/"):
                self.narrator_get()
            elif self.path == "/api/status":
                self.json(self.server.workbench.status())
            elif (self.path == "/api/books" or self.path.startswith(("/api/review/image/", "/api/companions/", "/api/cover/"))):
                with self.server.workbench.transcriber() as workbench:
                    self.transcriber_get(workbench)
            else:
                self.json({"error": "Unknown workbench route; restart the application after updating"}, 404)
        except LocalAuthError as error:
            self.json({"error": str(error)}, error.status)
        except Exception:
            self.json({"error": "Request failed; check Audiobookshelf access"}, 502)

    def transcriber_get(self, workbench):
        if self.path.startswith("/api/review/image/"):
            if isinstance(workbench, Workbench):
                workbench.require_transcription()
            try:
                artifact, digest = self.path.removeprefix("/api/review/image/").split("/")
                self.send(200, "image/png", workbench.review.image(artifact, digest))
            except (ReviewError, ValueError):
                self.json({"error": "Review image unavailable"}, 404)
        elif self.path == "/api/books":
            self.json(workbench.books())
        elif self.path.startswith("/api/companions/"):
            try:
                self.json(workbench.companions(self.path.removeprefix("/api/companions/")))
            except SourceError as error:
                self.json({"error": "Audiobookshelf: " + error.code}, 502)
            except CompanionError as error:
                self.json({"error": str(error)}, 422)
            except ValueError:
                self.json({"error": "Invalid or unknown book selection or source response"}, 400)
            except Exception as error:
                print("Companion discovery failed: " + type(error).__name__, flush=True)
                self.json({"error": "Unexpected companion discovery failure (" + type(error).__name__ + ")"}, 500)
        elif self.path.startswith("/api/cover/"):
            kind, cover = workbench.cover(self.path.removeprefix("/api/cover/"))
            self.send(200, kind, cover)
        else:
            self.json({"error": "Unknown workbench route; restart the application after updating"}, 404)

    def narrator_get(self):
        narrator = self.server.workbench.narrator
        try:
            if self.path == "/api/narrator/status":
                self.json(narrator.status())
            elif self.path == "/api/narrator/library":
                self.json(narrator.library())
            elif self.path == "/api/narrator/collection":
                self.json(narrator.collection())
            elif self.path == "/api/narrator/destinations":
                with self.server.workbench.transcriber() as instance:
                    rows, upload = api_delivery.library_access(instance.library)
                    self.json({"destinations": [{"key": row["key"], "label": row["label"]} for row in rows] if upload else [],
                               "readable_keys": [row["key"] for row in rows]})
            elif self.path == "/api/narrator/projects":
                self.json(narrator.projects())
            elif self.path.startswith("/api/narrator/section/"):
                digest, index = self.path.removeprefix("/api/narrator/section/").split("/")
                self.json(narrator.section(digest, int(index)))
            elif self.path.startswith("/api/narrator/audio/"):
                job, index = self.path.removeprefix("/api/narrator/audio/").split("/")
                self.send(200, "audio/wav", narrator.audio(job, int(index)))
            elif self.path.startswith("/api/narrator/review/"):
                job, index = self.path.removeprefix("/api/narrator/review/").split("/")
                self.json(narrator.review_detail(job, int(index)))
            elif self.path.startswith("/api/narrator/attempt/"):
                job, index, piece, attempt = self.path.removeprefix("/api/narrator/attempt/").split("/")
                self.send(200, "audio/wav", narrator.attempt_audio(job, int(index), int(piece), int(attempt)))
            elif self.path.startswith("/api/narrator/cover/"):
                raw, media = narrator.cover_image(self.path.removeprefix("/api/narrator/cover/"))
                self.send(200, media, raw)
            elif self.path.startswith("/api/narrator/experimental-preview/"):
                job, preview_id, kind = self.path.removeprefix("/api/narrator/experimental-preview/").split("/")
                if kind == "audio":
                    stream, size = narrator.open_experimental_preview(job, preview_id)
                    with stream:
                        self.send_audiobook_stream(stream, size)
                elif kind == "notes":
                    self.send(200, "text/plain; charset=utf-8", narrator.experimental_preview_notes(job, preview_id))
                else:
                    self.json({"error": "Unknown experimental preview resource"}, 404)
            elif self.path.startswith("/api/narrator/local-edition/"):
                job, identity = self.path.removeprefix("/api/narrator/local-edition/").split("/")
                stream, size = narrator.open_local_edition(job, identity)
                with stream:
                    self.send_audiobook_stream(stream, size)
            elif self.path.startswith("/api/narrator/audiobook/"):
                job = self.path.removeprefix("/api/narrator/audiobook/")
                stream, size = narrator.open_audiobook(job)
                with stream:
                    self.send_audiobook_stream(stream, size)
            else:
                self.json({"error": "Unknown Narrator route"}, 404)
        except NarratorUIError as error:
            self.json({"error": str(error)}, error.status)
        except SourceError:
            self.json({"error": "Audiobookshelf destination discovery failed; check sign-in and upload permission"}, 502)
        except (ValueError, TypeError, KeyError, OSError):
            self.json({"error": "Invalid or unavailable Narrator resource"}, 404)

    def send_audiobook_stream(self, stream, size):
        start, end = 0, size - 1
        status = 200
        requested = self.headers.get("Range")
        if requested:
            import re
            match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", requested)
            if match and (match[1] or match[2]):
                if match[1]:
                    start = int(match[1])
                    end = min(end, int(match[2])) if match[2] else end
                else:
                    start = max(0, size - int(match[2]))
                status = 206
            if status != 206 or not 0 <= start <= end < size:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        self.send_response(status)
        self.send_header("Content-Type", "audio/mp4")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        stream.seek(start)
        remaining = end - start + 1
        try:
            while remaining:
                chunk = stream.read(min(remaining, 1024 * 1024))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def narrator_post(self):
        if (not self.valid_host() or self.headers.get_all("Origin") != ["http://" + self.server.host]
                or self.headers.get("Transfer-Encoding") is not None):
            return self.json({"error": "Request rejected"}, 403)
        upload = self.path == "/api/narrator/upload"
        if not upload and self.path not in ("/api/narrator/start", "/api/narrator/create",
                                            "/api/narrator/pause", "/api/narrator/resume",
                                            "/api/narrator/cancel", "/api/narrator/restore-project", "/api/narrator/deliver",
                                            "/api/narrator/clear-source",
                                            "/api/narrator/check-index", "/api/narrator/storage", "/api/narrator/source-publication",
                                            "/api/narrator/review-accept", "/api/narrator/review-regenerate",
                                            "/api/narrator/review-continue", "/api/narrator/experimental-preview",
                                            "/api/narrator/local-edition-prepare", "/api/narrator/local-edition-build",
                                            "/api/narrator/local-edition-deliver"):
            return self.json({"error": "Unknown Narrator route"}, 404)
        kind = "application/octet-stream" if upload else "application/json"
        if self.headers.get_content_type() != kind:
            return self.json({"error": "Invalid request content type"}, 415)
        try:
            lengths = self.headers.get_all("Content-Length")
            if not lengths or len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
                raise ValueError()
            size = int(lengths[0])
            if not 0 < size <= (MAX_UPLOAD_BYTES if upload else 32768 if self.path == "/api/narrator/create" else 4096):
                return self.json({"error": "Narrator request exceeds size limit"}, 413)
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError()
            narrator = self.server.workbench.narrator
            if upload:
                self.json(narrator.prepare(raw))
            elif self.path == "/api/narrator/start":
                narrator.start(json.loads(raw))
                self.json({"accepted": True}, 202)
            elif self.path == "/api/narrator/create":
                value = json.loads(raw)
                if isinstance(value, dict) and "api_destination" in value:
                    key = value.pop("api_destination")
                    with self.server.workbench.transcriber() as instance:
                        target = api_delivery.resolve_destination(instance.library, key)
                        narrator.create(value, api_target=target, api_sender=self.server.workbench.narrator_api_send)
                else:
                    narrator.create(value)
                self.json({"accepted": True}, 202)
            elif self.path == "/api/narrator/deliver":
                value = json.loads(raw)
                if isinstance(value, dict) and "api_destination" in value:
                    key = value.pop("api_destination")
                    with self.server.workbench.transcriber() as instance:
                        target = api_delivery.resolve_destination(instance.library, key)
                        self.json(narrator.deliver_api(instance.library, value, target))
                else:
                    self.json(narrator.deliver(value))
            elif self.path == "/api/narrator/check-index":
                with self.server.workbench.transcriber() as instance:
                    self.json(narrator.check_index(instance.library, json.loads(raw)))
            elif self.path == "/api/narrator/clear-source":
                self.json(narrator.clear_source(json.loads(raw)))
            elif self.path == "/api/narrator/restore-project":
                self.json(narrator.restore_project(json.loads(raw)))
            elif self.path == "/api/narrator/source-publication":
                self.json(narrator.resolve_source_publication(json.loads(raw)))
            elif self.path == "/api/narrator/storage":
                value = json.loads(raw)
                if isinstance(value, dict) and value.get("action") == "delete" and value.get("kind") == "release":
                    with self.server.workbench.transcriber() as instance:
                        self.json(narrator.storage_cleanup(value, library=instance.library))
                else:
                    self.json(narrator.storage_cleanup(value))
            elif self.path == "/api/narrator/review-accept":
                self.json(narrator.accept_passage(json.loads(raw)))
            elif self.path == "/api/narrator/review-regenerate":
                self.json(narrator.regenerate_passage(json.loads(raw)))
            elif self.path == "/api/narrator/experimental-preview":
                narrator.start_experimental_preview(json.loads(raw))
                self.json({"accepted": True}, 202)
            elif self.path == "/api/narrator/local-edition-prepare":
                narrator.start_local_edition(json.loads(raw))
                self.json({"accepted": True}, 202)
            elif self.path == "/api/narrator/local-edition-deliver":
                with self.server.workbench.transcriber() as instance:
                    self.json(narrator.authorize_local_delivery(instance.library,json.loads(raw)),202)
            elif self.path == "/api/narrator/local-edition-build":
                narrator.start_local_edition(json.loads(raw), approve=True)
                self.json({"accepted": True}, 202)
            elif self.path == "/api/narrator/review-continue":
                narrator.continue_review()
                self.json({"accepted": True}, 202)
            elif self.path == "/api/narrator/pause":
                narrator.pause()
                self.json({"paused": True})
            elif self.path == "/api/narrator/resume":
                narrator.resume()
                self.json({"resumed": True})
            else:
                narrator.cancel()
                self.json({"cancelled": True})
        except (NarratorUIError, LocalAuthError) as error:
            self.json({"error": str(error)}, error.status)
        except SourceError:
            self.json({"error": "Audiobookshelf connection or permission unavailable"}, 409)
        except (ValueError, TypeError, KeyError, RecursionError):
            self.json({"error": "Invalid Narrator request or unavailable destination"}, 400)
        except OSError:
            self.json({"error": "Narrator local operation failed"}, 500)

    def auth_post(self):
        try:
            lengths = self.headers.get_all("Content-Length")
            if (not lengths or len(lengths) != 1 or not lengths[0].isascii()
                    or not lengths[0].isdigit() or self.headers.get("Transfer-Encoding") is not None):
                raise ValueError()
            size = int(lengths[0])
            if not 0 < size <= 65536:
                return self.json({"error": "Authentication request exceeds size limit"}, 413)
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError()
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError()
            if self.path == "/api/auth/login":
                self.server.workbench.login(value)
            else:
                if value:
                    raise ValueError()
                notice = self.server.workbench.logout()
                return self.json({"ok": True, "notice": notice})
            self.json({"ok": True})
        except LocalAuthError as error:
            self.json({"error": str(error)}, error.status)
        except (ValueError, TypeError, RecursionError):
            self.json({"error": "Invalid authentication request"}, 400)
        except OSError:
            self.json({"error": "Authentication request failed"}, 500)

    def do_POST(self):
        if self.path.startswith("/api/narrator/"):
            return self.narrator_post()
        if (not self.valid_host() or self.headers.get_all("Origin") != ["http://" + self.server.host]
                or self.headers.get_content_type() != "application/json"):
            return self.json({"error": "Request rejected"}, 403)
        if self.path in ("/api/auth/login", "/api/auth/logout"):
            return self.auth_post()
        review_routes = ("/api/review/list", "/api/review/open", "/api/review/detail", "/api/review/rate", "/api/review/stage")
        if self.path not in (*review_routes, "/api/start", "/api/epub-inventory", "/api/epub-alignment", "/api/epub-assets", "/api/epub-timing", "/api/epub-enrichment"):
            return self.json({"error": "Not found"}, 404)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 16384 or self.headers.get("Transfer-Encoding"):
                raise ValueError()
            value = json.loads(self.rfile.read(size))
            if not isinstance(value, dict):
                raise ValueError()
            with self.server.workbench.transcriber() as workbench:
                if isinstance(workbench, Workbench):
                    workbench.require_transcription()
                if self.path in review_routes:
                    review = workbench.review
                    actions = {"/api/review/list": (review.list, ()),
                               "/api/review/open": (workbench.review_open, ("artifact_id",)),
                               "/api/review/detail": (review.detail, ("artifact_id", "index")),
                               "/api/review/rate": (review.rate, ("artifact_id", "index", "state")),
                               "/api/review/stage": (workbench.stage_visuals, ("artifact_id",))}
                    action, keys = actions[self.path]
                    if set(value) != set(keys):
                        raise ReviewError("Invalid review request")
                    self.json(action(*(value[key] for key in keys)))
                elif self.path in ("/api/epub-inventory", "/api/epub-alignment", "/api/epub-assets", "/api/epub-timing", "/api/epub-enrichment"):
                    if set(value) != {"item_id", "file_id"}:
                        raise ValueError()
                    action = {"/api/epub-inventory": workbench.epub_inventory,
                              "/api/epub-alignment": workbench.epub_alignment,
                              "/api/epub-assets": workbench.epub_assets,
                              "/api/epub-timing": workbench.epub_timing,
                              "/api/epub-enrichment": workbench.epub_enrichment}[self.path]
                    self.json(action(value["item_id"], value["file_id"]))
                else:
                    if set(value) not in ({"ids"}, {"ids", "include_ebook"}):
                        raise ValueError()
                    workbench.start(value["ids"], value.get("include_ebook", True))
                    self.json({"accepted": True}, 202)
        except LocalAuthError as error:
            self.json({"error": str(error)}, error.status)
        except (EpubError, CompanionError, AlignmentError, EnrichmentError, DeliveryError, ReviewError) as error:
            print("EPUB operation rejected: " + str(error), flush=True)
            self.json({"error": str(error)}, 422)
        except WorkbenchError as error:
            self.json({"error": str(error)}, 502)
        except WorkbenchBusyError as error:
            self.json({"error": str(error)}, 409)
        except WorkbenchSelectionError as error:
            self.json({"error": str(error)}, 400)
        except SourceError as error:
            self.json({"error": "Audiobookshelf: " + error.code}, 502)
        except (ValueError, TypeError, KeyError):
            self.json({"error": "Invalid EPUB operation parameters"
                       if self.path.startswith("/api/epub-") else
                       "Invalid review operation parameters" if self.path in review_routes else
                       "Cannot start: select known books and wait for the current batch"}, 400)
        except OSError:
            self.json({"error": "Local file or storage operation failed"}, 500)
        except Exception as error:
            print("Unexpected workbench operation failure: " + type(error).__name__, flush=True)
            self.json({"error": "Unexpected workbench operation failure (" + type(error).__name__ + ")"}, 500)


def main(argv=None, *, default_work_dir=ROOT / "work"):
    parser = argparse.ArgumentParser()
    parser.add_argument("--abs-url", default=os.environ.get("FITBAUS_ABS_URL"),
                        help="Audiobookshelf base URL (or FITBAUS_ABS_URL)")
    parser.add_argument("--ssh-host", default=os.environ.get("FITBAUS_SSH_HOST"),
                        help="SSH host or alias (or FITBAUS_SSH_HOST)")
    parser.add_argument("--remote-dir", default=os.environ.get("FITBAUS_REMOTE_DIR"),
                        help="Absolute remote Compose directory (or FITBAUS_REMOTE_DIR)")
    parser.add_argument("--server-url", help="Direct publication origin (HTTPS or loopback tunnel)")
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser on the host.")
    parser.add_argument("--check-delivery", action="store_true",
                        help="Check private Narrator delivery configuration and run a disposable filesystem probe; do not launch Workbench")
    parser.add_argument("--work-dir", type=Path, default=default_work_dir,
                        required=default_work_dir is None)
    args = parser.parse_args(argv)
    if args.check_delivery:
        from .narrator_deployment import check_delivery
        return check_delivery(args.abs_url)
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    try:
        listener = WorkbenchHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        print(f"Cannot listen on 127.0.0.1:{args.port}; stop the existing workbench or choose a free --port.", file=sys.stderr)
        return 1
    with listener as server:
        server.host = f"127.0.0.1:{args.port}"
        server.workbench = LocalWorkbench(args, args.work_dir.resolve())
        server.static_assets = load_static_assets()
        server.workbench.restore_login()
        address = "http://" + server.host
        print("Workbench: " + address)
        if not args.no_browser:
            webbrowser.open(address)
        worker = audiobook_delivery_worker.DeliveryWorker(server.workbench.delivery_cycle)
        worker.start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("Closing UI; any running batch or delivery finishes before Python exits.")
        finally:
            worker.stop()


def launch_cli(argv=None, *, default_work_dir=None):
    return main(argv, default_work_dir=default_work_dir)


if __name__ == "__main__":
    raise SystemExit(launch_cli())
