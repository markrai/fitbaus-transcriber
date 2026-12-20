import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
BUNDLE_ID = "com.fitbaus.workbench"
EXECUTABLE = "FitBausWorkbench"


def absolute(value, *, executable=False, directory=False):
    path = Path(value).expanduser()
    if not path.is_absolute() or any(ord(c) < 32 for c in str(path)):
        raise ValueError("Use an absolute local path")
    if executable and (not path.is_file() or not os.access(path, os.X_OK)):
        raise ValueError("Configured Python is not executable")
    if directory and not path.is_dir():
        raise ValueError("Configured directory does not exist")
    return str(path)


def origin(value):
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment
            or url.path.rstrip("/") not in ("", "/audiobookshelf")
            or any(c.isspace() or ord(c) < 32 or c == "\\" for c in value)
            or (url.port is not None and not 1 <= url.port <= 65535)):
        raise ValueError("Use a credential-free Audiobookshelf or publication URL")
    return value.rstrip("/")


def configuration(args):
    checkout = Path(absolute(args.checkout, directory=True))
    if not (checkout / "scripts" / "launch-heavy.py").is_file() or not (checkout / "transcriber" / "workbench" / "server.py").is_file():
        raise ValueError("Checkout does not contain the Workbench")
    python = absolute(args.python, executable=True)
    work = absolute(args.work_dir, directory=True)
    if not 1 <= args.port <= 65535:
        raise ValueError("Invalid loopback port")
    config = {"python": python, "checkout": str(checkout), "work_dir": work,
              "abs_url": origin(args.abs_url), "port": args.port,
              "path": ":".join(dict.fromkeys([str(Path(python).parent), "/opt/homebrew/bin",
                                             "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]))}
    if args.narrator_config:
        path = absolute(args.narrator_config)
        if not Path(path).is_file():
            raise ValueError("Narrator configuration does not exist")
        config["narrator_config"] = path
    if args.ssh_host:
        if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,256}", args.ssh_host) or args.ssh_host.startswith("-"):
            raise ValueError("Invalid SSH host")
        config["ssh_host"] = args.ssh_host
    if args.remote_dir:
        if not args.remote_dir.startswith("/") or any(ord(c) < 32 for c in args.remote_dir):
            raise ValueError("Invalid remote directory")
        config["remote_dir"] = args.remote_dir
    if args.server_url:
        config["server_url"] = origin(args.server_url)
    return config


def info(bundle_id):
    if not re.fullmatch(r"com\.fitbaus\.workbench(?:\.[A-Za-z0-9-]+)?", bundle_id):
        raise ValueError("Invalid FitBaus bundle identifier")
    return {"CFBundleIdentifier": bundle_id, "CFBundleExecutable": EXECUTABLE,
            "CFBundleName": "FitBaus Workbench", "CFBundleDisplayName": "FitBaus Workbench",
            "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "1.0",
            "CFBundleVersion": "1", "LSMinimumSystemVersion": "13.0", "LSUIElement": True,
            "NSLocalNetworkUsageDescription": "FitBaus connects to your approved Audiobookshelf library to deliver and verify audiobooks."}


def parser():
    p = argparse.ArgumentParser(description="Build a local macOS menu-bar Workbench launcher (no credentials)")
    p.add_argument("--checkout", default=str(ROOT))
    p.add_argument("--python", required=True)
    p.add_argument("--work-dir", required=True)
    p.add_argument("--abs-url", required=True)
    p.add_argument("--port", type=int, default=8780)
    p.add_argument("--narrator-config")
    p.add_argument("--ssh-host")
    p.add_argument("--remote-dir")
    p.add_argument("--server-url")
    p.add_argument("--identity", required=True, help="Apple-issued code signing identity, or - for local ad-hoc testing")
    p.add_argument("--bundle-id", default=BUNDLE_ID)
    p.add_argument("--output", default=str(Path.home() / "Applications" / "FitBaus Workbench.app"))
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    if sys.platform != "darwin" or os.uname().machine != "arm64":
        raise SystemExit("Build on Apple Silicon macOS with Xcode Command Line Tools")
    try:
        config = configuration(args)
        metadata = info(args.bundle_id)
        output = Path(absolute(args.output))
        if output.suffix != ".app" or output.exists() or output.is_symlink():
            raise ValueError("Choose a new .app path; existing bundles are not overwritten")
        if not args.identity.strip() or any(ord(c) < 32 for c in args.identity):
            raise ValueError("Specify an explicit signing identity")
        subprocess.run([config["python"], "-B", "-c",
                        "import sys; sys.exit(sys.version_info[:2] != (3,12))"], check=True)
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".fitbaus-launcher-", dir=output.parent) as scratch:
            bundle = Path(scratch) / output.name
            contents = bundle / "Contents"
            macos = contents / "MacOS"
            resources = contents / "Resources"
            macos.mkdir(parents=True)
            resources.mkdir()
            (contents / "Info.plist").write_bytes(plistlib.dumps(metadata))
            (resources / "launcher.json").write_text(json.dumps(config, ensure_ascii=True), encoding="utf-8")
            subprocess.run(["/usr/bin/xcrun", "swiftc", "-target", "arm64-apple-macos13.0",
                            "-O", str(ROOT / "macos" / "WorkbenchLauncher.swift"),
                            "-o", str(macos / EXECUTABLE)], check=True)
            subprocess.run(["/usr/bin/codesign", "--sign", args.identity, "--timestamp=none", str(bundle)], check=True)
            subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(bundle)], check=True)
            if output.exists() or output.is_symlink():
                raise ValueError("Output appeared during build; refusing replacement")
            bundle.rename(output)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit("Launcher build failed; check configuration, signing identity and Xcode tools.") from None
    print("Built FitBaus Workbench app. Open it from Finder, then grant permissions when macOS requests them.")
    if args.identity == "-":
        print("Ad-hoc signature: suitable for local testing only; permission persistence across rebuilds is not guaranteed.")


if __name__ == "__main__":
    main()
