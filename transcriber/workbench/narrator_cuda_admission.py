import argparse
import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile

from transcriber.narrator_qualification import MAX_JSON_BYTES, canonical, is_digest, sha
from transcriber.narrator_synthesis import SynthesisError, atomic_bytes, read_object, seal
from transcriber.narrator_source import MAX_SOURCE_BYTES
from . import audiobook, audiobook_cleanup, audiobook_library, audiobook_lifecycle, audiobook_projects, narrator_timeline

SCHEMA = "fitbaus.cuda-mastering-handoff/v1"
STORE = "cuda-narrator-mastered"
ADMISSION = "fitbaus.cuda-library-admission/v1"
HANDOFF_KEYS = {"schema", "job_id", "plan_sha256", "completion_sha256", "source_sha256",
                "project_id", "book_id", "m4b_sha256", "m4b_bytes", "timeline_sha256",
                "workbench_admitted", "publication_authorized", "handoff_sha256"}


def linked(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def regular(path):
    info = path.lstat()
    if linked(path) or not stat.S_ISREG(info.st_mode):
        raise SynthesisError("Invalid CUDA handoff file")
    return info


def checked_handoff(value, plan, job, digest):
    if (not isinstance(value, dict) or set(value) != HANDOFF_KEYS or value["schema"] != SCHEMA
            or not all(is_digest(value[key]) for key in HANDOFF_KEYS
                       if key.endswith("_sha256") or key.endswith("_id"))
            or value["plan_sha256"] != plan or value["job_id"] != job
            or value["handoff_sha256"] != digest
            or value["workbench_admitted"] is not False or value["publication_authorized"] is not False
            or type(value["m4b_bytes"]) is not int or not 0 < value["m4b_bytes"] <= audiobook.MAX_FFMPEG_BYTES
            or seal({k: v for k, v in value.items() if k != "handoff_sha256"}, "handoff_sha256") != value):
        raise SynthesisError("CUDA handoff identity changed")
    return value


def copy_audio(source, destination, digest, size):
    if regular(source).st_size != size:
        raise SynthesisError("CUDA audio size changed")
    check = hashlib.sha256()
    remaining = size
    with source.open("rb") as reader, destination.open("xb") as writer:
        while remaining:
            block = reader.read(min(1024 * 1024, remaining))
            if not block:
                raise SynthesisError("CUDA audio truncated during admission")
            check.update(block)
            writer.write(block)
            remaining -= len(block)
        if reader.read(1) or check.hexdigest() != digest:
            raise SynthesisError("CUDA audio changed during admission")
        writer.flush()
        os.fsync(writer.fileno())


def admit(config, bundle, verified, *, plan, job, digest):
    verified = checked_handoff(verified, plan, job, digest)
    root = Path(config["work_dir"])
    bundle = Path(bundle)
    if (not root.is_absolute() or linked(root) or not bundle.is_absolute()
            or linked(bundle) or not bundle.is_dir()
            or bundle.resolve().is_relative_to(root.resolve())
            or root.resolve().is_relative_to(bundle.resolve())):
        raise SynthesisError("Use a separate private CUDA handoff workspace")
    for path in (bundle.parent, bundle / "projects", bundle / "audiobooks",
                 bundle / "projects" / verified["project_id"], bundle / "audiobooks" / job):
        if linked(path) or not path.is_dir():
            raise SynthesisError("Invalid private CUDA handoff directory")
    if read_object(bundle / "handoff.json", MAX_JSON_BYTES) != verified:
        raise SynthesisError("Native handoff differs from WSL verification")
    staged_config = {"work_dir": str(bundle)}
    project, raw = audiobook_projects.read_project(staged_config, verified["project_id"])
    book, audio_path = audiobook_library.record_for(staged_config, job)
    source_book = audio_path.parent
    timeline_path = source_book / narrator_timeline.TIMELINE_NAME
    size = regular(timeline_path).st_size
    if not 0 < size <= narrator_timeline.MAX_TIMELINE_BYTES:
        raise SynthesisError("CUDA source timeline exceeds limit")
    with timeline_path.open("rb") as stream:
        timeline = stream.read(size + 1)
    if (sha(timeline) != verified["timeline_sha256"] or project["source_sha256"] != verified["source_sha256"]
            or sha(raw) != verified["source_sha256"] or len(raw) > MAX_SOURCE_BYTES
            or project["plan_sha256"] != plan or book["plan_sha256"] != plan
            or book["book_id"] != verified["book_id"] or book["m4b_sha256"] != verified["m4b_sha256"]
            or book["m4b_bytes"] != verified["m4b_bytes"]):
        raise SynthesisError("CUDA native bundle identity changed")
    if audiobook_cleanup.pending_cleanup(config):
        raise SynthesisError("Finish interrupted storage cleanup before admission")
    projects = audiobook_projects.list_projects(config)
    books = audiobook_library.list_books(config)
    if any(inventory["skipped"] or inventory["truncated"] for inventory in (projects, books)):
        raise SynthesisError("Native library inventory is incomplete")
    matches = [p for p in projects["projects"] if p["plan_sha256"] == plan]
    if any(p["project_id"] != project["project_id"] for p in matches):
        raise SynthesisError("Another saved project already owns this CUDA plan")
    if audiobook_lifecycle.checkpoint_inventory(config, [project]).get(plan):
        raise SynthesisError("Existing legacy or MLX checkpoints own this plan")
    if any(b["plan_sha256"] == plan and b["job_id"] != job for b in books["books"]):
        raise SynthesisError("Another mastered audiobook already owns this plan")
    library = audiobook_library.library_root(config)
    project_root = audiobook_projects.projects_root(config)
    if linked(library) or linked(project_root):
        raise SynthesisError("Invalid native library directories")
    destination = library / job
    project_dir = audiobook_projects.project_dir(config, project["project_id"])
    receipt = seal({"schema": ADMISSION, "handoff_sha256": digest, "job_id": job,
                    "plan_sha256": plan, "project_id": project["project_id"], "book_id": book["book_id"],
                    "workbench_admitted": True, "publication_authorized": False}, "admission_sha256")
    if linked(destination) or linked(project_dir):
        raise SynthesisError("Invalid native admission destination")
    if destination.exists():
        if (read_object(destination / "cuda-admission.json", MAX_JSON_BYTES) != receipt
                or audiobook_projects.read_project(config, project["project_id"]) != (project, raw)
                or regular(destination / narrator_timeline.TIMELINE_NAME).st_size != len(timeline)
                or sha((destination / narrator_timeline.TIMELINE_NAME).read_bytes()) != sha(timeline)):
            raise SynthesisError("Existing CUDA admission differs")
        with audiobook_library.open_verified(config, job, book)[0]:
            pass
        return receipt
    if project_dir.exists():
        if audiobook_projects.read_project(config, project["project_id"]) != (project, raw):
            raise SynthesisError("Existing native project differs")
    else:
        if len(projects["projects"]) >= audiobook_projects.MAX_PROJECTS:
            raise SynthesisError("Native project capacity reached")
    if len(books["books"]) >= audiobook_library.MAX_LIBRARY_ENTRIES:
        raise SynthesisError("Native audiobook capacity reached")
    library.mkdir(parents=True, exist_ok=True)
    project_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".cuda-admit-", dir=library) as temporary:
        staged = Path(temporary) / "book"
        staged.mkdir()
        copy_audio(audio_path, staged / "book.m4b", book["m4b_sha256"], book["m4b_bytes"])
        atomic_bytes(staged / "book.json", canonical(book))
        atomic_bytes(staged / narrator_timeline.TIMELINE_NAME, timeline)
        atomic_bytes(staged / "cuda-admission.json", canonical(receipt))
        if not project_dir.exists():
            with tempfile.TemporaryDirectory(prefix=".cuda-project-", dir=project_root) as project_temp:
                prepared = Path(project_temp) / "project"
                prepared.mkdir()
                atomic_bytes(prepared / "project.json", canonical(project))
                atomic_bytes(prepared / "source.epub", raw)
                if project_dir.exists() or linked(project_dir):
                    raise SynthesisError("Native project appeared during admission")
                prepared.rename(project_dir)
        if audiobook_projects.read_project(config, project["project_id"]) != (project, raw):
            raise SynthesisError("Native project changed during admission")
        if destination.exists() or linked(destination):
            raise SynthesisError("Native audiobook appeared during admission")
        staged.rename(destination)
    return receipt


