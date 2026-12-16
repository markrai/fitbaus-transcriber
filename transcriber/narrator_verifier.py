import argparse
from array import array
from contextlib import contextmanager
import hashlib
import json
from operator import mul
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

from . import narrator_content, narrator_content_v4, narrator_edges
from .narrator_lab_text import duration_ratio, equivalence_score, piece_verdict
from .narrator_synthesis import SynthesisError


PROTOCOL = "fitbaus.narrator-verifier/v1"
SILENCE_DBFS = -45.0
WINDOW_S = 0.02
MAX_LEADING_SILENCE_S = 1.0
HELLO_TIMEOUT_S = 180
TRANSCRIBE_TIMEOUT_S = 300
VERIFIER_PACKAGES = ("mlx-whisper", "mlx", "faster-whisper", "av", "numpy", "huggingface-hub")


class VerificationUnavailable(SynthesisError):
    pass


def edit_runs(changes):
    best = {"deletion": 0, "insertion": 0}
    current, length = None, 0
    for change in changes:
        op = change["op"]
        if op in best:
            length = length + 1 if op == current else 1
            current = op
            best[op] = max(best[op], length)
        else:
            current, length = None, 0
    return best


def silences(raw_pcm, sample_rate=24000):
    samples = array("h")
    samples.frombytes(raw_pcm[:len(raw_pcm) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    width = int(WINDOW_S * sample_rate)
    count = len(samples) // width
    limit = width * (32768 * 10 ** (SILENCE_DBFS / 20)) ** 2
    quiet = [sum(map(mul, window, window)) < limit
             for window in (samples[i * width:(i + 1) * width] for i in range(count))]
    if not quiet:
        return {"leading_s": 0.0, "internal_s": 0.0, "trailing_s": 0.0}
    if all(quiet):
        total = count * WINDOW_S
        return {"leading_s": total, "internal_s": 0.0, "trailing_s": total}
    lead = quiet.index(False)
    trail = quiet[::-1].index(False)
    longest = current = 0
    for value in quiet[lead:count - trail]:
        current = current + 1 if value else 0
        longest = max(longest, current)
    return {"leading_s": round(lead * WINDOW_S, 3), "internal_s": round(longest * WINDOW_S, 3),
            "trailing_s": round(trail * WINDOW_S, 3)}


def pcm(raw_wav):
    import io
    import wave

    with wave.open(io.BytesIO(raw_wav), "rb") as stream:
        return stream.readframes(stream.getnframes())


def edge_verdict(rules, source_text, transcript, edges):
    """risk-v2 opening and closing checks: accept, reject (confirmed missing words) or review (unresolved).

    A primary flag never rejects on its own. The piece is re-transcribed with the preceding accepted audio
    (or silence) before it and silence after it; only missing words that the corroborating reading also lacks
    reject the attempt. Misrecognised words, or readings that disagree, go to human review instead of being
    regenerated or accepted. With `word_review_deletions` (policy r4), missing words that both readings
    lack but that fall below the rejection floor, such as a single word, go to review as `edge-word-missing`;
    the rejection floor then applies inside sentences too."""
    if not isinstance(edges, dict) or set(edges) != {"inside", "context_text", "corroborate"}:
        raise SynthesisError("risk-v2 verification needs the piece's edge context")
    limits = rules["edges"]
    primary = narrator_edges.measure(source_text, transcript)
    found = narrator_edges.flags(primary, limits, edges["inside"])
    evidence = {"inside": edges["inside"], "primary": primary, "flags": found, "corroboration": None}
    if not found:
        return "accept", [], evidence
    reading = edges["corroborate"]()
    if not isinstance(reading, dict) or not isinstance(reading.get("transcript"), str):
        raise SynthesisError("Edge corroboration returned no transcript")
    counts = narrator_edges.measure(source_text, reading["transcript"], edges["context_text"])
    confirmed = narrator_edges.flags(counts, limits, edges["inside"])
    evidence["corroboration"] = {"transcript": reading["transcript"], "context": reading.get("context"),
                                 "counts": counts, "flags": confirmed}
    if not confirmed:
        return "accept", [], evidence
    word = limits.get("word_review_deletions")
    opening_floor = (limits["inside_opening_edits"] if edges["inside"] and word is None
                     else limits["opening_deletions"])
    opening = (min(primary["opening_deletions"], counts["opening_deletions"])
               if "opening" in confirmed and "opening" in found else 0)
    closing = (min(primary["closing_deletions"], counts["closing_deletions"])
               if "closing" in confirmed and "closing" in found else 0)
    if opening >= opening_floor or closing >= limits["closing_deletions"]:
        return "reject", ["edge-omission"], evidence
    if word is not None and max(opening, closing) >= word:
        return "review", ["edge-word-missing"], evidence
    return "review", ["edge-uncertain"], evidence


def content_result(rules, content_class, source_text, transcript, checks, reasons, edges):
    """risk-v3 and risk-v4: every word of a piece whose duration and silences are sound. Structured text is judged the same way."""
    disposition = "reject"
    if not reasons:
        try:
            judge = narrator_content if rules["name"] == "risk-v3" else narrator_content_v4
            disposition, reasons, checks["content"] = judge.content_verdict(rules, source_text, transcript, edges)
        except ValueError:
            reasons = ["unscorable"]
    return {"policy": rules["name"], "content_class": content_class, "check": "content", "transcript": transcript,
            "checks": checks, "passed": not reasons, "reasons": sorted(set(reasons)), "disposition": disposition}


def verdict(policy, content_class, source_text, transcript, raw_wav, render, edges=None):
    rules = policy["verification"]
    reasons = []
    audio_s = render["audio_s"]
    if render.get("token_limited"):
        reasons.append("token-limit")
    ratio = duration_ratio(source_text, audio_s)
    if ratio < rules["min_duration_ratio"]:
        reasons.append("duration-short")
    if ratio > rules["max_duration_ratio"]:
        reasons.append("duration-long")
    if audio_s > policy["segmentation"]["max_audio_s"]:
        reasons.append("over-cap")
    quiet = silences(pcm(raw_wav))
    if (quiet["leading_s"] > MAX_LEADING_SILENCE_S or quiet["internal_s"] > rules["max_silence_s"]
            or quiet["trailing_s"] > rules["max_silence_s"]):
        reasons.append("silence")
    checks = {"duration_ratio": ratio, "silence": quiet}
    if rules["name"] in ("risk-v3", "risk-v4"):
        return content_result(rules, content_class, source_text, transcript, checks, reasons, edges)
    try:
        score = equivalence_score(source_text, transcript)
    except ValueError:
        score = None
    if score is None:
        reasons.append("unscorable")
    else:
        runs = edit_runs(score["changes"])
        checks.update(word_error_rate=score["word_error_rate"], deletion_run=runs["deletion"],
                      insertion_run=runs["insertion"], ending_exact=score["ending_exact"])
        if not score["transcript_words"]:
            reasons.append("omission")
        if runs["deletion"] >= rules["max_run_words"]:
            reasons.append("omission")
        if runs["insertion"] >= rules["max_run_words"]:
            reasons.append("repetition")
        if content_class == "structured" or rules[content_class] == "strict":
            strict = piece_verdict(score)
            checks["material_edits"] = strict["material_edits"]
            if not strict["passed"]:
                reasons.append("mismatch")
    disposition = None
    if rules["name"] == "risk-v2":
        disposition = "reject" if reasons else "accept"
        if not reasons and content_class == "prose":
            disposition, extra, checks["edges"] = edge_verdict(rules, source_text, transcript, edges)
            reasons.extend(extra)
    reasons = sorted(set(reasons))
    result = {"policy": rules["name"], "content_class": content_class,
              "check": rules["structured"] if content_class == "structured" else rules[content_class],
              "transcript": transcript, "checks": checks, "passed": not reasons, "reasons": reasons}
    if disposition is not None:
        result["disposition"] = disposition
    return result


def model_directory(model):
    from huggingface_hub import snapshot_download
    return Path(snapshot_download(model, local_files_only=True))


def directory_digest(directory):
    digest = hashlib.sha256()
    for path in sorted(p for p in directory.rglob("*") if p.is_file()):
        digest.update(path.relative_to(directory).as_posix().encode("utf-8") + b"\0")
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
        digest.update(b"\0")
    return digest.hexdigest()


def serve(model):
    os.environ["HF_HUB_OFFLINE"] = "1"
    import importlib.metadata
    import platform

    import mlx.core as mx
    import mlx_whisper
    from faster_whisper.audio import decode_audio

    mx.set_cache_limit(1 << 30)
    directory = model_directory(model)
    identity = {"protocol": PROTOCOL, "engine": "mlx-whisper", "model": model,
                "model_sha256": directory_digest(directory), "python": platform.python_version(),
                "packages": {name: importlib.metadata.version(name) for name in VERIFIER_PACKAGES},
                "decode": "faster_whisper.audio.decode_audio 16 kHz",
                "options": {"language": "en", "temperature": 0.0, "condition_on_previous_text": False}}
    print(json.dumps({"hello": identity}, sort_keys=True), flush=True)
    for line in sys.stdin:
        try:
            request = json.loads(line)
            started = time.perf_counter()
            text = mlx_whisper.transcribe(decode_audio(request["path"], sampling_rate=16000),
                                          path_or_hf_repo=str(directory), language="en", temperature=0.0,
                                          condition_on_previous_text=False)["text"].strip()
            response = {"id": request["id"], "transcript": text, "verify_s": time.perf_counter() - started}
        except Exception as error:
            response = {"id": request.get("id") if isinstance(request, dict) else None,
                        "error": type(error).__name__}
        print(json.dumps(response, sort_keys=True), flush=True)


class VerifierClient:
    MAX_BATCH_REQUESTS = 64

    def __init__(self, python, model, root):
        if not Path(python).is_absolute():
            raise VerificationUnavailable("Configure an absolute local verifier Python.")
        self.command = [python, "-B", "-m", "transcriber.narrator_verifier", "serve", "--model", model]
        self.environment = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
                            "PYTHONPATH": str(root)}
        self.environment.pop("FITBAUS_GPU_OWNER_TOKEN", None)
        self.root = root
        self.process = None
        self.identity = None
        self.counter = 0
        self.starts = 0
        self.load_s = 0.0
        self.verify_s = 0.0
        self._batch_remaining = None
        self._batch_started = False
        self.batches = 0
        self.identity = self.start()
        self.stop()

    def start(self):
        if self.process is not None or (self._batch_remaining is not None and self._batch_started):
            raise VerificationUnavailable("Local verifier session cannot be restarted.")
        if self._batch_remaining is not None:
            self._batch_started = True
        started = time.perf_counter()
        try:
            self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, env=self.environment, text=True,
                                            encoding="utf-8", cwd=str(self.root))
        except OSError:
            self.process = None
            raise VerificationUnavailable("Local verifier could not start.") from None
        self.lines = queue.Queue()
        threading.Thread(target=self.pump, args=(self.process, self.lines), daemon=True).start()
        hello = self.read(HELLO_TIMEOUT_S)
        identity = hello.get("hello")
        if not isinstance(identity, dict) or identity.get("protocol") != PROTOCOL:
            self.stop()
            raise VerificationUnavailable("Local verifier did not identify itself.")
        if self.identity is not None and identity != self.identity:
            self.stop()
            raise VerificationUnavailable("Local verifier changed during the run.")
        self.starts += 1
        self.load_s += time.perf_counter() - started
        return identity

    @staticmethod
    def pump(process, lines):
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    def read(self, timeout):
        try:
            line = self.lines.get(timeout=timeout)
        except queue.Empty:
            self.stop()
            raise VerificationUnavailable("Local verifier timed out.") from None
        if line is None:
            self.stop()
            raise VerificationUnavailable("Local verifier stopped unexpectedly.")
        try:
            value = json.loads(line)
        except ValueError:
            self.stop()
            raise VerificationUnavailable("Local verifier returned an invalid response.") from None
        if not isinstance(value, dict):
            self.stop()
            raise VerificationUnavailable("Local verifier returned an invalid response.")
        return value

    @contextmanager
    def exclusive_batch(self, renderer, max_requests):
        if type(max_requests) is not int or not 1 <= max_requests <= self.MAX_BATCH_REQUESTS:
            raise VerificationUnavailable("Invalid local verifier batch request limit.")
        if self._batch_remaining is not None or self.process is not None:
            raise VerificationUnavailable("A local verifier session is already active.")
        renderer.begin_verification()
        self._batch_remaining = max_requests
        self._batch_started = False
        try:
            self.start()
            self.batches += 1
            yield self
        finally:
            try:
                self.stop()
            finally:
                self._batch_remaining = None
                self._batch_started = False
            renderer.end_verification()

    def transcribe(self, path):
        batched = self._batch_remaining is not None
        if batched:
            if self._batch_remaining <= 0 or self.process is None:
                self.stop()
                raise VerificationUnavailable("Local verifier batch exhausted or failed; close the session.")
            self._batch_remaining -= 1
        else:
            self.start()
        try:
            self.counter += 1
            try:
                self.process.stdin.write(json.dumps({"id": self.counter, "path": str(path)}) + "\n")
                self.process.stdin.flush()
            except (OSError, ValueError):
                raise VerificationUnavailable("Local verifier stopped unexpectedly.") from None
            response = self.read(TRANSCRIBE_TIMEOUT_S)
            if (response.get("id") != self.counter or "error" in response
                    or not isinstance(response.get("transcript"), str)):
                raise VerificationUnavailable("Local verifier failed to transcribe a narration piece.")
            self.verify_s += float(response.get("verify_s", 0.0))
            return response["transcript"]
        except BaseException:
            if batched:
                self.stop()
            raise
        finally:
            if not batched:
                self.stop()

    def stop(self):
        process = self.process
        if process is None:
            return
        if process.poll() is None:
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if process.stdout is not None:
            process.stdout.close()
        self.process = None

    def close(self):
        self.stop()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local narration verifier service (JSON lines)")
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("serve")
    run.add_argument("--model", required=True)
    args = parser.parse_args(argv)
    serve(args.model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
