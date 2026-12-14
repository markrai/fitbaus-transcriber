import argparse
import json
import ntpath
import os
from pathlib import Path
import platform
import secrets
import socket
import subprocess
import sys

try:
    import fcntl
except ImportError:  # Windows: recovery is unsupported there, so no recovery lock is needed
    fcntl = None


ROLES = frozenset(("heavy", "narrator"))
RESERVATION = "gpu-reservation"
OWNER = "owner.json"
RECOVERY_LOCK = "recovery.lock"
LEGACY_OWNER_KEYS = frozenset(("role", "supervisor_pid", "platform", "token"))
OWNER_KEYS = LEGACY_OWNER_KEYS | {"boot_id", "host"}


class GpuOwnershipError(RuntimeError):
    pass


def command_text(arguments):
    try:
        result = subprocess.run(arguments, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                check=True, timeout=15)
        value = result.stdout.decode("utf-8").strip()
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise GpuOwnershipError("Cannot resolve shared Windows GPU reservation directory") from None
    if not value or "\n" in value or "\r" in value or "\x00" in value:
        raise GpuOwnershipError("Invalid shared GPU reservation directory")
    return value


def is_wsl():
    return sys.platform == "linux" and ("microsoft" in platform.release().lower()
                                        or "WSL_INTEROP" in os.environ
                                        or "WSL_DISTRO_NAME" in os.environ)


def reservation_root():
    if os.name == "nt":
        value = os.environ.get("LOCALAPPDATA", "")
        if not ntpath.isabs(value) or not ntpath.splitdrive(value)[0] or not Path(value).is_dir():
            raise GpuOwnershipError("Windows LOCALAPPDATA is unavailable")
        return Path(value) / "FitBaus" / "gpu"
    if is_wsl():
        value = command_text(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                              "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
                              "[Console]::Write($env:LOCALAPPDATA)"])
        drive, _ = ntpath.splitdrive(value)
        if len(drive) != 2 or drive[1] != ":" or not ntpath.isabs(value):
            raise GpuOwnershipError("WSL GPU coordination requires a local Windows drive")
        directory = Path(command_text(["wslpath", "-u", value]))
        if not directory.is_absolute() or not directory.is_dir():
            raise GpuOwnershipError("Shared Windows GPU reservation directory is unavailable")
        return directory / "FitBaus" / "gpu"
    if sys.platform == "linux":
        return Path.home() / ".local" / "state" / "fitbaus" / "gpu"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "FitBaus" / "gpu"
    raise GpuOwnershipError("Unsupported GPU coordination platform")


def read_owner(directory):
    path = directory / OWNER
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            return None
        value = json.loads(raw)
        if (not isinstance(value, dict) or set(value) not in (LEGACY_OWNER_KEYS, OWNER_KEYS)
                or value["role"] not in ROLES or type(value["supervisor_pid"]) is not int
                or value["supervisor_pid"] <= 0 or not isinstance(value["platform"], str)
                or not isinstance(value["token"], str) or len(value["token"]) != 64):
            return None
        if set(value) == OWNER_KEYS and not (
                (value["boot_id"] is None or (isinstance(value["boot_id"], str) and 0 < len(value["boot_id"]) <= 64))
                and isinstance(value["host"], str) and 0 < len(value["host"]) <= 255):
            return None
        return value
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def status(root=None):
    root = reservation_root() if root is None else Path(root)
    directory = root / RESERVATION
    if not directory.exists() and not directory.is_symlink():
        return {"reserved": False, "directory": str(directory)}
    owner = read_owner(directory) if directory.is_dir() and not directory.is_symlink() else None
    return {"reserved": True, "directory": str(directory),
            "owner": {key: value for key, value in owner.items() if key != "token"} if owner else None}


