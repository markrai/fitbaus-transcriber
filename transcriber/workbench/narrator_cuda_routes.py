from pathlib import Path
import tempfile

from transcriber.narrator_cuda_execution import STORE as EXECUTION_STORE, RUN_SCHEMA
from transcriber.narrator_cuda_mastering import STORE as MASTERED_STORE
from transcriber.narrator_cuda_workbench import SCHEMA
from transcriber.narrator_qualification import MAX_JSON_BYTES, canonical, is_digest, sha
from transcriber.narrator_synthesis import MAX_AUDIO_BYTES, SynthesisError, read_object
from . import narrator_cuda_admission as admission

KEYS = frozenset(("verifier_python", "verifier_model", "verifier_sha256", "reference_profile_sha256"))
PATHS = frozenset(("verifier_python", "verifier_model"))
POLICY = "cuda-bf16-spoken-v4"
PROGRESS = b"FITBAUS_CUDA_EXECUTION_PROGRESS "
MASTERING_PROGRESS = b"FITBAUS_CUDA_MASTERING_PROGRESS "


def enabled(config):
    return config.get("backend") == "cuda"


def workspace(config):
    return Path(config["work_dir"]).parent / "fitbaus-cuda-workbench"


def base(config, plan):
    root = workspace(config)
    directory = root / EXECUTION_STORE / plan["plan_sha256"]
    if any(admission.linked(p) for p in (root, directory.parent, directory)):
        raise SynthesisError("Invalid CUDA Workbench workspace")
    return directory


def inputs(config, plan):
    from . import narrator
    root = Path(config["work_dir"])
    directory = root / "inputs" / plan["plan_sha256"]
    if any(admission.linked(p) for p in (root, directory.parent, directory)):
        raise SynthesisError("Invalid CUDA Workbench inputs")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def persist_inputs(config, source, review, plan, raw):
    from . import narrator
    directory = inputs(config, plan)
    for name, value in (("source", source), ("review", review), ("plan", plan)):
        narrator.persist(directory / (name + ".json"), canonical(value))
    if sha(raw) != source["source_sha256"]:
        raise SynthesisError("Original CUDA EPUB changed")
    narrator.persist(directory / "original.epub", raw)
    return directory


def command(config, module, arguments):
    from . import narrator
    return ["wsl.exe", "--distribution", config["distribution"],
            "--cd", narrator.wsl_path(config, narrator.ROOT), "--exec",
            config["python"], "-B", "-m", module, *arguments]


def common(config, plan, job=None):
    from . import narrator
    root = workspace(config)
    if admission.linked(root):
        raise SynthesisError("Invalid CUDA Workbench root")
    root.mkdir(parents=True, exist_ok=True)
    args = ["--work-dir", narrator.wsl_path(config, root), "--plan-sha256", plan["plan_sha256"]]
    if job is not None:
        args.extend(("--expected-job", job))
    return args


def worker_args(config):
    args = ["--breeze-python", config["python"]]
    for name in ("verifier_python", "breeze_checkout", "model", "profile",
                 "reference_audio", "reference_text", "verifier_model"):
        args.extend(("--" + name.replace("_", "-"), config[name]))
    return args + ["--accept-research-license", "--confirm-turbo-checkpoint"]


def run_bridge(config, plan, job, action, *, index=None, piece=None, attempt=None, choices=None):
    from . import narrator
    directory = inputs(config, plan)
    with tempfile.TemporaryDirectory(prefix=".cuda-bridge-", dir=directory) as temp:
        report = Path(temp) / "report.json"
        args = [action, *common(config, plan, job), "--output", narrator.wsl_path(config, report)]
        for name, value in (("index", index), ("piece", piece), ("attempt", attempt)):
            if value is not None:
                args.extend(("--" + name, str(value)))
        if choices is not None:
            path = Path(temp) / "choices.json"
            narrator.persist(path, canonical(choices))
            args.extend(("--choices", narrator.wsl_path(config, path)))
        receipt = narrator.run_command(command(config, "transcriber.narrator_cuda_workbench", args))
        value = read_object(report, MAX_JSON_BYTES)
        if (receipt != {"job_id": value.get("job_id"), "report_sha256": sha(canonical(value))}
                or not is_digest(value.get("job_id")) or job not in (None, value["job_id"])):
            raise SynthesisError("CUDA bridge report identity changed")
        if action == "audio":
            path = report.with_suffix(".wav")
            size = admission.regular(path).st_size
            if type(value.get("audio_bytes")) is not int or not 0 < size == value["audio_bytes"] <= MAX_AUDIO_BYTES:
                raise SynthesisError("Invalid CUDA attempt audio size")
            with path.open("rb") as stream:
                raw = stream.read(size + 1)
            if sha(raw) != value["audio_sha256"]:
                raise SynthesisError("CUDA attempt audio changed")
            return raw
        return value


