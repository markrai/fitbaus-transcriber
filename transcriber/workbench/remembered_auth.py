import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import tempfile


MAX_CREDENTIAL_BYTES = 65536
CRYPTPROTECT_UI_FORBIDDEN = 1


class CredentialStorageError(RuntimeError):
    pass


class Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def protected_bytes(raw, entropy, *, decrypt=False):
    if os.name != "nt":
        raise CredentialStorageError("Windows credential protection is unavailable.")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    protect = crypt.CryptProtectData
    unprotect = crypt.CryptUnprotectData
    protect.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.POINTER(Blob),
                        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    unprotect.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    protect.restype = unprotect.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    source_buffer = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    entropy_buffer = (ctypes.c_ubyte * len(entropy)).from_buffer_copy(entropy)
    source = Blob(len(raw), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    binding = Blob(len(entropy), ctypes.cast(entropy_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = Blob()
    try:
        if decrypt:
            ok = unprotect(ctypes.byref(source), None, ctypes.byref(binding), None, None,
                           CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output))
        else:
            ok = protect(ctypes.byref(source), "FitBaus Workbench", ctypes.byref(binding), None, None,
                         CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output))
        if not ok or not 0 < output.cbData <= MAX_CREDENTIAL_BYTES:
            raise CredentialStorageError("Windows could not protect or unlock the saved login.")
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        ctypes.memset(source_buffer, 0, len(raw))
        if output.pbData:
            if output.cbData <= MAX_CREDENTIAL_BYTES:
                ctypes.memset(output.pbData, 0, output.cbData)
            kernel.LocalFree(ctypes.cast(output.pbData, ctypes.c_void_p))


class RememberedLogin:
    def __init__(self, args):
        local = os.environ.get("LOCALAPPDATA")
        self.path = None
        self.entropy = None
        if os.name != "nt" or not local or not args.abs_url:
            return
        root = Path(local)
        if not root.is_absolute():
            return
        scope = json.dumps(["fitbaus-workbench-login/v1", args.abs_url,
                            args.server_url, args.ssh_host, args.remote_dir],
                           ensure_ascii=True, separators=(",", ":")).encode("ascii")
        self.entropy = hashlib.sha256(scope).digest()
        self.path = root / "FitBaus" / "remembered-logins" / (self.entropy.hex() + ".dpapi")

    @property
    def available(self):
        return self.path is not None

    def exists(self):
        return self.available and self.path.is_file()

    def _check_path(self):
        if not self.available:
            raise CredentialStorageError("Remembering login is available only with Windows user protection.")
        for path in (self.path, *self.path.parents):
            if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                raise CredentialStorageError("Saved-login storage cannot use linked paths.")

    def load(self):
        if not self.available:
            return None
        self._check_path()
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(MAX_CREDENTIAL_BYTES + 1)
            if not 0 < len(raw) <= MAX_CREDENTIAL_BYTES:
                raise CredentialStorageError("Invalid saved login.")
            value = json.loads(protected_bytes(raw, self.entropy, decrypt=True))
            if not isinstance(value, dict):
                raise CredentialStorageError("Invalid saved login.")
            return value
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError, RecursionError):
            raise CredentialStorageError("Saved login could not be read.") from None

    def save(self, credentials):
        self._check_path()
        raw = json.dumps(credentials, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        if len(raw) > MAX_CREDENTIAL_BYTES:
            raise CredentialStorageError("Saved login exceeds its size limit.")
        encrypted = protected_bytes(raw, self.entropy)
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._check_path()
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(encrypted)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except OSError:
            raise CredentialStorageError("Saved login could not be stored.") from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def forget(self):
        if not self.available:
            return
        self._check_path()
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            raise CredentialStorageError("Saved login could not be removed.") from None
