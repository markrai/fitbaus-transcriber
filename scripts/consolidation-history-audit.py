import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

SCHEMA = "fitbaus.consolidation-history-audit/v1"
MAX_OBJECTS = 50000
MAX_BYTES = 128 * 1024 * 1024
MAX_OBJECT = 4 * 1024 * 1024
OID = re.compile(rb"[0-9a-f]{40}")
RULES = {
    "private_key": re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"),
    "provider_token": re.compile(rb"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|AKIA[0-9A-Z]{16}|sk-(?:proj-)?[A-Za-z0-9_-]{24,})"),
    "jwt": re.compile(rb"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{12,}"),
    "url_credentials": re.compile(rb"https?://[^\s/:@]+:[^\s/@]+@"),
    "literal_credential": re.compile(rb"""(?im)\b(?:password|passwd|api[_-]?key|access[_-]?token|refresh[_-]?token|secret|TRANSCRIBER_TOKEN)\s*["']?\s*[:=]\s*["'][^"'\r\n]{8,}["']"""),
}
PRIVATE_NAMES = frozenset((b"work", b".upstream", b".venv", b"backups", b"node_modules",
                           b"stem-qualification", b"stem-candidates", b".env",
                           b"id_rsa", b"id_ed25519", b"credentials.json"))
PRIVATE_SUFFIXES = (b".epub", b".m4b", b".mp3", b".wav", b".flac", b".sqlite",
                    b".sqlite3", b".db", b".tar", b".zip", b".pem", b".key",
                    b".pfx", b".p12", b".safetensors", b".onnx", b".bin")


