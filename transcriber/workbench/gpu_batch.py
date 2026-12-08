import json
import multiprocessing
import queue
import re
import signal
import struct
import threading

from transcriber.backends.cuda import GpuEngine
from transcriber.contract import Cue, MAX_CUES, MAX_TIME_MS, MAX_WINDOW_MS
from transcriber.engine import BYTES_PER_MS, MAX_DECODE_BYTES
from transcriber.gpu_ownership import acquire, release, verify_worker_token


HEADER = struct.Struct("!QQ")
MAX_REQUEST = HEADER.size + MAX_DECODE_BYTES
MAX_RESPONSE = 1024 * 1024
INFERENCE_TIMEOUT = 1200
EXIT_GRACE = 10
TERMINATE_GRACE = 5


class GpuBatchError(RuntimeError):
    pass


def validate_request(pcm, start, end):
    if (type(start) is not int or type(end) is not int
            or not 0 <= start < end <= MAX_TIME_MS or end - start > MAX_WINDOW_MS
            or not isinstance(pcm, bytes) or not pcm or len(pcm) % 2
            or len(pcm) > (end - start) * BYTES_PER_MS):
        raise GpuBatchError("Invalid GPU transcription request")


def encode_cues(cues):
    raw = json.dumps([{"start_ms": cue.start_ms, "end_ms": cue.end_ms, "text": cue.text}
                      for cue in cues], ensure_ascii=True, separators=(",", ":")).encode("ascii")
    if len(raw) > MAX_RESPONSE:
        raise GpuBatchError("GPU response exceeds size limit")
    return raw


def decode_cues(raw, start, end):
    try:
        rows = json.loads(raw)
        if not isinstance(rows, list) or len(rows) > MAX_CUES:
            raise ValueError()
        previous = start
        cues = []
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"start_ms", "end_ms", "text"}:
                raise ValueError()
            cue = Cue(row["start_ms"], row["end_ms"], row["text"])
            if cue.start_ms < previous or cue.end_ms > end:
                raise ValueError()
            previous = cue.end_ms
            cues.append(cue)
        return tuple(cues)
    except (ValueError, TypeError, RecursionError):
        raise GpuBatchError("Invalid GPU worker response") from None


def serve(connection, engine):
    while True:
        try:
            request = connection.recv_bytes(MAX_REQUEST)
        except EOFError:
            return
        if len(request) < HEADER.size:
            raise GpuBatchError("Invalid GPU worker request")
        start, end = HEADER.unpack_from(request)
        pcm = request[HEADER.size:]
        validate_request(pcm, start, end)
        cues = engine.transcribe(pcm, start, end)
        connection.send_bytes(encode_cues(cues))


def worker_main(connection, language, token):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        verify_worker_token("heavy", token)
        serve(connection, GpuEngine(language))
    except Exception:
        raise SystemExit("GPU worker failed; check CUDA, model availability and local resources") from None
    finally:
        connection.close()


class BatchGpuEngine:
    def __init__(self, language, *, root=None, target=worker_main, timeout=INFERENCE_TIMEOUT):
        if not isinstance(language, str) or not re.fullmatch(r"auto|[a-z]{2}", language):
            raise ValueError("Invalid GPU transcription language")
        self.language = language
        self.root = root
        self.target = target
        self.timeout = timeout
        self.context = multiprocessing.get_context("spawn")
        self.process = None
        self.connection = None
        self.lease = None

    def start(self):
        if self.lease is not None:
            raise GpuBatchError("Previous GPU ownership has not been cleared")
        self.lease = acquire("heavy", self.root)
        directory, owner = self.lease
        child = None
        attempted = False
        try:
            self.connection, child = self.context.Pipe(duplex=True)
            self.process = self.context.Process(target=self.target,
                                                args=(child, self.language, owner["token"]),
                                                daemon=False)
            attempted = True
            self.process.start()
        except (OSError, RuntimeError, ValueError):
            if self.connection is not None:
                self.connection.close()
                self.connection = None
            if not attempted:
                self.process = None
                release(directory, owner)
                self.lease = None
            raise GpuBatchError("Cannot start GPU worker; inspect reservation status before retrying") from None
        finally:
            if child is not None:
                child.close()

    def _stop(self, force=False):
        if self.lease is None:
            return
        process = self.process
        if process is None or process.pid is None:
            raise GpuBatchError("GPU worker exit is unconfirmed; reservation retained")
        if not force and self.connection is not None:
            self.connection.close()
            self.connection = None
        try:
            if not force:
                process.join(EXIT_GRACE)
            if process.is_alive():
                process.terminate()
                process.join(TERMINATE_GRACE)
            if process.is_alive():
                process.kill()
                process.join(TERMINATE_GRACE)
            if process.is_alive() or process.exitcode is None:
                raise GpuBatchError("GPU worker exit is unconfirmed; reservation retained")
            exitcode = process.exitcode
        except (OSError, ValueError, AssertionError):
            raise GpuBatchError("GPU worker exit is unconfirmed; reservation retained") from None
        finally:
            if self.connection is not None:
                self.connection.close()
                self.connection = None
        process.close()
        self.process = None
        release(*self.lease)
        self.lease = None
        if exitcode != 0 and not force:
            raise GpuBatchError("GPU worker exited unsuccessfully; reservation released after exit")

    def close(self):
        self._stop()

    def transcribe(self, pcm, start, end):
        validate_request(pcm, start, end)
        if self.process is None or self.connection is None:
            raise GpuBatchError("GPU worker is not active; start a new batch")
        connection = self.connection
        results = queue.Queue(maxsize=1)

        def exchange():
            try:
                connection.send_bytes(HEADER.pack(start, end) + pcm)
                results.put((True, connection.recv_bytes(MAX_RESPONSE)))
            except (EOFError, OSError, ValueError):
                results.put((False, None))

        thread = threading.Thread(target=exchange, daemon=True)
        try:
            thread.start()
            ok, raw = results.get(timeout=self.timeout)
            if not ok:
                raise GpuBatchError("GPU worker connection failed")
            return decode_cues(raw, start, start + len(pcm) // BYTES_PER_MS)
        except queue.Empty:
            self._stop(force=True)
            raise GpuBatchError("GPU transcription timed out; retained checkpoints are reusable") from None
        except BaseException:
            self._stop(force=True)
            raise
        finally:
            if thread.ident is not None:
                thread.join(TERMINATE_GRACE)
