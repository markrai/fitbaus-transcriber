"""Read-only cached speech adapter and private offline source refinement command."""

import argparse
import json
import sqlite3
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

from .audiobookshelf import Audiobookshelf, SourceError
from .jobs import JobStore, QueueError, MAX_RESULT_BYTES
from .narrator_synthesis import SynthesisError, canonical, seal
from .narrator_source_store import MAX_BUNDLE_BYTES, validate_bundle, verify_remote
from .storage_snapshot import read_snapshot
from . import narrator_cached_anchor_candidate as anchored
from .workbench import narrator_screen_candidate as screen


def cached_evidence(path, manifest, profile):
    result = {"manifest": manifest, "profile": profile, "windows": []}
    anchored.checked_inventory(result, manifest)
    path = Path(path)
    if path.is_symlink():
        raise SynthesisError("Invalid retained transcript database")
    if not path.exists():
        return result
    if not path.is_file():
        raise SynthesisError("Invalid retained transcript database")
    deadline = time.monotonic() + 30
    total = 0
    with read_snapshot(SimpleNamespace(path=path), deadline) as db:
        rows = db.execute("""
            SELECT id,result_bytes,length(CAST(result AS BLOB)) AS actual_bytes
            FROM jobs WHERE source_id=? AND item_id=? AND revision=? AND profile=? AND state='ready'
            ORDER BY start_ms,end_ms,id LIMIT ?
        """, (manifest["source_id"], manifest["item_id"], manifest["audio_revision"], profile,
              anchored.MAX_WINDOWS + 1)).fetchall()
        if len(rows) > anchored.MAX_WINDOWS:
            raise SynthesisError("Cached speech window limit")
        for row in rows:
            size = row["result_bytes"]
            total += size
            if (type(size) is not int or not 0 < size <= MAX_RESULT_BYTES
                    or row["actual_bytes"] != size or total > MAX_BUNDLE_BYTES // 2
                    or time.monotonic() >= deadline):
                raise SynthesisError("Cached speech evidence exceeds validation budget")
            job = JobStore._job(db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())
            if job.state != "ready" or not isinstance(job.result, str):
                raise SynthesisError("Cached speech job is not ready")
            result["windows"].append({"job_id": job.spec.id, "result": json.loads(job.result)})
    anchored.checked_inventory(result, manifest)
    return result


def refine(data_dir, source, token, raw, binding_id, profile):
    binding, identity, _ = validate_bundle(raw, binding_id, source.config)
    acoustic = json.loads(raw)["candidate"]
    if acoustic["schema"] != screen.SCHEMA:
        raise SynthesisError("Prepare the acoustic source candidate first")
    snapshot = verify_remote(source, token, binding, identity)
    evidence = cached_evidence(Path(data_dir) / "queue" / "jobs.sqlite3", binding["manifest"], profile)
    if not evidence["windows"]:
        return {"binding": binding, "candidate": acoustic}
    candidate = anchored.make_candidate(acoustic, evidence, binding["manifest"])
    if not candidate["speech_refinement"]["changed_pieces"]:
        return {"binding": binding, "candidate": acoustic}
    from .narrator_source_store import remote_snapshot
    from .narrator_synthesis import sha
    if sha(remote_snapshot(source, token, binding, identity)[0]) != snapshot:
        raise SourceError("stale_revision")
    proof = seal({**{k: v for k, v in binding.items() if k != "binding_sha256"},
                  "candidate_sha256": candidate["candidate_sha256"],
                  "timing_granularity": anchored.GRANULARITY,
                  "refinement_provenance": anchored.provenance(candidate)}, "binding_sha256")
    output = {"binding": proof, "candidate": candidate}
    validate_bundle(canonical(output), proof["binding_sha256"], source.config)
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description="Refine private source chunks from cached speech; never transcribes or publishes")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--binding-id", required=True)
    parser.add_argument("--profile", required=True, help="Exact retained transcription profile")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--token-stdin", action="store_true")
    args = parser.parse_args(argv)
    try:
        from .config import Config
        from .__main__ import source_credential
        if (args.bundle.is_symlink() or not args.bundle.is_file() or args.output.exists()
                or args.output.is_symlink() or not args.output.parent.is_dir()):
            raise ValueError("Use a new private output file")
        with args.bundle.open("rb") as stream:
            raw = stream.read(MAX_BUNDLE_BYTES + 1)
        config = Config.from_env()
        with redirect_stdout(sys.stderr):
            token = source_credential(config, args.token_stdin)
            output = refine(config.data_dir, Audiobookshelf(config.source), token, raw,
                            args.binding_id, args.profile)
        import os
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(canonical(output))
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            args.output.unlink(missing_ok=True)
            raise
        print(json.dumps({"binding_sha256": output["binding"]["binding_sha256"],
                          "timing_granularity": output["candidate"]["timing_granularity"],
                          "publication_authorized": False}, separators=(",", ":")))
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError,
            AttributeError, SourceError, QueueError, sqlite3.Error, EOFError):
        print("Cached speech refinement blocked: verify source bundle, revision, profile and private output.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