def git(root, *args, input_data=None):
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
               GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
               GIT_ALLOW_PROTOCOL="")
    try:
        result = subprocess.run(["git", "-C", str(root), *args], input=input_data,
                                stdin=subprocess.DEVNULL if input_data is None else None,
                                capture_output=True, env=env, timeout=180, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError("Git operation unavailable") from error
    if result.returncode:
        raise ValueError("Git operation failed: " + args[0])
    return result.stdout


def head(root):
    if Path(os.fsdecode(git(root, "rev-parse", "--show-toplevel").strip())).resolve() != root:
        raise ValueError("Select exact Heavy checkout root")
    if git(root, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ValueError("Full history required")
    value = git(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
    if not OID.fullmatch(value):
        raise ValueError("Expected SHA-1 commit")
    return value


def inspect_tree(raw):
    issues = set()
    pos = 0
    while pos < len(raw):
        space = raw.index(b" ", pos)
        end = raw.index(b"\x00", space)
        mode, name = raw[pos:space], raw[space + 1:end].lower()
        if end + 21 > len(raw):
            raise ValueError("Malformed tree object")
        if (name in PRIVATE_NAMES or (name.startswith(b".env.") and name != b".env.example")
                or name.endswith(PRIVATE_SUFFIXES)):
            issues.add("private_or_binary_path")
        if mode not in (b"40000", b"100644", b"100755"):
            issues.add("special_tree_entry")
        pos = end + 21
    return issues


def inspect_content(kind, raw):
    issues = {name for name, pattern in RULES.items() if pattern.search(raw)}
    if kind == b"commit":
        return issues
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        issues.add("binary_or_non_utf8_blob")
        return issues
    if "\x00" in text:
        issues.add("binary_or_non_utf8_blob")
        return issues
    if text.lstrip().startswith(("{", "[")):
        try:
            value = json.loads(text)
        except (ValueError, RecursionError):
            return issues
        if isinstance(value, dict):
            schema = value.get("schema", "")
            if isinstance(schema, str) and (
                schema.startswith(("fitbaus.heavy-transcript/", "fitbaus.stem.retained-transcripts/",
                                   "fitbaus.notation-annotation-candidate/", "fitbaus.epub-delivery-candidate/",
                                   "fitbaus.stem.independent-window-review/", "fitbaus.notation-recognition-review/"))
                or ("cues" in value and "audio_revision" in value)
                or ("windows" in value and "item_id" in value)
            ):
                issues.add("possible_retained_private_data")
    return issues


def audit(root):
    root = root.resolve()
    commit = head(root)
    names = git(root, "rev-list", "--objects", "--no-object-names", commit.decode("ascii")).splitlines()
    if not names or len(names) > MAX_OBJECTS or len(set(names)) != len(names):
        raise ValueError("Invalid or excessive reachable object list")
    if any(not OID.fullmatch(name) for name in names):
        raise ValueError("Unexpected reachable object identity")
    query = b"\n".join(names) + b"\n"
    rows = git(root, "cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)",
               input_data=query).splitlines()
    if len(rows) != len(names):
        raise ValueError("Incomplete object metadata")
    metadata = []
    counts = Counter()
    findings = defaultdict(set)
    total = 0
    for name, row in zip(names, rows):
        fields = row.split()
        if len(fields) != 3 or fields[0] != name or fields[1] not in (b"commit", b"tree", b"blob"):
            raise ValueError("Missing or unsupported object")
        kind, size = fields[1], int(fields[2])
        if size < 0:
            raise ValueError("Invalid object size")
        counts[kind.decode("ascii")] += 1
        if size > MAX_OBJECT:
            findings[name.decode("ascii")].add("oversize_uninspected_object")
            continue
        total += size
        if total > MAX_BYTES:
            raise ValueError("Reachable content exceeds audit budget")
        metadata.append((name, kind, size))
    content = git(root, "cat-file", "--batch",
                  input_data=b"".join(name + b"\n" for name, _, _ in metadata))
    pos = 0
    scanned = Counter()
    for name, kind, size in metadata:
        end = content.index(b"\n", pos)
        expected = name + b" " + kind + b" " + str(size).encode("ascii")
        start = end + 1
        finish = start + size
        if content[pos:end] != expected or content[finish:finish + 1] != b"\n":
            raise ValueError("Incomplete or mismatched object body")
        raw = content[start:finish]
        issues = inspect_tree(raw) if kind == b"tree" else inspect_content(kind, raw)
        if issues:
            findings[name.decode("ascii")].update(issues)
        scanned[kind.decode("ascii")] += 1
        pos = finish + 1
    if pos != len(content) or head(root) != commit:
        raise ValueError("Audit input changed or unexpected object output")
    categories = Counter(rule for rules in findings.values() for rule in rules)
    summary = {
        "schema": SCHEMA, "heavy_commit": commit.decode("ascii"),
        "scope": "all_objects_reachable_from_exact_HEAD",
        "verdict": "MANUAL_REVIEW_REQUIRED" if findings else "NO_HEURISTIC_FINDINGS",
        "reachable_objects": len(names), "object_counts": dict(counts),
        "scanned_object_counts": dict(scanned), "scanned_bytes": total,
        "flagged_objects": len(findings), "finding_counts": dict(categories),
        "all_objects_inspected": sum(scanned.values()) == len(names),
        "history_rights_reviewed": False, "secret_absence_proven": False,
        "private_content_absence_proven": False, "publication_authorized": False,
    }
    details = [{"object_id": name, "rules": sorted(rules)} for name, rules in sorted(findings.items())]
    return summary, details


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local read-only Heavy history heuristic audit")
    parser.add_argument("--heavy", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        root = args.heavy.resolve()
        report = args.report.absolute()
        parent = report.parent.resolve(strict=True)
        if not parent.is_dir() or root == parent or root in parent.parents:
            raise ValueError("Report must be outside Heavy checkout")
        summary, details = audit(root)
        payload = json.dumps({"summary": summary, "findings": details}, sort_keys=True, indent=2) + "\n"
        with (parent / report.name).open("x", encoding="utf-8") as handle:
            handle.write(payload)
        summary["private_report_sha256"] = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        print(json.dumps(summary, sort_keys=True, indent=2))
        return 0 if not findings_uninspected(summary) else 1
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, "History audit failed: " + type(error).__name__ + "\n")


def findings_uninspected(summary):
    return not summary["all_objects_inspected"]


if __name__ == "__main__":
    raise SystemExit(main())
