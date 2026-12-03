import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

SCHEMA = "fitbaus.consolidation-history-rehearsal/v1"
PREFIX = "legacy-heavy/"
SHA = re.compile(r"[0-9a-f]{40}")
MAX_FILES = 20000
RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?", re.I)


def git_env():
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
               GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL="file",
               GIT_AUTHOR_NAME="FitBaus migration rehearsal",
               GIT_AUTHOR_EMAIL="rehearsal@invalid.example",
               GIT_COMMITTER_NAME="FitBaus migration rehearsal",
               GIT_COMMITTER_EMAIL="rehearsal@invalid.example")
    return env


def git(root, *args, identity=None):
    try:
        result = subprocess.run(["git", "-C", str(root), *args], env={**git_env(), **(identity or {})},
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError("Git operation unavailable: " + args[0]) from error
    if result.returncode:
        raise ValueError("Git operation failed: " + args[0] + " (exit " + str(result.returncode) + ")")
    return result.stdout


def line(root, *args):
    return git(root, *args).decode("utf-8").strip()


def sha(root, *args, identity=None):
    result = git(root, *args, identity=identity).decode("utf-8").strip()
    if not SHA.fullmatch(result):
        raise ValueError("Expected SHA-1 object identity")
    return result


def source_head(root):
    if not root.is_dir() or Path(line(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise ValueError("Select exact repository checkout roots")
    if line(root, "rev-parse", "--is-shallow-repository") != "false":
        raise ValueError("Full source history required")
    return sha(root, "rev-parse", "--verify", "HEAD^{commit}")


def tree(root, ref):
    entries = {}
    for entry in git(root, "ls-tree", "-r", "-z", "--full-tree", ref).split(b"\x00"):
        if not entry:
            continue
        header, name = entry.split(b"\t", 1)
        mode, kind, object_id = header.decode("ascii").split(" ")
        path = name.decode("utf-8")
        if mode not in ("100644", "100755") or kind != "blob" or not SHA.fullmatch(object_id):
            raise ValueError("Unsupported tree entry: only ordinary tracked files allowed")
        if path in entries or len(entries) >= MAX_FILES:
            raise ValueError("Duplicate path or file-count bound exceeded")
        entries[path] = (mode, object_id)
    return entries


def validate_paths(entries):
    seen = {}
    for path in entries:
        parts = path.split("/")
        for index, part in enumerate(parts):
            if (not part or part in (".", "..") or part.casefold() == ".git"
                    or part.endswith((".", " ")) or RESERVED.fullmatch(part)
                    or any(ord(char) < 32 or char in '<>:"\\|?*' for char in part)):
                raise ValueError("Nonportable tracked path")
            prefix = "/".join(parts[:index + 1])
            folded = prefix.casefold()
            kind = "file" if index == len(parts) - 1 else "directory"
            previous = seen.setdefault(folded, (prefix, kind))
            if previous != (prefix, kind):
                raise ValueError("Case-insensitive file or directory collision")


def build_union(root, canonical, heavy, canonical_head, heavy_head, identity=None):
    git(root, "init", "--object-format=sha1", "--quiet")
    git(root, "fetch", "--no-tags", "--no-recurse-submodules", "--no-auto-gc",
        str(canonical), canonical_head)
    git(root, "fetch", "--no-tags", "--no-recurse-submodules", "--no-auto-gc",
        str(heavy), heavy_head)
    if line(root, "rev-parse", "--is-shallow-repository") != "false":
        raise ValueError("Fetched history is shallow")
    left, right = tree(root, canonical_head), tree(root, heavy_head)
    if "transcriber/__main__.py" not in left or not {"app.py", "heavy.py"} <= right.keys():
        raise ValueError("Unexpected source repository layout")
    if "LICENSE" not in left or right.get("LICENSE") != left["LICENSE"]:
        raise ValueError("Matching committed LICENSE required in both repositories")
    if any(path.split("/")[0].casefold() == PREFIX.rstrip("/").casefold() for path in left):
        raise ValueError("Canonical tree already occupies rehearsal prefix")
    relocated_expected = {PREFIX + path: value for path, value in right.items()}
    expected = {**left, **relocated_expected}
    validate_paths(expected)

    git(root, "read-tree", "--empty")
    git(root, "read-tree", "--prefix=" + PREFIX, heavy_head)
    relocated_tree = sha(root, "write-tree")
    if tree(root, relocated_tree) != relocated_expected:
        raise ValueError("Relocation tree mismatch")
    relocated = sha(root, "commit-tree", relocated_tree, "-p", heavy_head,
                    "-m", "Relocate complete Heavy tree for consolidation", identity=identity)
    git(root, "read-tree", canonical_head)
    git(root, "read-tree", "--prefix=" + PREFIX, heavy_head)
    merged_tree = sha(root, "write-tree")
    if tree(root, merged_tree) != expected:
        raise ValueError("Merged tree differs from exact source union")
    merged = sha(root, "commit-tree", merged_tree, "-p", canonical_head, "-p", relocated,
                 "-m", "Import Heavy with original commit ancestry", identity=identity)
    for ancestor in (canonical_head, heavy_head, relocated):
        git(root, "merge-base", "--is-ancestor", ancestor, merged)
    if line(root, "rev-list", "--parents", "-n", "1", merged).split() != [merged, canonical_head, relocated]:
        raise ValueError("Unexpected merge parents")
    if line(root, "rev-list", "--parents", "-n", "1", relocated).split() != [relocated, heavy_head]:
        raise ValueError("Unexpected relocation parent")
    git(root, "fsck", "--connectivity-only", "--no-reflogs", merged)
    counts = {"canonical_files": len(left), "heavy_files": len(right),
              "combined_files": len(expected)}
    return merged, merged_tree, counts


def source_pair(canonical, heavy):
    canonical, heavy = canonical.resolve(), heavy.resolve()
    if canonical == heavy or canonical in heavy.parents or heavy in canonical.parents:
        raise ValueError("Select separate, non-nested checkouts")
    return canonical, heavy, source_head(canonical), source_head(heavy)


def rehearsal(canonical, heavy):
    canonical, heavy, canonical_head, heavy_head = source_pair(canonical, heavy)
    with tempfile.TemporaryDirectory(prefix="fitbaus-history-rehearsal-") as directory:
        _, merged_tree, counts = build_union(Path(directory), canonical, heavy, canonical_head, heavy_head)
    if source_head(canonical) != canonical_head or source_head(heavy) != heavy_head:
        raise ValueError("Source checkout HEAD changed during rehearsal")
    return {"schema": SCHEMA, "verdict": "HISTORY_TREE_REHEARSAL_PASS",
            "canonical_commit": canonical_head, "heavy_commit": heavy_head,
            "relocation_prefix": PREFIX, "combined_tree_sha": merged_tree,
            **counts, "canonical_tree_preserved": True, "heavy_tree_preserved": True,
            "both_histories_reachable": True, "license_identical": True,
            "temporary_repository_removed": True, "source_worktrees_checked_out": False,
            "uncommitted_changes_included": False, "published": False,
            "history_rights_reviewed": False, "runtime_parity_qualified": False,
            "backup_verified": False, "migration_qualified": False}


def operator_identity(canonical):
    identity = {}
    for role in ("AUTHOR", "COMMITTER"):
        result = subprocess.run(["git", "-C", str(canonical), "var", "GIT_" + role + "_IDENT"],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=False)
        match = re.fullmatch(r"(.+) <([^<>\r\n]+)> \d+ [+-]\d{4}", result.stdout.decode("utf-8").strip())
        if result.returncode or not match:
            raise ValueError("Configure Git author and committer identity")
        identity["GIT_" + role + "_NAME"], identity["GIT_" + role + "_EMAIL"] = match.groups()
    return identity


def prepare_import(canonical, heavy, retain_dir, expected_heavy):
    canonical, heavy, canonical_head, heavy_head = source_pair(canonical, heavy)
    if not SHA.fullmatch(expected_heavy) or heavy_head != expected_heavy:
        raise ValueError("Heavy HEAD differs from audited commit")
    root = retain_dir.resolve()
    if any(root == source or source in root.parents or root in source.parents
           for source in (canonical, heavy)):
        raise ValueError("Select a separate new integration directory")
    identity = operator_identity(canonical)
    root.mkdir()
    merged, merged_tree, counts = build_union(root, canonical, heavy, canonical_head, heavy_head, identity)
    if source_head(canonical) != canonical_head or source_head(heavy) != heavy_head:
        raise ValueError("Source checkout HEAD changed during preparation")
    ref = "refs/heads/integration/c1a-heavy-history"
    git(root, "update-ref", ref, merged, "0" * 40)
    return {"schema": "fitbaus.consolidation-history-import/v1",
            "verdict": "LOCAL_HISTORY_IMPORT_READY", "canonical_commit": canonical_head,
            "heavy_commit": heavy_head, "integration_commit": merged, "combined_tree_sha": merged_tree,
            "integration_ref": ref, "relocation_prefix": PREFIX, **counts,
            "canonical_tree_preserved": True, "heavy_tree_preserved": True,
            "both_histories_reachable": True, "license_identical": True,
            "source_worktrees_checked_out": False, "uncommitted_changes_included": False,
            "published": False, "history_rights_reviewed": False,
            "runtime_parity_qualified": False, "migration_qualified": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Disposable local committed-tree and history rehearsal")
    parser.add_argument("--canonical", type=Path, required=True)
    parser.add_argument("--heavy", type=Path, required=True)
    parser.add_argument("--retain-dir", type=Path)
    parser.add_argument("--expected-heavy")
    args = parser.parse_args(argv)
    if bool(args.retain_dir) != bool(args.expected_heavy):
        parser.error("--retain-dir and --expected-heavy must be supplied together")
    try:
        result = (prepare_import(args.canonical, args.heavy, args.retain_dir, args.expected_heavy)
                  if args.retain_dir else rehearsal(args.canonical, args.heavy))
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (ValueError, OSError, UnicodeError) as error:
        parser.exit(1, "Rehearsal failed: " + str(error) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
