"""Bounded, durable retry reservations for no-overwrite ABS uploads."""
import re
import time

from transcriber.narrator_synthesis import SynthesisError, atomic_bytes, canonical, is_digest, read_object, seal, sha

SCHEMA = "fitbaus.narrator-upload-recovery/v1"
FILE = "upload-recovery.json"
MAX_UPLOADS = 2
SETTLE = 120
OBSERVATION_GAP = 60


def path_for(folder):
    path = folder / FILE
    if path.is_symlink() or getattr(path,"is_junction",lambda:False)():
        raise SynthesisError("Linked upload recovery record")
    return path


def read(folder, identity, target):
    path = path_for(folder)
    if not path.exists():
        return None
    row = read_object(path,16384)
    if (not isinstance(row,dict) or set(row)!={"schema","identity","target_key","attempts","absence_at","recovery_id"}
            or row["schema"]!=SCHEMA or row["identity"]!=identity or not is_digest(identity)
            or row["target_key"]!=sha(canonical(target))
            or not isinstance(row["attempts"],list) or not 1<=len(row["attempts"])<=MAX_UPLOADS
            or any(type(t) is not int or t<=0 for t in row["attempts"])
            or row["attempts"]!=sorted(set(row["attempts"]))
            or (row["absence_at"] is not None and (type(row["absence_at"]) is not int
                or row["absence_at"]<row["attempts"][-1]+SETTLE))
            or seal({k:v for k,v in row.items() if k!="recovery_id"},"recovery_id")!=row):
        raise SynthesisError("Invalid upload recovery record")
    return row


def write(folder,identity,target,attempts,absence_at):
    row=seal({"schema":SCHEMA,"identity":identity,"target_key":sha(canonical(target)),
              "attempts":attempts,"absence_at":absence_at},"recovery_id")
    atomic_bytes(path_for(folder),canonical(row))
    return row


def reserve(folder,identity,target,now):
    row=read(folder,identity,target)
    attempts=row["attempts"] if row else []
    if len(attempts)>=MAX_UPLOADS or (attempts and now<=attempts[-1]):
        raise SynthesisError("Upload reservation limit or clock rollback")
    return write(folder,identity,target,[*attempts,now],None)


def supported(library):
    from transcriber.audiobookshelf import SourceError
    try:
        status=library.get_json("/status")
    except (SourceError,OSError,ValueError,TypeError,AttributeError):
        return False
    version=status.get("serverVersion") if isinstance(status,dict) else None
    match=re.fullmatch(r"2\.(\d{1,3})\.(\d{1,3})",version) if isinstance(version,str) else None
    return bool(match and int(match.group(1))>=39)


def classify(folder,identity,target,record,library,index_state,now,*,can_upload):
    from . import audiobook_api_delivery as api
    journal=read(folder,identity,target)
    if index_state=="indexed":
        return "indexed"
    if index_state=="conflict":
        return "conflict"
    if index_state not in ("not_indexed","incomplete"):
        if journal and journal["absence_at"] is not None:
            write(folder,identity,target,journal["attempts"],None)
        return index_state
    if journal and journal["absence_at"] is not None:
        first=journal["absence_at"]
        journal=write(folder,identity,target,journal["attempts"],None)
    else:
        first=None
    existing=api.post_json(library,"/api/filesystem/pathexists",
                          {"directory":api.directory_name(record),"folderPath":target["root"]})
    if not isinstance(existing,dict) or type(existing.get("exists")) is not bool:
        return "inconclusive"
    if existing["exists"]:
        return "occupied" if index_state=="not_indexed" or index_state=="incomplete" else index_state
    if index_state!="not_indexed":
        return "conflict"
    if journal is None:
        return "legacy_hold"
    if not can_upload:
        return "upload_denied"
    if len(journal["attempts"])>=MAX_UPLOADS:
        return "retry_exhausted"
    if not supported(library):
        return "upgrade_required"
    if now<journal["attempts"][-1]+SETTLE:
        return "not_indexed"
    if first is None or first>now:
        write(folder,identity,target,journal["attempts"],now)
        return "settling"
    if now-first<OBSERVATION_GAP:
        write(folder,identity,target,journal["attempts"],first)
        return "settling"
    return "retry"


def mark_retry(folder,identity,target,now):
    return reserve(folder,identity,target,now)
