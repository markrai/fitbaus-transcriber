"""Offline, pinned linguistic reference data. No production policy consumes this module."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath

NAME = "linguistic-resources-v1"
SCHEMA = "fitbaus.narrator-linguistic-resources/v1"
ROOT = Path(__file__).with_name("narrator_resources")


def git_blob_sha1(raw):
    return hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw,
                        usedforsecurity=False).hexdigest()


def verify_bytes(raw, entry):
    if len(raw) != entry["bytes"] or git_blob_sha1(raw) != entry["git_blob_sha1"]:
        raise ValueError("Resource integrity mismatch: " + entry["upstream_path"])
    return raw


def relative_path(value):
    path = PurePosixPath(value)
    if not value or path.is_absolute() or "\\" in value or ".." in path.parts or path.as_posix() != value:
        raise ValueError("Invalid resource path: " + value)
    return path


class Catalog:
    """Verified snapshot; all lookups provide evidence, never acceptance decisions."""

    def __init__(self, root=ROOT):
        root = Path(root).resolve()
        self.manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        if self.manifest.get("schema") != SCHEMA or self.manifest.get("identity") != NAME:
            raise ValueError("Unsupported linguistic resource identity")
        self._data = {}
        for entry in self.manifest["files"]:
            name = entry["path"]
            path = root.joinpath(*relative_path(name).parts)
            if name in self._data or not path.resolve().is_relative_to(root):
                raise ValueError("Duplicate or escaped resource path: " + name)
            self._data[name] = verify_bytes(path.read_bytes(), entry)
        self._spellings = json.loads(self._data["whisper/english.json"].decode("utf-8"))
        if not isinstance(self._spellings, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and k and v for k, v in self._spellings.items()
        ):
            raise ValueError("Malformed spelling resource")

    def spelling_candidate(self, word):
        """Return an exact upstream mapping or None; not a proof of spoken equivalence."""
        return self._spellings.get(word)

    def spelling_pairs(self):
        """Return exact upstream candidate pairs in stable lexical order."""
        return tuple(sorted(self._spellings.items()))

    def nemo_rows(self, table):
        """Return raw ordered TSV columns, including duplicate keys and alternative readings."""
        name = "nemo/" + relative_path(table).as_posix()
        if not name.endswith(".tsv") or name not in self._data:
            raise KeyError(table)
        return tuple(tuple(line.rstrip("\r").split("\t"))
                     for line in self._data[name].decode("utf-8").split("\n") if line.rstrip("\r"))

    def mfa_uk(self, path):
        """Read only the exact pinned plain UK dictionary; no downloads or inference."""
        raw = verify_bytes(Path(path).read_bytes(), self.manifest["external"]["mfa_uk"])
        return parse_pronunciations(raw.decode("utf-8"))

    def summary(self):
        return {
            "identity": NAME,
            "files": len(self._data),
            "bytes": sum(map(len, self._data.values())),
            "whisper_mappings": len(self._spellings),
            "nemo_tables": sum(name.endswith(".tsv") for name in self._data),
            "nemo_rows": {name.removeprefix("nemo/"): len(self.nemo_rows(name.removeprefix("nemo/")))
                          for name in sorted(self._data) if name.endswith(".tsv")},
        }


def parse_pronunciations(text):
    """Parse plain two-column MFA data without merging lexical or phonetic identities."""
    entries = {}
    for line in text.splitlines():
        if not line:
            continue
        fields = line.split("\t")
        if len(fields) != 2 or not fields[0] or not fields[1].split():
            raise ValueError("Expected a plain two-column MFA pronunciation dictionary")
        entries.setdefault(fields[0], []).append(tuple(fields[1].split()))
    return {word: tuple(readings) for word, readings in entries.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mfa-dictionary", type=Path, help="Optional local copy of the pinned plain dictionary")
    args = parser.parse_args()
    catalog = Catalog()
    report = catalog.summary()
    if args.mfa_dictionary:
        pronunciations = catalog.mfa_uk(args.mfa_dictionary)
        report["mfa_words"] = len(pronunciations)
        report["mfa_pronunciations"] = sum(map(len, pronunciations.values()))
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
