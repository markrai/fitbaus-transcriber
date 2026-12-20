"""Workbench local completion edition. Explicit assumption, separate from verified production."""
from collections import Counter
from pathlib import Path
import shutil
import stat

from transcriber import narrator_completion as completion, narrator_jobs as jobs, narrator_preview as preview
from transcriber.narrator_qualification import canonical, sha, is_digest
from transcriber.narrator_synthesis import MAX_AUDIO_BYTES, SynthesisError, atomic_bytes, job_lock, read_object, seal
from . import narrator_routes, audiobook
from .audiobook_delivery import delivery_root, destination_identity

FOLDER = "fitbaus-narrator-local-editions"
APPROVAL = "I authorize a local edition using these exact retained attempts and repair candidates, including unverified passages. I understand that they may contain narration errors and that this is not listening approval or production verification."
BLOCKED = frozenset(preview.AUDIO_REASONS)
LEGACY_AUDIO = "LOCAL-linear.m4b"
AUDIO = "LOCAL-limited.m4b"
MARKER = AUDIO + ".json"
POINTER = "edition.json"


def linked(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def workspace(config, job_id, *, create=False):
    if not is_digest(job_id):
        raise SynthesisError("Invalid local edition parent")
    work = Path(config["work_dir"])
    root = work.parent / FOLDER
    if not work.is_absolute() or any(linked(p) for p in (work, *work.parents, root)):
        raise SynthesisError("Invalid local edition workspace")
    if root.resolve().is_relative_to(preview.ROOT) or root.resolve().is_relative_to(work.resolve()):
        raise SynthesisError("Local edition storage must be separate from the workspace and repository")
    if destination_identity() is not None:
        library = delivery_root(config)
        if root.resolve().is_relative_to(library) or library.is_relative_to(root.resolve()):
            raise SynthesisError("Local editions must not be stored in the Audiobookshelf destination")
    target = root / job_id
    if linked(target):
        raise SynthesisError("Invalid local edition directory")
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
        target.mkdir(mode=0o700, exist_ok=True)
    return target


def available(book):
    return bool(book and book["state"] == "needs_review" and book.get("job_id")
                and preview_policy(book.get("policy")) and book.get("flagged")
                and not book.get("regenerating")
                and book["completed"] + len(book["flagged"]) == book["plan"]["segment_count"])


def preview_policy(key):
    from transcriber.narrator_policy import REGISTRY
    policy = REGISTRY.get(key)
    return policy is not None and policy["verification"]["name"] == "risk-v3"


def draft(directory, plan, *, candidates=None, blocked=None, delivery_intent=None):
    from .narrator_edition_repair import integrate
    candidates, blocked = candidates or {}, blocked or set()
    repaired = {(index, piece) for (index, _), (pieces, items) in candidates.items() for piece in pieces}
    job, policy, _ = completion.parent(directory, plan)
    if policy["verification"]["name"] != "risk-v3":
        raise SynthesisError("Local edition requires risk-v3 evidence")
    request = completion.template(directory, plan)
    from . import audiobook_derived_delivery as derived
    request["authorization"] = {"operator": "local-workbench-owner",
                                "statement": derived.statement(delivery_intent) if delivery_intent else APPROVAL,
                                "allowed_bases": ["owner-assumed"]}
    findings, counts = [], Counter()
    for row in request["reviews"]:
        segment = plan["segments"][row["segment_index"]]
        for piece in row["pieces"]:
            key = (segment["index"], piece["piece"])
            if key in repaired:
                piece["choice"] = None
                continue
            if key in blocked:
                piece["choice"] = None
                counts["blocked"] += 1
                findings.append({"segment_index": segment["index"], "piece": piece["piece"], "status": "blocked",
                                 "reasons": ["targeted-repair-unresolved"],
                                 "text": segment["text"][piece["span"]["start"]:piece["span"]["end"]]})
                continue
            if piece["choice"] is not None:
                counts["parent-verifier"] += 1
                continue
            history = jobs.piece_attempts(directory, job, segment, row["layout"], piece["piece"], jobs.MAX_ATTEMPT_FILES)
            eligible = [found for found in history if not BLOCKED.intersection(found[0]["verification"]["reasons"])]
            if not eligible:
                counts["blocked"] += 1
                findings.append({"segment_index": segment["index"], "piece": piece["piece"],
                                 "status": "blocked", "reasons": sorted({r for a in piece["attempts"] for r in a["reasons"]}),
                                 "text": segment["text"][piece["span"]["start"]:piece["span"]["end"]]})
                continue
            record, raw = preview.best_attempt(eligible)
            status = preview.attempt_status(record)
            if status == "passed":
                raise SynthesisError("Passed attempt missing from completion template")
            digest = sha(canonical(record))
            piece["choice"] = {"kind": "retained", "record_sha256": digest,
                               "basis": "owner-assumed", "note": APPROVAL}
            counts[status] += 1
            findings.append({"segment_index": segment["index"], "piece": piece["piece"],
                             "status": status, "attempt": record["attempt"],
                             "record_sha256": digest, "audio_sha256": sha(raw),
                             "reasons": record["verification"]["reasons"],
                             "text": segment["text"][piece["span"]["start"]:piece["span"]["end"]],
                             "transcript": record["verification"].get("transcript", "")})
    repaired_count = integrate(request, candidates, blocked)
    if repaired_count:
        counts["repair-candidate"] = repaired_count
        for (index, _), (covered, items) in candidates.items():
            for part, item in enumerate(items):
                # A boundary repair's projections replace consecutive pieces; label each by the piece it replaces.
                findings.append({"segment_index": index, "piece": covered[min(part, len(covered) - 1)],
                                 "status": "repair-candidate",
                                 "reasons": ["targeted-repair-candidate"], "text": item["projection"]["spoken"],
                                 "audio_sha256": item["audio_sha256"]})
    result = {"state": "proposal", "proposal_sha256": sha(canonical(request)),
              "counts": dict(counts), "review_passages": len(request["reviews"]),
              "findings": findings, "can_complete": bool(request["reviews"]) and not counts["blocked"],
              "automatic_delivery": delivery_intent is not None,
              "destination_key": delivery_intent["destination_key"] if delivery_intent else None}
    return request, result


def opened(book):
    return narrator_routes.opened_job(Path(book["config"]["work_dir"]), book["plan"],
                                      book["job_id"], book["adapter_sha256"])[0]


def prepare(book):
    directory = opened(book)
    with job_lock(directory):
        from . import narrator_edition_repair
        candidates, blocked, _ = narrator_edition_repair.current(book, directory)
        from . import audiobook_derived_delivery as derived
        return draft(directory, book["plan"], candidates=candidates, blocked=blocked,
                     delivery_intent=derived.intent_for(book))[1]


def checked(directory, job_id, plan_sha256, completion_id, *, audio=AUDIO):
    if not is_digest(completion_id) or linked(directory) or audio not in (LEGACY_AUDIO, AUDIO):
        raise SynthesisError("Invalid local edition identity")
    ledger = read_object(directory / "completion.json", completion.MAX)
    record = read_object(directory / (audio + ".json"), completion.MAX)
    if (ledger.get("schema") != completion.LEDGER or ledger.get("completion_id") != completion_id
            or ledger.get("parent_job_id") != job_id or ledger.get("plan_sha256") != plan_sha256
            or ledger.get("production_acceptance") is not False or ledger.get("research_only") is not True
            or ledger.get("synthesis_qualified") is not False
            or seal({k:v for k,v in ledger.items() if k != "ledger_sha256"}, "ledger_sha256") != ledger
            or record.get("ledger_sha256") != ledger["ledger_sha256"]
            or record.get("production_acceptance") is not False or record.get("research_only") is not True
            or record.get("synthesis_qualified") is not False
            or not is_digest(record.get("m4b_sha256"))
            or type(record.get("m4b_bytes")) is not int
            or not 0 < record["m4b_bytes"] <= audiobook.MAX_FFMPEG_BYTES
            or seal({k:v for k,v in record.items() if k != "output_sha256"}, "output_sha256") != record):
        raise SynthesisError("Local edition identity changed")
    return ledger, record


def open_audio(directory, job_id, plan_sha256, completion_id, *, audio=AUDIO):
    _, record = checked(directory, job_id, plan_sha256, completion_id, audio=audio)
    path = directory / audio
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != record["m4b_bytes"]:
        raise SynthesisError("Local edition audio changed")
    stream = path.open("rb")
    try:
        if audiobook.file_digest(stream) != (record["m4b_sha256"], record["m4b_bytes"]):
            raise SynthesisError("Local edition audio changed")
        stream.seek(0)
        return stream, record["m4b_bytes"]
    except BaseException:
        stream.close()
        raise


def saved(book):
    root = workspace(book["config"], book["job_id"])
    path = root / POINTER
    if linked(path):
        raise SynthesisError("Invalid local edition pointer")
    if not path.exists() and not path.is_symlink():
        return None
    pointer = read_object(path, 16384)
    if (not isinstance(pointer, dict)
            or set(pointer) not in ({"completion_id", "output_sha256"}, {"completion_id", "output_sha256", "audio"},
                                    {"completion_id", "output_sha256", "audio", "delivery"})
            or not is_digest(pointer["completion_id"]) or not is_digest(pointer["output_sha256"])
            or pointer.get("audio", LEGACY_AUDIO) not in (LEGACY_AUDIO, AUDIO)):
        raise SynthesisError("Invalid local edition pointer")
    identity = pointer["completion_id"]
    target = root / identity
    plan = book["plan"]["plan_sha256"]
    audio = pointer.get("audio", LEGACY_AUDIO)
    ledger, record = checked(target, book["job_id"], plan, identity, audio=audio)
    if pointer["output_sha256"] != record["output_sha256"]:
        raise SynthesisError("Local edition pointer changed")
    result = {"state": "ready", "completion_id": identity, "audio": audio, "seconds": record["seconds"],
              "basis_counts": ledger["basis_counts"], "output_sha256": record["output_sha256"],
              "mastering": record["mastering"]}
    if "delivery" in pointer:
        from . import audiobook_derived_delivery as derived
        matches = [auth for folder, _, auth in derived.pointers(book["config"]) if folder == root]
        if len(matches) != 1 or matches[0]["plan_sha256"] != plan:
            raise SynthesisError("Derived delivery authorization changed")
        result["delivery"] = derived.status(root, matches[0])
    return result


def build(book, proposal_sha256, ffmpeg):
    directory = opened(book)
    root = workspace(book["config"], book["job_id"], create=True)
    from . import audiobook_derived_delivery as derived
    intent = derived.intent_for(book)
    if (root / POINTER).exists() or linked(root / POINTER):
        raise SynthesisError("Existing local edition is protected")
    with job_lock(directory):
        from . import narrator_edition_repair
        candidates, blocked, assets = narrator_edition_repair.current(book, directory)
        request, proposal = draft(directory, book["plan"], candidates=candidates, blocked=blocked,
                                  delivery_intent=intent)
        if not proposal["can_complete"] or proposal["proposal_sha256"] != proposal_sha256:
            raise SynthesisError("Local edition proposal changed or contains blocked audio")
        upper = min(audiobook.MAX_FFMPEG_BYTES, book["plan"]["segment_count"] * (MAX_AUDIO_BYTES + 48000))
        if shutil.disk_usage(root).free < 3 * upper + 256 * 1024 * 1024:
            raise SynthesisError("Insufficient free space for local edition")
        target, ledger = completion.build(directory, book["plan"], request, root, assets=assets)
    if (target / MARKER).exists():
        _, record = checked(target, book["job_id"], book["plan"]["plan_sha256"], ledger["completion_id"])
    else:
        _, record = completion.assemble(target, book["plan"], ledger, book["source"], book["review"],
                                        book["epub_raw"], ffmpeg, limited=True)
    stream, _ = open_audio(target, book["job_id"], book["plan"]["plan_sha256"], ledger["completion_id"])
    stream.close()
    pointer = root / POINTER
    if pointer.is_symlink() or (pointer.exists() and not pointer.is_file()):
        raise SynthesisError("Invalid local edition pointer")
    value = {"completion_id": ledger["completion_id"], "output_sha256": record["output_sha256"], "audio": AUDIO}
    auth = derived.authorization(book, ledger, record, intent)
    if auth is not None:
        value["delivery"] = auth
    atomic_bytes(pointer, canonical(value))
    return saved(book)
