import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import threading

from transcriber.narrator_source import MAX_SOURCE_BYTES, SourcePreparationError, prepare_epub
from transcriber.narrator_synthesis import (
    MAX_JSON_BYTES, SynthesisError, atomic_bytes, bounded_audio, canonical, checkpoint,
    checked_source, create_plan, is_digest, read_object, review_template, seal,
)

ROOT = Path(__file__).resolve().parents[2]
MAX_UPLOAD_BYTES = MAX_SOURCE_BYTES
MAX_SECTION_CHARS = 128_000
MAX_CONFIG_BYTES = 16_384
MAX_OUTPUT_TAIL = 65_536
MAX_PREVIEW_SEGMENTS = 4
CONFIG_KEYS = {"distribution", "python", "breeze_checkout", "model", "model_sha256",
               "profile", "reference_audio", "reference_text", "work_dir"}
LINUX_PATHS = CONFIG_KEYS - {"distribution", "model_sha256", "work_dir"}


class NarratorUIError(ValueError):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def read_config():
    if os.name != "nt":
        raise NarratorUIError("The Narrator preview currently requires Windows with WSL2.")
    path = os.environ.get("FITBAUS_NARRATOR_CONFIG")
    local = os.environ.get("LOCALAPPDATA")
    if not path and not local:
        raise NarratorUIError("Configure the private Narrator settings on this machine.")
    try:
        config_path = Path(path) if path else Path(local) / "FitBaus" / "narrator.json"
        if not config_path.is_absolute() or config_path.resolve().is_relative_to(ROOT):
            raise ValueError()
        with config_path.open("rb") as stream:
            raw = stream.read(MAX_CONFIG_BYTES + 1)
        if len(raw) > MAX_CONFIG_BYTES:
            raise ValueError()
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) != CONFIG_KEYS:
            raise ValueError()
        if any(not isinstance(v, str) or not v or len(v) > 4096 or "\x00" in v
               or "\n" in v or "\r" in v for v in value.values()):
            raise ValueError()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value["distribution"]):
            raise ValueError()
        if not is_digest(value["model_sha256"]):
            raise ValueError()
        if any(not PurePosixPath(value[k]).is_absolute() for k in LINUX_PATHS):
            raise ValueError()
        parent = Path(value["work_dir"])
        if not parent.is_absolute() or parent.resolve().is_relative_to(ROOT):
            raise ValueError()
        value["work_dir"] = str(parent.resolve() / "fitbaus-narrator-preview")
        return value
    except (OSError, ValueError, TypeError, RecursionError):
        raise NarratorUIError("Configure the private Narrator JSON as described in docs/NARRATOR.md.") from None


def source_summary(source):
    if source is None:
        return None
    return {"manifest_sha256": source["manifest_sha256"], "title": source["title"],
            "author": source["author"], "word_count": source["word_count"],
            "sections": [{"index": r["index"], "word_count": r["word_count"],
                          "eligible": bool(r["text"].strip()) and len(r["text"]) <= MAX_SECTION_CHARS}
                         for r in source["sections"]]}


def selected_section(source, digest, index):
    if source is None or digest != source["manifest_sha256"]:
        raise NarratorUIError("Source changed; select the EPUB again.", 409)
    if type(index) is not int or not 0 <= index < len(source["sections"]):
        raise NarratorUIError("Unknown source section.", 404)
    row = source["sections"][index]
    if not row["text"].strip() or len(row["text"]) > MAX_SECTION_CHARS:
        raise NarratorUIError("Choose a nonempty section within the preview size limit.")
    return row


def preview_plan(source, request):
    required = {"manifest_sha256", "section", "reviewed", "license"}
    if (not isinstance(request, dict) or set(request) not in (required, required | {"max_new"})
            or request["reviewed"] is not True or request["license"] is not True):
        raise NarratorUIError("Explicit source review and research-license acknowledgement are required.")
    budget = request.get("max_new", 1)
    if type(budget) is not int or not 1 <= budget <= MAX_PREVIEW_SEGMENTS:
        raise NarratorUIError("Choose between one and four new preview segments.")
    row = selected_section(source, request["manifest_sha256"], request["section"])
    review = review_template(source)
    for item in review["sections"]:
        if item["index"] == row["index"]:
            item.update(decision="include", reason="Operator reviewed selected section and findings for research preview.")
        else:
            item.update(decision="omit", reason="Operator selected only one section for research preview.")
    return review, create_plan(source, review)


