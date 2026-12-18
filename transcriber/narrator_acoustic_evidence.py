"""Run a separate local Vosk recognizer on retained WAVs; evidence only, never acceptance."""
import argparse
import hashlib
import importlib.metadata
import io
from pathlib import Path
import platform
import re

from . import narrator_equivalence_v3 as equivalence, narrator_recovery_plan as recovery
from .narrator_qualification import canonical, is_digest, sha
from .narrator_synthesis import SynthesisError, audio_info, bounded_audio, read_object, seal

SCHEMA = "fitbaus.narrator-acoustic-evidence/v1"
VOSK_VERSION = "0.3.45"
# Vosk 0.3.45 is published for Linux and Windows only. 0.3.44 is the newest macOS build (universal2), and the
# recovery trial runs on Apple Silicon. Each platform has exactly one accepted version, recorded in the identity.
PLATFORM_VOSK_VERSIONS = {"Darwin": "0.3.44"}
STEM = re.compile(r"[0-9]{6}\.l[0-9]\.p[0-9]{2}\.a[0-9]{2}")


def pinned_vosk_version(system=None):
    """The single Vosk release accepted on this platform."""
    return PLATFORM_VOSK_VERSIONS.get(platform.system() if system is None else system, VOSK_VERSION)


def model_digest(directory):
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        raise SynthesisError("Invalid local Vosk model directory")
    digest = hashlib.sha256()
    # Case-sensitive, component-wise order on every platform. Sorting Path objects is case-insensitive on Windows,
    # which gave the same model bytes a different digest there than on macOS and Linux.
    paths = sorted(directory.rglob("*"), key=lambda path: path.relative_to(directory).parts)
    files = 0
    for path in paths:
        if path.is_symlink():
            raise SynthesisError("Model symlinks are not supported")
        if path.is_dir():
            continue
        if not path.is_file():
            raise SynthesisError("Invalid local model file")
        files += 1
        digest.update(path.relative_to(directory).as_posix().encode("utf-8") + b"\0")
        file_digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                file_digest.update(block)
        digest.update(file_digest.digest())
    if not files:
        raise SynthesisError("Empty local model")
    return digest.hexdigest()


class VoskProbe:
    def __init__(self, directory, expected_digest):
        if not is_digest(expected_digest) or model_digest(directory) != expected_digest:
            raise SynthesisError("Local Vosk model digest mismatch")
        version = pinned_vosk_version()
        if importlib.metadata.version("vosk") != version:
            raise SynthesisError("Unsupported Vosk package version")
        from vosk import Model, KaldiRecognizer
        from faster_whisper.audio import decode_audio
        self.model = Model(str(directory))
        self.recognizer = KaldiRecognizer
        self.decode_audio = decode_audio
        self.directory = Path(directory)
        self.identity = {"engine": "vosk-kaldi", "package_version": version,
                         "model_sha256": expected_digest, "language": "en",
                         "sample_rate": 16000, "decoder": "faster_whisper.audio.decode_audio",
                         "decoder_package_version": importlib.metadata.version("faster-whisper"),
                         "source_conditioning": False}

    def transcribe(self, raw):
        import json
        samples = self.decode_audio(io.BytesIO(raw), sampling_rate=16000)
        pcm = (samples.clip(-1, 32767 / 32768) * 32768).astype("<i2").tobytes()
        recognizer = self.recognizer(self.model, 16000)
        recognizer.SetWords(True)
        results = []
        for start in range(0, len(pcm), 8000):
            if recognizer.AcceptWaveform(pcm[start:start + 8000]):
                results.append(json.loads(recognizer.Result()))
        results.append(json.loads(recognizer.FinalResult()))
        return {"transcript": " ".join(r.get("text", "") for r in results).strip(),
                "words": [w for r in results for w in r.get("result", [])]}

    def finish(self):
        if model_digest(self.directory) != self.identity["model_sha256"]:
            raise SynthesisError("Local model changed during acoustic run")