def scan(config, plan, job=None):
    directory = base(config, plan)
    marker = directory / "job.json"
    if not marker.exists() and not marker.is_symlink():
        if job is not None:
            raise SynthesisError("Expected CUDA execution job is missing")
        return None
    value = run_bridge(config, plan, job, "scan")
    count = plan["segment_count"]
    accepted, flagged = value["accepted"], value["flagged"]
    processed = value["processed"]
    if (value.get("schema") != SCHEMA or value["plan_sha256"] != plan["plan_sha256"]
            or value["segment_count"] != count or type(processed) is not int or not 0 <= processed <= count
            or any(value[k] != config[k] for k in ("model_sha256", "reference_profile_sha256", "verifier_sha256"))
            or not all(isinstance(a, list) and all(type(i) is int for i in a) and a == sorted(set(a))
                       for a in (accepted, flagged))
            or set(accepted) & set(flagged) or sorted(accepted + flagged) != list(range(processed))
            or type(value["audio_frames"]) is not int or not 0 <= value["audio_frames"] <= len(accepted) * 24000 * 240):
        raise SynthesisError("Invalid CUDA Workbench status")
    pending = value["pending"]
    if (not isinstance(pending, list) or any(not isinstance(row, dict) or set(row) != {"index", "action"}
            or row["index"] not in flagged or row["action"] not in ("regenerate", "approve") for row in pending)):
        raise SynthesisError("Invalid CUDA recovery status")
    return value


def execute(config, plan, job, max_new, progress):
    from . import narrator
    directory = inputs(config, plan)
    root = workspace(config)
    root.mkdir(parents=True, exist_ok=True)
    args = []
    for name in ("source", "review", "plan"):
        args.extend(("--" + name, narrator.wsl_path(config, directory / (name + ".json"))))
    args += ["--work-dir", narrator.wsl_path(config, root), "--max-new", str(max_new),
             "--stop-file", narrator.wsl_path(config, directory / narrator.STOP_REQUEST)]
    for name in ("model_sha256", "reference_profile_sha256", "verifier_sha256"):
        args.extend(("--" + name.replace("_", "-"), config[name]))
    if job is not None:
        args.extend(("--expected-job", job))
    value = narrator.run_command(command(config, "transcriber.narrator_cuda_execution", args + worker_args(config)),
                                 progress, progress_prefix=PROGRESS)
    if (value.get("schema") != RUN_SCHEMA or value["plan_sha256"] != plan["plan_sha256"]
            or job not in (None, value["job_id"])):
        raise SynthesisError("Invalid CUDA execution report")
    if (type(value["new_segments"]) is not int or not 0 <= value["new_segments"] <= max_new
            or value["workbench_admitted"] is not False or value["synthesis_qualified"] is not False):
        raise SynthesisError("Invalid CUDA execution batch")
    return scan(config, plan, value["job_id"])


def regenerate(config, plan, job, index):
    from . import narrator
    args = ["regenerate", *common(config, plan, job), "--segment", str(index), *worker_args(config)]
    value = narrator.run_command(command(config, "transcriber.narrator_cuda_completion", args))
    if value["job_id"] != job or value["segment_index"] != index:
        raise SynthesisError("CUDA recovery result changed")


def master_and_admit(config, plan, job, progress):
    from . import narrator
    args = common(config, plan, job)
    sealed = narrator.run_command(command(config, "transcriber.narrator_cuda_completion", ["seal", *args]))
    if sealed["job_id"] != job or sealed["state"] != "resolved" or sealed["sealed"] is not True:
        raise SynthesisError("CUDA completion is not sealed")
    args += ["--epub", narrator.wsl_path(config, inputs(config, plan) / "original.epub")]
    handoff = narrator.run_command(command(config, "transcriber.narrator_cuda_mastering", args),
                                   progress, progress_prefix=MASTERING_PROGRESS)
    if handoff.get("completion_sha256") != sealed["completion_sha256"]:
        raise SynthesisError("CUDA master does not match sealed completion")
    receipt = admission.admit(config, workspace(config) / MASTERED_STORE / plan["plan_sha256"], handoff,
                             plan=plan["plan_sha256"], job=job, digest=handoff["handoff_sha256"])
    from .audiobook_library import record_for
    record, _ = record_for(config, job)
    if record["book_id"] != receipt["book_id"]:
        raise SynthesisError("CUDA native admission changed")
    return record


def restored(config, plan, source, titles):
    value = scan(config, plan)
    if value is None:
        return None
    counts = {}
    accepted = set(value["accepted"])
    for segment in plan["segments"]:
        index = segment["section_index"]
        total, done = counts.get(index, (0, 0))
        counts[index] = (total + 1, done + int(segment["index"] in accepted))
    words = {row["index"]: row["word_count"] for row in source["sections"]}
    sections = [{"index": i, "title": titles.get(i, "Section %d" % (i + 1)),
                 "word_count": words.get(i, 0), "segment_count": total, "completed_segments": done}
                for i, (total, done) in sorted(counts.items())]
    return {"job_id": value["job_id"], "state": "interrupted", "completed_segments": len(accepted),
            "segment_count": plan["segment_count"], "audio_seconds": value["audio_frames"] / 24000,
            "audio_frames": value["audio_frames"], "sections": sections, "eta_s": None, "elapsed_s": None,
            "book": None, "delivery": "local", "selection": sorted(counts), "route": POLICY,
            "accepted_segments": value["accepted"], "needs_review_segments": value["flagged"]}