def persist(path, raw):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise SynthesisError("Invalid private preview destination")
    if path.exists():
        with path.open("rb") as stream:
            if stream.read(len(raw) + 1) != raw:
                raise SynthesisError("Existing preview input changed")
    else:
        atomic_bytes(path, raw)


def wsl_path(config, path):
    result = subprocess.run(["wsl.exe", "--distribution", config["distribution"], "--exec",
                             "wslpath", "-a", "-u", str(path)], capture_output=True,
                            timeout=20, check=True)
    value = result.stdout.decode("utf-8").strip()
    if not PurePosixPath(value).is_absolute() or "\n" in value or "\x00" in value:
        raise SynthesisError("Cannot resolve shared WSL path")
    return value


def command_for(config, directory, max_new=1):
    prefix = ["wsl.exe", "--distribution", config["distribution"],
              "--cd", wsl_path(config, ROOT), "--exec", config["python"],
              "-B", "-m", "transcriber.narrator_breeze", "research-run"]
    for name in ("source", "review", "plan"):
        prefix += ["--" + name, wsl_path(config, directory / (name + ".json"))]
    for name in ("profile", "reference_audio", "reference_text", "breeze_checkout", "model", "model_sha256"):
        prefix += ["--" + name.replace("_", "-"), config[name]]
    return prefix + ["--work-dir", wsl_path(config, directory.parent.parent),
                     "--max-new", str(max_new), "--accept-research-license"]


def run_command(command):
    tail = b""
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        while True:
            block = process.stdout.read(4096)
            if not block:
                break
            tail = (tail + block)[-MAX_OUTPUT_TAIL:]
        result = process.wait()
    if result:
        if b"GPU is reserved by" in tail:
            raise NarratorUIError("GPU is reserved by another workload. Wait for it to finish.", 409)
        raise NarratorUIError("Breeze did not complete. Check the local WSL runtime, model, B1 reference and GPU reservation.")
    for line in reversed(tail.splitlines()):
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict) and is_digest(value.get("job_id")):
            return value
    raise SynthesisError("Missing Breeze completion report")


def verified_audio(root, plan, result, index):
    job_id = result.get("job_id")
    completed = result.get("completed_segments")
    if (not is_digest(job_id) or type(completed) is not int
            or not 0 <= completed <= plan["segment_count"]
            or type(index) is not int or not 0 <= index < completed):
        raise SynthesisError("Invalid preview checkpoint identity")
    directory = root / "narrator-research" / job_id
    if directory.is_symlink() or directory.parent.is_symlink():
        raise SynthesisError("Invalid private job directory")
    job = read_object(directory / "job.json", 16384)
    if (job.get("job_id") != job_id or job.get("plan_sha256") != plan["plan_sha256"]
            or job.get("segment_count") != plan["segment_count"]
            or job.get("adapter_sha256") != result.get("adapter_sha256")
            or not is_digest(job.get("adapter_sha256"))
            or job.get("research_only") is not True
            or seal({k: v for k, v in job.items() if k != "job_id"}, "job_id") != job):
        raise SynthesisError("Preview job metadata changed")
    stem = f"{index:06d}"
    raw = bounded_audio(directory / (stem + ".wav"))
    marker = read_object(directory / (stem + ".json"), 16384)
    if canonical(marker) != canonical(checkpoint(job_id, plan["segments"][index], raw)):
        raise SynthesisError("Preview audio checkpoint changed")
    return raw