def main(argv=None):
    from . import narrator
    parser = argparse.ArgumentParser(description="Admit an existing verified CUDA master into the Windows Workbench library")
    parser.add_argument("--cuda-work-dir", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--expected-job", required=True)
    parser.add_argument("--handoff-sha256", required=True)
    parser.add_argument("--confirm-workbench-closed", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        if os.name != "nt":
            raise SynthesisError("Run native CUDA library admission on Windows")
        if not all(is_digest(v) for v in (args.plan_sha256, args.expected_job, args.handoff_sha256)):
            raise SynthesisError("Specify exact CUDA plan, job and handoff identities")
        config = narrator.read_config()
        work = args.cuda_work_dir
        if not work.is_absolute() or linked(work) or not work.is_dir():
            raise SynthesisError("Use an absolute shared CUDA workspace")
        bundle = work / STORE / args.plan_sha256
        if linked(bundle) or linked(bundle.parent):
            raise SynthesisError("Invalid CUDA bundle")
        local = checked_handoff(read_object(bundle / "handoff.json", MAX_JSON_BYTES),
                                args.plan_sha256, args.expected_job, args.handoff_sha256)
        epub = bundle / "projects" / local["project_id"] / "source.epub"
        command = ["wsl.exe", "--distribution", config["distribution"],
                   "--cd", narrator.wsl_path(config, narrator.ROOT), "--exec",
                   config["python"], "-B", "-m", "transcriber.narrator_cuda_mastering",
                   "--verify-only", "--work-dir", narrator.wsl_path(config, work),
                   "--plan-sha256", args.plan_sha256, "--expected-job", args.expected_job,
                   "--epub", narrator.wsl_path(config, epub)]
        verified = narrator.run_command(command)
        if verified != local:
            raise SynthesisError("WSL verification did not match the selected handoff")
        result = admit(config, bundle, verified, plan=args.plan_sha256,
                       job=args.expected_job, digest=args.handoff_sha256)
        print(canonical(result).decode("ascii"), flush=True)
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        print(str(error) if isinstance(error, SynthesisError) else
              "CUDA library admission failed; original handoff was retained", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