def acquire(role, root=None):
    if role not in ROLES:
        raise GpuOwnershipError("Invalid GPU workload")
    root = reservation_root() if root is None else Path(root)
    directory = root / RESERVATION
    try:
        root.mkdir(parents=True, exist_ok=True)
        if root.is_symlink():
            raise GpuOwnershipError("GPU reservation root must not be a symlink")
        directory.mkdir()
    except FileExistsError:
        existing = status(root)
        owner = existing.get("owner")
        workload = owner["role"] if owner else "unknown workload"
        raise GpuOwnershipError(f"FitBaus GPU is reserved by {workload}; close it before continuing. "
                                "If it was left behind by a restart, "
                                "run: python -m transcriber.gpu_ownership recover") from None
    except OSError:
        raise GpuOwnershipError("Cannot acquire shared GPU reservation") from None
    owner = {"role": role, "supervisor_pid": os.getpid(), "platform": current_platform(),
             "token": secrets.token_hex(32), "boot_id": boot_identity(), "host": host_identity()}
    try:
        with (directory / OWNER).open("x", encoding="utf-8") as stream:
            json.dump(owner, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        raise GpuOwnershipError("GPU reservation metadata failed; reservation retained for safety") from None
    return directory, owner


def release(directory, owner):
    if directory.is_symlink() or read_owner(directory) != owner:
        raise GpuOwnershipError("GPU reservation ownership changed; manual inspection required")
    try:
        if {path.name for path in directory.iterdir()} != {OWNER}:
            raise GpuOwnershipError("Unexpected GPU reservation contents; manual inspection required")
        (directory / OWNER).unlink()
        directory.rmdir()
    except OSError:
        raise GpuOwnershipError("Cannot release GPU reservation; manual inspection required") from None


def supervise(role, command, *, root=None):
    directory, owner = acquire(role, root)
    process = None
    reaped = False
    try:
        environment = {**os.environ, "FITBAUS_GPU_OWNER_TOKEN": owner["token"]}
        repository = str(Path(__file__).resolve().parents[1])
        previous = environment.get("PYTHONPATH")
        environment["PYTHONPATH"] = repository + (os.pathsep + previous if previous else "")
        process = subprocess.Popen(command, env=environment)
        try:
            result = process.wait()
        except KeyboardInterrupt:
            if process.poll() is None:
                print("Waiting for GPU workload to exit; reservation remains held.", file=sys.stderr)
                result = process.wait()
            else:
                result = process.returncode
        reaped = True
        return result if result >= 0 else 128 - result
    finally:
        if process is None or reaped:
            release(directory, owner)


def current_platform():
    return "wsl" if is_wsl() else sys.platform


def boot_identity():
    """An identifier of the current system start that does not depend on any clock: macOS
    kern.bootsessionuuid, or the Linux (and WSL virtual machine) kernel boot_id. None elsewhere, including
    native Windows, where recovery is therefore never possible."""
    try:
        if sys.platform == "darwin":
            value = subprocess.run(["sysctl", "-n", "kern.bootsessionuuid"], capture_output=True, text=True,
                                   timeout=5, check=True).stdout.strip()
        elif sys.platform == "linux":
            with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as stream:
                value = stream.read(128).strip()
        else:
            return None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return value if 0 < len(value) <= 64 and all(c.isalnum() or c == "-" for c in value) else None


def host_identity():
    value = socket.gethostname().strip().lower()
    return value[:255] or "unknown-host"


def stale_reason(owner):
    """A reservation is provably stale only when it records the start of this same host and platform, and
    that start has since ended. Timestamps and process IDs are never used: clocks can be stepped (WSL steps
    its clock after host sleep) and PID spaces differ between Windows and WSL."""
    if set(owner) != OWNER_KEYS or owner["platform"] != current_platform() or owner["host"] != host_identity():
        return None
    current = boot_identity()
    if owner["boot_id"] is None or current is None or owner["boot_id"] == current:
        return None
    return "restarted"


def recover(root=None):
    root = reservation_root() if root is None else Path(root)
    directory = root / RESERVATION
    if not directory.exists() and not directory.is_symlink():
        return {"recovered": False, "reserved": False}
    if root.is_symlink():
        raise GpuOwnershipError("GPU reservation root must not be a symlink")
    owner = read_owner(directory) if directory.is_dir() and not directory.is_symlink() else None
    if owner is None:
        raise GpuOwnershipError("GPU reservation metadata is unreadable; manual inspection required")
    if fcntl is None or boot_identity() is None:
        raise GpuOwnershipError("This system cannot prove that the GPU reservation predates its last start; "
                                "nothing was recovered. Follow the manual inspection steps in docs/NARRATOR.md")
    try:
        lock = os.open(root / RECOVERY_LOCK, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError:
        raise GpuOwnershipError("Cannot open the GPU recovery lock; nothing was recovered") from None
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise GpuOwnershipError("Another GPU reservation recovery is in progress; nothing was recovered") from None
        except OSError:
            raise GpuOwnershipError("Cannot lock GPU reservation recovery; nothing was recovered") from None
        if read_owner(directory) != owner:
            raise GpuOwnershipError("GPU reservation changed during recovery; nothing was recovered")
        reason = stale_reason(owner)
        if reason is None:
            raise GpuOwnershipError(f"The GPU reservation held by {owner['role']} cannot be shown to predate this "
                                    "system's last start, so it may still be in use; nothing was recovered. Follow "
                                    "the manual inspection steps in docs/NARRATOR.md")
        release(directory, owner)
    finally:
        os.close(lock)
    return {"recovered": True, "role": owner["role"], "reason": reason}


def verify_worker_token(role, token):
    owner = read_owner(reservation_root() / RESERVATION)
    if not isinstance(token, str) or not token or owner is None or owner["role"] != role or not secrets.compare_digest(owner["token"], token):
        raise GpuOwnershipError("GPU worker must be started by the FitBaus supervisor")


def verify_worker(role):
    verify_worker_token(role, os.environ.pop("FITBAUS_GPU_OWNER_TOKEN", None))


def launch(role, arguments):
    try:
        return supervise(role, [sys.executable, "-B", "-m", "transcriber.gpu_worker", role, *arguments])
    except GpuOwnershipError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, KeyboardInterrupt):
        print("GPU workload interrupted or unavailable; inspect reservation status before retrying.", file=sys.stderr)
        return 130 if sys.exc_info()[0] is KeyboardInterrupt else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="Inspect FitBaus GPU reservation, or release one left "
                                                 "behind by a restart of this system")
    parser.add_argument("action", choices=("status", "recover"))
    args = parser.parse_args(argv)
    try:
        print(json.dumps(recover() if args.action == "recover" else status(), indent=2, sort_keys=True))
    except GpuOwnershipError as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