def render_preview(config, source, review, plan, max_new=1):
    root = Path(config["work_dir"])
    if root.is_symlink() or root.resolve().is_relative_to(ROOT):
        raise SynthesisError("Invalid private preview workspace")
    inputs = root / "inputs"
    directory = inputs / plan["plan_sha256"]
    if inputs.is_symlink() or directory.is_symlink():
        raise SynthesisError("Invalid preview input directory")
    directory.mkdir(parents=True, exist_ok=True)
    for name, value in (("source", source), ("review", review), ("plan", plan)):
        persist(directory / (name + ".json"), canonical(value))
    result = run_command(command_for(config, directory, max_new))
    completed = result.get("completed_segments")
    if (result.get("research_only") is not True or result.get("synthesis_qualified") is not False
            or result.get("model_sha256") != config["model_sha256"]
            or type(completed) is not int or not 1 <= completed <= plan["segment_count"]
            or result.get("segment_count") != plan["segment_count"]):
        raise SynthesisError("Invalid Breeze completion report")
    verified_audio(root, plan, result, completed - 1)
    return root, result


class NarratorWorkbench:
    def __init__(self):
        self.lock = threading.Lock()
        self.source = None
        self.running = False
        self.result = None
        self.state = "idle"
        self.error = None

    def status(self):
        try:
            read_config()
            configuration = None
        except NarratorUIError as error:
            configuration = str(error)
        with self.lock:
            output = None
            if self.result:
                _, plan, result = self.result
                index = result["completed_segments"] - 1
                output = {"job_id": result["job_id"], "section": plan["segments"][index]["section_index"],
                          "index": index, "text": plan["segments"][index]["text"],
                          "completed_segments": result["completed_segments"],
                          "segment_count": plan["segment_count"],
                          "segments": [{"index": s["index"], "text": s["text"]}
                                       for s in plan["segments"][:result["completed_segments"]]]}
            return {"source": source_summary(self.source), "running": self.running,
                    "state": self.state, "error": self.error,
                    "configuration_error": configuration, "preview": output}

    def prepare(self, raw):
        if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_UPLOAD_BYTES:
            raise NarratorUIError("Invalid EPUB upload.", 413)
        with self.lock:
            if self.running:
                raise NarratorUIError("Wait for the current preview to finish.", 409)
            try:
                source = prepare_epub(raw)
                checked_source(source)
                if len(canonical(source)) > MAX_JSON_BYTES:
                    raise SynthesisError("Source manifest exceeds preview limit")
            except (SourcePreparationError, SynthesisError, ValueError, RecursionError):
                raise NarratorUIError("EPUB extraction failed or exceeded the preview limits.") from None
            self.source = source
            self.result = None
            self.state = "idle"
            self.error = None
            return source_summary(source)

    def section(self, digest, index):
        with self.lock:
            return dict(selected_section(self.source, digest, index))

    def start(self, request):
        with self.lock:
            if self.running:
                raise NarratorUIError("A Narrator preview is already running.", 409)
            try:
                review, plan = preview_plan(self.source, request)
            except SynthesisError:
                raise NarratorUIError("The selected source could not form a valid preview plan.") from None
            config = read_config()
            source = self.source
            self.running = True
            self.state = "running"
            self.error = None
            self.result = None
            worker = threading.Thread(target=self.run,
                                      args=(config, source, review, plan, request.get("max_new", 1)),
                                      daemon=False)
            try:
                worker.start()
            except RuntimeError:
                self.running = False
                self.state = "failed"
                raise NarratorUIError("Cannot start the local preview worker.", 500) from None

    def run(self, config, source, review, plan, max_new=1):
        result = None
        error = None
        try:
            root, report = render_preview(config, source, review, plan, max_new)
            result = (root, plan, report)
        except NarratorUIError as failure:
            error = str(failure)
        except Exception:
            error = "Preview failed; check the local runtime and GPU reservation."
        finally:
            with self.lock:
                self.result = result
                self.error = error
                self.state = "ready" if result else "failed"
                self.running = False

    def audio(self, job, index):
        with self.lock:
            if self.result is None:
                raise NarratorUIError("Preview audio unavailable.", 404)
            root, plan, result = self.result
            if (job != result["job_id"] or type(index) is not int
                    or not 0 <= index < result["completed_segments"]):
                raise NarratorUIError("Preview audio unavailable.", 404)
            try:
                return verified_audio(root, plan, result, index)
            except (OSError, SynthesisError, ValueError):
                raise NarratorUIError("Preview audio failed integrity verification.", 404) from None
