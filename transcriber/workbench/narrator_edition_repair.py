"""Local edition repair orchestration and checked candidate import."""
from pathlib import Path
import shutil

from transcriber import narrator_targeted_repair as targeted, narrator_completion as completion
from transcriber import narrator_contract as contracts, narrator_jobs as jobs
from transcriber.narrator_qualification import canonical, sha, is_digest
from transcriber.narrator_synthesis import MAX_AUDIO_BYTES, SynthesisError, atomic_bytes, bounded_audio, read_object, seal, audio_info, job_lock
from . import narrator_local_edition as edition

ROOT = Path(__file__).resolve().parents[2]
POINTER = "repair-report.json"


def sealed(value, key):
    return isinstance(value, dict) and seal({k:v for k,v in value.items() if k != key}, key) == value


def private(path):
    if edition.linked(path):
        raise SynthesisError("Linked repair path refused")
    return path


def location(book, *, create=False):
    root = edition.workspace(book["config"], book["job_id"], create=create)
    folder = private(root / "repairs")
    if create:
        folder.mkdir(mode=0o700, exist_ok=True)
    return folder


def command(book, directory, folder, plan_path, repair_path):
    config = book["config"]
    keys = ("python", "model", "profile", "reference_audio", "reference_text", "verifier_python")
    if config.get("backend") != "mlx" or any(not isinstance(config.get(k), str) or not Path(config[k]).is_absolute() for k in keys):
        raise SynthesisError("Original local MLX repair runtime is not configured")
    args = ["/usr/bin/env", "PYTHONPATH=" + str(ROOT), "HF_HUB_OFFLINE=1", "TRANSFORMERS_OFFLINE=1",
            config["python"], "-B", "-m", "transcriber.narrator_targeted_repair", "run",
            "--job", str(directory), "--plan", str(plan_path), "--repair-plan", str(repair_path),
            "--workspace", str(folder), "--max-new", str(targeted.MAX_NEW), "--accept-research-license"]
    for key in keys[1:]:
        args += ["--" + key.replace("_", "-"), config[key]]
    return args


def checked_report(book, directory, plan, pointer):
    if (not isinstance(pointer, dict) or set(pointer) != {"job_id", "run_id", "report_sha256"}
            or pointer["job_id"] != book["job_id"] or not is_digest(pointer["run_id"])
            or not is_digest(pointer["report_sha256"])):
        raise SynthesisError("Invalid repair result identity")
    target = private(location(book) / pointer["run_id"])
    report = read_object(private(target / "report.json"), completion.MAX)
    identity = report["run"]
    job, policy, contract = completion.parent(directory, book["plan"])
    if (not sealed(report,"report_sha256") or report["report_sha256"] != pointer["report_sha256"]
            or report.get("acceptance_authorized") is not False
            or not sealed(identity,"run_id") or identity["run_id"] != pointer["run_id"]
            or identity.get("schema") != targeted.RUN or identity.get("acceptance_authorized") is not False
            or identity.get("parent_job_id") != job["job_id"]
            or identity.get("repair_plan_sha256") != plan["repair_plan_sha256"]
            or identity.get("implementation") != {p.name: sha(p.read_bytes()) for p in (
                Path(targeted.__file__), Path(targeted.repair.__file__), Path(targeted.equivalence.__file__))}
            or identity["runtime"]["contract_sha256"] != contracts.identity(contract)
            or identity["runtime"]["reference_profile_sha256"] != job["reference_profile_sha256"]
            or identity["runtime"]["verifier"] != contract["verification"]["verifier"]
            or read_object(private(target / "run.json"), completion.MAX) != identity):
        raise SynthesisError("Repair report does not match current parent, implementation or runtime")
    assets = private(target / "assets")
    rows = report["tasks"]
    if not isinstance(rows,list) or len(rows) != len(plan["tasks"]):
        raise SynthesisError("Repair report task coverage changed")
    candidates, blocked = {}, set()
    for task,row in zip(plan["tasks"],rows):
        if (row["task_sha256"] != task["task_sha256"] or row["segment_index"] != task["segment_index"]
                or row["pieces"] != task["pieces"] or row.get("acceptance_authorized") is not False):
            raise SynthesisError("Repair task identity changed")
        key = (task["segment_index"], task["pieces"][0])
        if row["state"] == "hold" and row["replacement_candidates"] == []:
            blocked.update((task["segment_index"], i) for i in task["pieces"])
            continue
        if row["state"] != "candidate" or len(row["replacement_candidates"]) != len(task["projections"]):
            raise SynthesisError("Incomplete repair candidate")
        for part,(projection,item) in enumerate(zip(task["projections"],row["replacement_candidates"])):
            if (item["projection"] != projection or item["basis"] != "external-evidence"
                    or not is_digest(item["audio_sha256"]) or item["render_evidence"]["run_id"] != identity["run_id"]):
                raise SynthesisError("Repair candidate projection changed")
            receipt = item["render_evidence"]["receipt"]
            reservation = receipt["reservation"]
            route = reservation["route"]
            if route not in task["routes"]:
                raise SynthesisError("Invalid repair route")
            slot = task["routes"].index(route)
            stem = task["task_sha256"] + f".p{part:02d}.a{slot:02d}"
            expected = {"run_id": identity["run_id"], "task_sha256": task["task_sha256"],
                        "part": part, "route": route, "projection_sha256": projection["repair_sha256"]}
            raw = bounded_audio(private(assets / (item["audio_sha256"]+".wav")))
            if (reservation != expected or not sealed(receipt,"receipt_sha256")
                    or read_object(private(target / (stem+".reserved.json")), targeted.MAX_RECORD) != expected
                    or read_object(private(target / (stem+".result.json")), targeted.MAX_RECORD) != receipt
                    or read_object(private(target / (stem+".render.json")), targeted.MAX_RECORD)
                       != {"reservation": expected, "audio": audio_info(raw), "render": receipt["render"]}
                    or sha(raw) != item["audio_sha256"] or receipt["audio_sha256"] != sha(raw)
                    or bounded_audio(private(target / (stem+".wav"))) != raw
                    or receipt["evaluation"] != targeted.evaluate(policy,projection["spoken"],raw,receipt["render"],
                                                                   receipt["first"],receipt["padded"])
                    or not receipt["evaluation"]["candidate"]):
                raise SynthesisError("Repair candidate failed receipt or audio validation")
        candidates[key] = (task["pieces"], row["replacement_candidates"])
    return candidates, blocked, assets