def checked_input(directory, request):
    stem = request["stem"]
    if not isinstance(stem, str) or not STEM.fullmatch(stem):
        raise SynthesisError("Invalid acoustic request path")
    record = read_object(directory / (stem + ".json"), 262144)
    raw = bounded_audio(directory / (stem + ".wav"))
    info = audio_info(raw)
    if (sha(canonical(record)) != request["record_sha256"]
            or info["audio_sha256"] != request["audio_sha256"]
            or record["audio_sha256"] != info["audio_sha256"]
            or record["spoken_sha256"] != request["spoken_sha256"]
            or sha(request["expected_spoken"].encode("utf-8")) != request["spoken_sha256"]
            or record["segment_index"] != request["segment_index"]
            or record["piece"] != request["piece"] or record["attempt"] != request["attempt"]
            or record["layout_level"] != request["layout_level"]):
        raise SynthesisError("Retained acoustic request no longer matches its source")
    return raw


def run(directory, manifest, probe, *, limit=None):
    directory = Path(directory)
    if directory.is_symlink() or directory.name != manifest.get("parent_job_id"):
        raise SynthesisError("Wrong parent job directory")
    recovery.checked_recovery(manifest)
    from . import narrator_jobs as jobs
    job = jobs.sealed_job(read_object(directory / "job.json", 16384), directory.name)
    if (job["plan_sha256"] != manifest["parent_plan_sha256"]
            or job["policy_sha256"] != manifest["parent_policy_sha256"]
            or job["adapter_sha256"] != manifest["parent_contract_sha256"]):
        raise SynthesisError("Parent identity differs from recovery manifest")
    before = recovery.snapshot(directory)
    requests = manifest["acoustic_requests"]
    if limit is not None and (type(limit) is not int or limit < 1):
        raise SynthesisError("Invalid evidence request limit")
    selected = requests if limit is None else requests[:limit]
    if (not is_digest(probe.identity.get("model_sha256"))
            or probe.identity.get("source_conditioning") is not False
            or probe.identity.get("engine") == manifest["parent_verifier"].get("engine")
            or probe.identity["model_sha256"] == manifest["parent_verifier"].get("model_sha256")):
        raise SynthesisError("Evidence requires a distinct, unconditioned recognizer identity")
    rows = []
    for request in selected:
        raw = checked_input(directory, request)
        record = read_object(directory / (request["stem"] + ".json"), 262144)
        if (record["job_id"] != job["job_id"] or record["policy_sha256"] != job["policy_sha256"]
                or sha(canonical(record)) != request["record_sha256"]):
            raise SynthesisError("Acoustic request belongs to another job or policy")
        result = probe.transcribe(raw)
        if not isinstance(result, dict) or not isinstance(result.get("transcript"), str):
            raise SynthesisError("Acoustic probe returned invalid evidence")
        try:
            edits = equivalence.compare(request["expected_spoken"], result["transcript"])["edits"]
            status = "no-edits" if not edits else "variant-only" if all(e["kind"] == "variant" for e in edits) else "differences"
        except (ValueError, OverflowError):
            edits, status = [], "unscorable"
        rows.append({"request": request, "recognition": result, "comparison": status, "edits": edits,
                     "acceptance_authorized": False})
    probe.finish()
    if before != recovery.snapshot(directory):
        raise SynthesisError("Parent job changed during acoustic evidence collection")
    return seal({"schema": SCHEMA, "recovery_sha256": manifest["recovery_sha256"],
                 "parent_job_id": job["job_id"], "probe": probe.identity, "total_requests": len(requests),
                 "processed_requests": len(rows), "complete": len(rows) == len(requests),
                 "acceptance_authorized": False, "rows": rows}, "evidence_sha256")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--model-sha256")
    parser.add_argument("--job", type=Path)
    parser.add_argument("--recovery", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--print-model-sha256", action="store_true")
    args = parser.parse_args()
    if args.print_model_sha256:
        print(model_digest(args.model))
        return
    if not all((args.model_sha256, args.job, args.recovery, args.out)):
        parser.error("Evidence collection requires --model-sha256, --job, --recovery and --out")
    manifest = recovery.checked_recovery(read_object(args.recovery, recovery.MAX_PLAN_BYTES))
    report = run(args.job, manifest, VoskProbe(args.model, args.model_sha256), limit=args.limit)
    recovery.write_new(args.out, report, args.job)
    print(report["evidence_sha256"], report["processed_requests"], "/", report["total_requests"])


if __name__ == "__main__":
    main()
