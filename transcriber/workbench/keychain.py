"""Native macOS generic-password storage, without subprocess arguments or plaintext files."""
import ctypes as C
from contextlib import contextmanager
import sys

NOT_FOUND = -25300
DUPLICATE = -25299
UTF8 = 0x08000100
SERVICE = "com.fitbaus.workbench.abs-session"
MAX_BYTES = 65536


class KeychainError(RuntimeError):
    pass


class Keychain:
    def __init__(self, account):
        if sys.platform != "darwin":
            raise KeychainError("macOS Keychain unavailable.")
        self.account = account
        try:
            self.sec = C.CDLL("/System/Library/Frameworks/Security.framework/Security")
            self.cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            ptr = C.c_void_p
            index = C.c_long
            signatures = (
                (self.sec, "SecItemCopyMatching", [ptr, C.POINTER(ptr)], C.c_int32),
                (self.sec, "SecItemAdd", [ptr, C.POINTER(ptr)], C.c_int32),
                (self.sec, "SecItemUpdate", [ptr, ptr], C.c_int32),
                (self.sec, "SecItemDelete", [ptr], C.c_int32),
                (self.cf, "CFStringCreateWithCString", [ptr, C.c_char_p, C.c_uint32], ptr),
                (self.cf, "CFDataCreate", [ptr, ptr, index], ptr),
                (self.cf, "CFDataGetLength", [ptr], index),
                (self.cf, "CFDataGetBytePtr", [ptr], ptr),
                (self.cf, "CFDictionaryCreate", [ptr, C.POINTER(ptr), C.POINTER(ptr), index, ptr, ptr], ptr),
                (self.cf, "CFRelease", [ptr], None),
                (self.cf, "CFGetTypeID", [ptr], C.c_ulong),
                (self.cf, "CFDataGetTypeID", [], C.c_ulong),
            )
            for library, name, arguments, result in signatures:
                function = getattr(library, name)
                function.argtypes, function.restype = arguments, result
            self.key_callbacks = C.addressof(C.c_byte.in_dll(self.cf, "kCFTypeDictionaryKeyCallBacks"))
            self.value_callbacks = C.addressof(C.c_byte.in_dll(self.cf, "kCFTypeDictionaryValueCallBacks"))
        except (OSError, AttributeError, ValueError):
            raise KeychainError("macOS Keychain APIs unavailable.") from None

    def constant(self, name, library=None):
        return C.c_void_p.in_dll(library or self.sec, name).value

    @contextmanager
    def dictionary(self, values):
        refs = []
        try:
            keys, data = [], []
            for key, value in values.items():
                keys.append(self.constant(key))
                if isinstance(value, str):
                    ref = self.cf.CFStringCreateWithCString(None, value.encode("utf-8"), UTF8)
                    refs.append(ref)
                elif isinstance(value, bytes):
                    buffer = C.create_string_buffer(value)
                    try:
                        ref = self.cf.CFDataCreate(None, buffer, len(value))
                    finally:
                        C.memset(buffer, 0, len(value))
                    refs.append(ref)
                else:
                    ref = value
                if not ref:
                    raise KeychainError("Cannot construct Keychain query.")
                data.append(ref)
            array = C.c_void_p * len(keys)
            result = self.cf.CFDictionaryCreate(None, array(*keys), array(*data), len(keys),
                                                self.key_callbacks, self.value_callbacks)
            if not result:
                raise KeychainError("Cannot construct Keychain query.")
            refs.append(result)
            yield result
        finally:
            for ref in reversed(refs):
                if ref:
                    self.cf.CFRelease(ref)

    def query(self):
        return {"kSecClass": self.constant("kSecClassGenericPassword"),
                "kSecAttrService": SERVICE, "kSecAttrAccount": self.account}

    @staticmethod
    def check(status):
        if status:
            raise KeychainError("Keychain operation unavailable or refused.")

    def exists(self):
        with self.dictionary(self.query()) as query:
            status = self.sec.SecItemCopyMatching(query, None)
        if status == NOT_FOUND:
            return False
        self.check(status)
        return True

    def load(self):
        values = {**self.query(), "kSecReturnData": self.constant("kCFBooleanTrue", self.cf),
                  "kSecMatchLimit": self.constant("kSecMatchLimitOne")}
        result = C.c_void_p()
        with self.dictionary(values) as query:
            status = self.sec.SecItemCopyMatching(query, C.byref(result))
        try:
            if status == NOT_FOUND:
                return None
            self.check(status)
            if not result.value or self.cf.CFGetTypeID(result) != self.cf.CFDataGetTypeID():
                raise KeychainError("Invalid Keychain item.")
            length = self.cf.CFDataGetLength(result)
            if not 0 < length <= MAX_BYTES:
                raise KeychainError("Invalid Keychain item size.")
            return C.string_at(self.cf.CFDataGetBytePtr(result), length)
        finally:
            if result.value:
                self.cf.CFRelease(result)

    def save(self, raw):
        if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES:
            raise KeychainError("Invalid Keychain item size.")
        values = self.query()
        with self.dictionary(values) as query, self.dictionary({"kSecValueData": raw}) as change:
            status = self.sec.SecItemUpdate(query, change)
            if status == NOT_FOUND:
                with self.dictionary({**values, "kSecValueData": raw}) as entry:
                    status = self.sec.SecItemAdd(entry, None)
                if status == DUPLICATE:
                    status = self.sec.SecItemUpdate(query, change)
        self.check(status)

    def forget(self):
        with self.dictionary(self.query()) as query:
            status = self.sec.SecItemDelete(query)
        if status != NOT_FOUND:
            self.check(status)