def current(book, directory):
    plan = targeted.make_plan(directory, book["plan"])
    if not plan["tasks"]:
        return {}, set(), None
    folder = location(book)
    path = private(folder / POINTER)
    if not path.exists():
        return {}, {(t["segment_index"],i) for t in plan["tasks"] for i in t["pieces"]}, None
    return checked_report(book,directory,plan,read_object(path,16384))


def prepare(book, run_command):
    directory = edition.opened(book)
    with job_lock(directory):
        plan = targeted.make_plan(directory,book["plan"])
    if not plan["tasks"]:
        return edition.prepare(book)
    folder = location(book,create=True)
    spans = sum(len(task["projections"]) for task in plan["tasks"])
    if shutil.disk_usage(folder).free < 256*1024*1024 + spans*(targeted.MAX_ATTEMPTS+1)*(MAX_AUDIO_BYTES+3*targeted.MAX_RECORD):
        raise SynthesisError("Insufficient private repair storage")
    plan_path = private(folder / ("plan-"+book["plan"]["plan_sha256"]+".json"))
    repair_path = private(folder / ("repair-"+plan["repair_plan_sha256"]+".json"))
    targeted.write_once(plan_path,book["plan"])
    targeted.write_once(repair_path,plan)
    with job_lock(directory):
        if plan != targeted.make_plan(directory,book["plan"]):
            raise SynthesisError("Parent changed before repair execution")
        result = run_command(command(book,directory,folder,plan_path,repair_path))
        checked_report(book,directory,plan,result)
        atomic_bytes(private(folder / POINTER),canonical(result))
    return edition.prepare(book)


def integrate(request, candidates, blocked):
    """Replace complete adjacent spans only, keeping all unrelated choices and evidence."""
    counts = 0
    for row in request["reviews"]:
        index = row["segment_index"]
        if not any(k[0] == index for k in candidates):
            continue
        pieces, replacement, pos = row["pieces"], [], 0
        while pos < len(pieces):
            key = (index,pos)
            if key in candidates:
                covered, items = candidates[key]
                if covered != list(range(pos,pos+len(covered))) or pos+len(covered)>len(pieces):
                    raise SynthesisError("Repair span coverage changed")
                replacement.extend(items)
                counts += len(items)
                pos += len(covered)
            else:
                replacement.append({"retained_piece":pos,"choice":pieces[pos]["choice"]})
                pos += 1
        row["replacement"] = replacement
        for piece in pieces:
            piece["choice"] = None
    if counts:
        request["authorization"]["allowed_bases"].append("external-evidence")
    return counts
