import getpass
import warnings
import threading

from .coordinator import Library
from .remembered_auth import CredentialStorageError
from transcriber.audiobookshelf import SourceError, valid_bearer


def authenticate(address, source_id):
    print("Audiobookshelf authentication")
    print("  1) Username and password (default)")
    print("  2) API key or access token")
    choice = input("Choose [1/2]: ").strip()
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        if choice in ("", "1"):
            username = input("Audiobookshelf username: ").strip()
            password = getpass.getpass("Audiobookshelf password: ")
            try:
                return Library.login(address, source_id, username, password)
            finally:
                del password
        if choice == "2":
            return Library(address, source_id, getpass.getpass("Audiobookshelf API key or access token: "))
    raise ValueError("Invalid authentication choice")


class LocalAuthError(RuntimeError):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


class LocalLibrary(Library):
    def __init__(self, *args, **kwargs):
        self._remember = None
        self.storage_failed = threading.Event()
        super().__init__(*args, **kwargs)
        self.expired = threading.Event()

    def _set_session(self, token, refresh):
        super()._set_session(token, refresh)
        if self._remember is not None:
            self._persist_session()

    def _persist_session(self):
        storage, extras = self._remember
        access, refresh = self._session
        try:
            storage.save({**extras, "method": "session", "token": access, "refresh": refresh})
            self.storage_failed.clear()
        except CredentialStorageError:
            self.storage_failed.set()

    def remember(self, storage, credentials):
        extras = {"allow_insecure": credentials["allow_insecure"]}
        if "operator_token" in credentials:
            extras["operator_token"] = credentials["operator_token"]
        with self._lock:
            self._remember = (storage, extras)
            self._persist_session()

    def stop_remembering(self):
        with self._lock:
            self._remember = None

    def logout_refresh(self):
        with self._lock:
            return self._session[1]

    def renewable(self):
        with self._lock:
            return self._session[1] is not None

    def authorized(self, action):
        try:
            return super().authorized(action)
        except SourceError as error:
            if error.code in ("unauthorized", "login_rejected"):
                self.expired.set()
            raise


def validated_credentials(value, direct, insecure):
    if not isinstance(value, dict):
        raise LocalAuthError("Invalid authentication request.", 400)
    method = value.get("method")
    fields = {"method", "allow_insecure"} | ({"operator_token"} if direct else set())
    if method == "password":
        fields |= {"username", "password"}
    elif method == "token":
        fields.add("token")
    else:
        raise LocalAuthError("Choose username and password or an API token.", 400)
    if set(value) != fields or type(value.get("allow_insecure")) is not bool:
        raise LocalAuthError("Invalid authentication request.", 400)
    if insecure and not value["allow_insecure"]:
        raise LocalAuthError("Confirm the trusted LAN warning before sending credentials over HTTP.", 400)
    if method == "password":
        username, password = value["username"], value["password"]
        if (not isinstance(username, str) or not username.strip() or len(username) > 256
                or not isinstance(password, str) or not 0 < len(password) <= 4096):
            raise LocalAuthError("Invalid username or password.", 400)
    elif not valid_bearer(value["token"]):
        raise LocalAuthError("Invalid Audiobookshelf token.", 400)
    if direct and (not isinstance(value["operator_token"], str)
                   or not 32 <= len(value["operator_token"]) <= 256):
        raise LocalAuthError("Invalid publication operator token.", 400)
    return value
