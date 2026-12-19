"""Explicit local derived completion. Never writes a parent checkpoint or production delivery record."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from . import narrator_jobs as jobs, narrator_presentation as presentation
from . import narrator_recovery_plan as recovery, narrator_literary_repair as repair
from .narrator_qualification import canonical, sha, is_digest
from .narrator_segmentation import join_wavs
from .narrator_source import source_bytes
from .narrator_synthesis import (SynthesisError, atomic_bytes, audio_info, bounded_audio, job_lock,
                                 read_object, seal, verify_plan, PLANNERS, ensure_regular_destination)
from .workbench import audiobook

REQUEST = "fitbaus.narrator-completion-request/v1"
LEDGER = "fitbaus.narrator-local-completion/v1"
BASES = ("owner-listened", "owner-assumed", "operator-judgment", "external-evidence")
MAX = recovery.MAX_PLAN_BYTES


def parent(directory, plan):
    if directory.is_symlink() or not directory.is_dir() or not is_digest(directory.name):
        raise SynthesisError("Exact idle parent job required")
    job = jobs.sealed_job(read_object(directory / "job.json", 16384), directory.name)
    if job["schema"] != jobs.JOB_SCHEMA_V3:
        raise SynthesisError("Completion requires a contract-bound parent")
    recovery.checked_plan(plan, job)
    return job, jobs.read_policy(directory, job), jobs.read_contract(directory, job)


def template(directory, plan):
    directory = Path(directory)
    before = recovery.snapshot(directory)
    job, policy, contract = parent(directory, plan)
    reviews = []
    for segment in plan["segments"]:
        accepted = jobs.verified_segment(directory, job, segment)
        if accepted is not None:
            continue
        marker = jobs.review_request(directory, job, segment)
        if marker is None:
            raise SynthesisError("Unprocessed passage; finish the initial pass first")
        layout = presentation.layout_segment(segment, policy, jobs.layout_level(directory, segment["index"]))
        if jobs.layout_identity(layout) != marker["layout_sha256"]:
            raise SynthesisError("Review layout identity mismatch")
        pieces = []
        for piece, span in enumerate(layout["pieces"]):
            attempts = [recovery.ref(r, raw) for r, raw in jobs.piece_attempts(
                directory, job, segment, layout, piece, jobs.MAX_ATTEMPT_FILES)]
            passed = next((a for a in attempts if a["outcome"] == "passed"), None)
            pieces.append({"piece": piece, "span": span, "attempts": attempts,
                           "choice": ({"kind": "retained", "record_sha256": passed["record_sha256"],
                                       "basis": "parent-verifier", "note": ""} if passed else None)})
        inventory = {a["record_sha256"]: a for p in pieces for a in p["attempts"]}
        seen, reasons = set(), set()
        for a in marker["attempts"]:
            saved = inventory.get(a["record_sha256"])
            if (saved is None or a["record_sha256"] in seen
                    or any(saved[k] != a[k] for k in ("piece", "attempt", "outcome"))):
                raise SynthesisError("Review attempt identity mismatch")
            seen.add(a["record_sha256"])
            reasons.update(saved["reasons"])
        if not seen or sorted(reasons) != marker["reasons"]:
            raise SynthesisError("Review reasons do not match retained attempts")
        reviews.append({"segment_index": segment["index"], "review_sha256": sha(canonical(marker)),
                        "layout": layout, "pieces": pieces, "replacement": None})
    if before != recovery.snapshot(directory):
        raise SynthesisError("Parent changed during completion inventory")
    return {"schema": REQUEST, "parent_job_id": job["job_id"], "plan_sha256": plan["plan_sha256"],
            "contract_sha256": job["adapter_sha256"], "reviews": reviews,
            "authorization": None}


def checked_authorization(value):
    if (not isinstance(value, dict) or set(value) != {"operator", "statement", "allowed_bases"}
            or not isinstance(value["operator"], str) or not value["operator"].strip()
            or not isinstance(value["statement"], str) or not value["statement"].strip()
            or len(value["operator"]) > 256 or len(value["statement"]) > 4096
            or not isinstance(value["allowed_bases"], list)
            or not all(isinstance(b, str) and b in BASES for b in value["allowed_bases"])
            or len(set(value["allowed_bases"])) != len(value["allowed_bases"])):
        raise SynthesisError("Explicit local completion authorization required")
    return value


def basis(choice, authorization, *, passed=False):
    label, note = choice.get("basis"), choice.get("note")
    if label == "parent-verifier":
        if not passed or note != "":
            raise SynthesisError("Parent verification cannot be asserted for rejected or new audio")
    elif (label not in authorization["allowed_bases"] or not isinstance(note, str)
          or not note.strip() or len(note) > 4096):
        raise SynthesisError("Unverified audio requires a scoped decision and rationale")
    return {"basis": label, "note": note}


def checked_request(request, expected):
    if not isinstance(request, dict) or set(request) != set(expected):
        raise SynthesisError("Invalid completion request")
    for key in ("schema", "parent_job_id", "plan_sha256", "contract_sha256"):
        if request[key] != expected[key]:
            raise SynthesisError("Completion request parent identity changed")
    checked_authorization(request["authorization"])
    if not isinstance(request["reviews"], list) or len(request["reviews"]) != len(expected["reviews"]):
        raise SynthesisError("Every review passage must be covered")
    for row, original in zip(request["reviews"], expected["reviews"]):
        if not isinstance(row, dict) or set(row) != set(original):
            raise SynthesisError("Invalid review row")
        for key in ("segment_index", "review_sha256", "layout"):
            if row[key] != original[key]:
                raise SynthesisError("Review identity changed")
        if not isinstance(row["pieces"], list) or len(row["pieces"]) != len(original["pieces"]):
            raise SynthesisError("Review piece coverage changed")
        for piece, saved in zip(row["pieces"], original["pieces"]):
            if (not isinstance(piece, dict) or set(piece) != set(saved)
                    or any(piece[k] != saved[k] for k in ("piece", "span", "attempts"))):
                raise SynthesisError("Retained attempt inventory changed")
    return request


def selected_retained(directory, job, segment, row, piece, choice, authorization):
    if not isinstance(choice, dict) or set(choice) != {"kind", "record_sha256", "basis", "note"} or choice["kind"] != "retained":
        raise SynthesisError("Unresolved review piece")
    matches = [a for a in piece["attempts"] if a["record_sha256"] == choice["record_sha256"]]
    if len(matches) != 1:
        raise SynthesisError("Choice must identify a retained attempt")
    selected = matches[0]
    found = jobs.read_attempt(directory, job, segment, row["layout"], piece["piece"], selected["attempt"])
    if found is None or recovery.ref(*found) != selected:
        raise SynthesisError("Selected attempt changed")
    record, raw = found
    decision = basis(choice, authorization, passed=record["outcome"] == "passed")
    return raw, {"kind": "retained-attempt", "attempt": selected, **decision}


def repaired(directory, job, segment, row, policy, authorization, assets):
    """Import explicitly approved replacement WAVs; external claims are not verified provenance."""
    replacement = row["replacement"]
    if (not isinstance(replacement, list) or not 1 <= len(replacement) <= jobs.MAX_PIECES
            or any(p["choice"] is not None for p in row["pieces"])):
        raise SynthesisError("Replacement must cover the passage exclusively")
    if assets is None or assets.is_symlink() or not assets.is_dir():
        raise SynthesisError("Separate repair assets directory required")
    position, parts, evidence = 0, [], []
    protected = presentation.protected_spans(segment["text"], policy["presentation"]["name"],
                                             section_start=presentation.opens_section(segment))
    for index, item in enumerate(replacement):
        if isinstance(item, dict) and set(item) == {"retained_piece", "choice"}:
            number = item["retained_piece"]
            if type(number) is not int or not 0 <= number < len(row["pieces"]):
                raise SynthesisError("Invalid retained replacement piece")
            piece = row["pieces"][number]
            if piece["span"]["start"] != position:
                raise SynthesisError("Retained piece does not continue source coverage")
            raw, decision = selected_retained(directory, job, segment, row, piece, item["choice"], authorization)
            parts.append(raw)
            evidence.append({"piece": index, **decision})
            position = piece["span"]["end"]
            continue
        keys = {"projection", "audio_sha256", "basis", "note", "render_evidence"}
        if not isinstance(item, dict) or set(item) != keys:
            raise SynthesisError("Invalid repair input")
        p = item["projection"]
        if (not isinstance(p, dict) or p.get("start") != position or type(p.get("end")) is not int
                or not 0 <= position < p["end"] <= len(segment["text"])):
            raise SynthesisError("Repair spans must cover the source without gaps")
        if any(a < p["end"] < b or a < position < b for a,b in protected):
            raise SynthesisError("Repair cut splits protected source text")
        text = segment["text"]
        for cut in (position, p["end"]):
            if 0 < cut < len(text) and not (text[cut-1].isspace() or text[cut].isspace()):
                raise SynthesisError("Repair cut must be at whitespace")
        if type(p.get("brackets")) is not bool or type(p.get("quotes")) is not bool:
            raise SynthesisError("Explicit repair switches required")
        actual = repair.propose(segment, position, p["end"], policy["presentation"]["name"],
                                brackets=p["brackets"], quotes=p["quotes"])
        if p != actual:
            raise SynthesisError("Repair projection does not match the source")
        if not is_digest(item["audio_sha256"]) or not isinstance(item["render_evidence"], dict) or not item["render_evidence"]:
            raise SynthesisError("Replacement needs audio identity and external render evidence")
        raw = bounded_audio(assets / (item["audio_sha256"] + ".wav"))
        info = audio_info(raw)
        if info["audio_sha256"] != item["audio_sha256"]:
            raise SynthesisError("Repair WAV hash mismatch")
        decision = basis(item, authorization)
        evidence.append({"piece": index, "kind": "external-repair", "projection": p, "audio": info,
                         "render_evidence": item["render_evidence"], **decision})
        parts.append(raw)
        position = p["end"]
    if position != len(segment["text"]):
        raise SynthesisError("Repair source coverage incomplete")
    return join_wavs(parts)[0], evidence


def resolve(directory, job, policy, segment, row, authorization, assets):
    accepted = jobs.verified_segment(directory, job, segment)
    if accepted is not None:
        if row is not None:
            raise SynthesisError("Accepted parent audio cannot be replaced")
        raw, marker = accepted
        return raw, [{"kind": "inherited-checkpoint", "basis": "parent-" + marker["decision"],
                      "checkpoint_sha256": sha(canonical(marker)), "audio": audio_info(raw)}]
    if row is None:
        raise SynthesisError("Missing review resolution")
    if row["replacement"] is not None:
        return repaired(directory, job, segment, row, policy, authorization, assets)
    parts, evidence = [], []
    for piece in row["pieces"]:
        raw, decision = selected_retained(directory, job, segment, row, piece, piece["choice"], authorization)
        parts.append(raw)
        evidence.append(decision)
    return join_wavs(parts)[0], evidence


def build(directory, plan, request, workspace, *, assets=None):
    directory, workspace = Path(directory), Path(workspace)
    assets = Path(assets) if assets is not None else None
    if (workspace.is_symlink() or workspace.resolve().is_relative_to(directory.parent.resolve())
            or (assets is not None and assets.resolve().is_relative_to(directory.parent.resolve()))):
        raise SynthesisError("Completion workspace and assets must be outside the parent job store")
    before = recovery.snapshot(directory)
    job, policy, _ = parent(directory, plan)
    checked_request(request, template(directory, plan))
    rows = {r["segment_index"]: r for r in request["reviews"]}
    authorization = request["authorization"]
    identity = seal({"schema": LEDGER, "parent_job_id": job["job_id"], "plan_sha256": plan["plan_sha256"],
                     "request_sha256": sha(canonical(request)),
                     "implementation_sha256": sha(Path(__file__).read_bytes()),
                     "repair_sha256": sha(Path(repair.__file__).read_bytes()),
                     "research_only": True, "synthesis_qualified": False}, "completion_id")
    target = workspace / identity["completion_id"]
    if target.is_symlink():
        raise SynthesisError("Invalid completion destination")
    with job_lock(target):
        entries = []
        for segment in plan["segments"]:
            raw, evidence = resolve(directory, job, policy, segment, rows.get(segment["index"]), authorization, assets)
            info = audio_info(raw)
            name = f"{segment['index']:06d}.wav"
            path = target / name
            ensure_regular_destination(path)
            if path.exists():
                if sha(bounded_audio(path)) != info["audio_sha256"]:
                    raise SynthesisError("Existing completion WAV changed")
            else:
                atomic_bytes(path, raw)
            entries.append({"segment_index": segment["index"], "text_sha256": segment["text_sha256"],
                            "file": name, "audio": info, "decisions": evidence})
        if before != recovery.snapshot(directory):
            raise SynthesisError("Parent changed during completion")
        ledger = seal({**identity, "authorization": authorization, "segments": entries,
                       "basis_counts": dict(Counter(d["basis"] for row in entries for d in row["decisions"])),
                       "production_acceptance": False}, "ledger_sha256")
        path = target / "completion.json"
        ensure_regular_destination(path)
        if path.exists() and read_object(path, MAX) != ledger:
            raise SynthesisError("Existing completion ledger changed")
        atomic_bytes(path, canonical(ledger))
    return target, ledger


def assemble(directory, plan, ledger, source, review, epub, ffmpeg, *, limited=False):
    directory = Path(directory)
    if directory.is_symlink() or directory.name != ledger.get("completion_id"):
        raise SynthesisError("Exact completion directory required")
    if (ledger.get("schema") != LEDGER or ledger.get("production_acceptance") is not False
            or ledger.get("synthesis_qualified") is not False
            or ledger.get("plan_sha256") != plan["plan_sha256"]
            or seal({k:v for k,v in ledger.items() if k != "ledger_sha256"}, "ledger_sha256") != ledger):
        raise SynthesisError("Invalid completion ledger")
    verify_plan(source, review, plan, PLANNERS)
    if source["source_format"] != "epub" or sha(epub) != plan["source_sha256"]:
        raise SynthesisError("Original EPUB identity required")
    rows = ledger["segments"]
    if len(rows) != len(plan["segments"]):
        raise SynthesisError("Completion coverage mismatch")
    for segment, row in zip(plan["segments"], rows):
        if (row["segment_index"] != segment["index"] or row["text_sha256"] != segment["text_sha256"]
                or row["file"] != f"{segment['index']:06d}.wav"):
            raise SynthesisError("Completion source identity mismatch")
    def load(index):
        row = rows[index]
        raw = bounded_audio(directory / row["file"])
        if audio_info(raw) != row["audio"]:
            raise SynthesisError("Completion WAV changed")
        return raw
    with job_lock(directory):
        if read_object(directory / "completion.json", MAX) != ledger:
            raise SynthesisError("Completion ledger changed")
        with tempfile.TemporaryDirectory(prefix="master-", dir=directory) as tmp:
            scratch = Path(tmp)
            titles, cover = audiobook.epub_presentation(epub, source)
            program = scratch / "program.wav"
            chapters, seconds = audiobook.assemble_checkpoint_program(plan["segments"], load, program, titles)
            title, author = source.get("title") or "Untitled", source.get("author") or ""
            meta = scratch / "chapters.ffmeta"
            meta.write_bytes(audiobook.ffmetadata(title, author, chapters))
            cover_path = None
            if cover is not None:
                data, media = cover
                cover_path = scratch / ("cover.jpg" if media == "image/jpeg" else "cover.png")
                cover_path.write_bytes(data)
            result = scratch / "book.m4b"
            if limited:
                from .narrator_mastering_limiter import master_limited
                mastering = master_limited(ffmpeg, program, meta, cover_path, title, author, result, seconds=seconds)
            else:
                mastering = audiobook.master_m4b(ffmpeg, program, meta, cover_path, title, author, result, seconds=seconds)
            decoded = audiobook.run_ffmpeg([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
                                             "-i", str(result), "-map", "0:a:0", "-f", "null", "-"])
            if decoded.returncode:
                raise SynthesisError("Completed audiobook failed decoding")
            with result.open("rb") as stream:
                digest, size = audiobook.file_digest(stream)
            name = "LOCAL-limited.m4b" if limited else "LOCAL-linear.m4b"
            out, marker = directory / name, directory / (name + ".json")
            record = seal({"ledger_sha256": ledger["ledger_sha256"], "title": title, "author": author,
                           "chapters": chapters, "seconds": seconds, "m4b_sha256": digest, "m4b_bytes": size,
                           "mastering": mastering, "research_only": True, "synthesis_qualified": False,
                           "production_acceptance": False}, "output_sha256")
            for path in (out, marker):
                ensure_regular_destination(path)
            if out.exists() or marker.exists():
                raise SynthesisError("Local mastered output already exists; do not overwrite")
            import os
            os.replace(result, out)
            atomic_bytes(marker, canonical(record))
    return out, record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    t = sub.add_parser("template")
    b = sub.add_parser("build")
    for p in (t,b):
        p.add_argument("--job", type=Path, required=True)
        p.add_argument("--plan", type=Path, required=True)
    t.add_argument("--out", type=Path, required=True)
    b.add_argument("--request", type=Path, required=True)
    b.add_argument("--workspace", type=Path, required=True)
    b.add_argument("--assets", type=Path)
    m = sub.add_parser("master")
    for name in ("completion", "plan", "source", "review", "epub"):
        m.add_argument("--"+name, type=Path, required=True)
    m.add_argument("--ffmpeg", required=True)
    m.add_argument("--limited", action="store_true")
    args = parser.parse_args()
    plan = read_object(args.plan, MAX)
    if args.action == "template":
        recovery.write_new(args.out, template(args.job, plan), args.job)
    elif args.action == "build":
        target, ledger = build(args.job, plan, read_object(args.request, MAX), args.workspace, assets=args.assets)
        print(target, ledger["basis_counts"])
    else:
        out, record = assemble(args.completion, plan, read_object(args.completion / "completion.json", MAX),
                               read_object(args.source, MAX), read_object(args.review, MAX),
                               source_bytes(args.epub), args.ffmpeg, limited=args.limited)
        print(out, record["m4b_sha256"])


if __name__ == "__main__":
    main()
