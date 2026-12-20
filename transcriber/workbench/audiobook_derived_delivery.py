"""Publish explicitly approved derived editions without production registration."""
import os
from pathlib import Path
import time

from transcriber.audiobookshelf import SourceError, identifier
from transcriber.narrator_synthesis import SynthesisError, atomic_bytes, canonical, is_digest, read_object, seal, sha
from . import audiobook_api_delivery as api, audiobook_lifecycle as lifecycle
from . import audiobook_delivery_worker as worker, narrator_local_edition as edition
from . import audiobook_upload_recovery as recovery
from .audiobook_library import list_books
from .audiobook_projects import read_project

AUTH = "fitbaus.narrator-derived-delivery-authorization/v1"
RECEIPT = "fitbaus.narrator-derived-delivery/v1"
FILE = "derived-delivery.json"
MAX_EDITIONS = 512


def intent_for(book):
    project = book.get("project_id")
    if not is_digest(project):
        return None
    intent = lifecycle.read_intent(book["config"], {"project_id":project,
                                    "plan_sha256":book["plan"]["plan_sha256"]})
    return intent if intent and intent["mode"] == "api" else None


def statement(intent):
    return edition.APPROVAL + " Automatically deliver this edition to the previously approved Audiobookshelf destination (" + intent["intent_id"] + ")."


def authorization(book, ledger, record, intent):
    if intent is None:
        return None
    if (intent != intent_for(book) or ledger["authorization"]["statement"] != statement(intent)
            or protects(book["config"], {ledger["plan_sha256"]})):
        raise SynthesisError("Derived delivery approval changed")
    return seal({"schema":AUTH,"parent_job_id":book["job_id"],"completion_id":ledger["completion_id"],
                 "output_sha256":record["output_sha256"],"plan_sha256":ledger["plan_sha256"],
                 "request_sha256":ledger["request_sha256"],"project_id":intent["project_id"],
                 "intent_id":intent["intent_id"],"destination_key":intent["destination_key"],
                 "production_acceptance":False},"authorization_id")


def pointers(config):
    root = Path(config["work_dir"]).parent / edition.FOLDER
    if edition.linked(root):
        raise SynthesisError("Linked local edition inventory")
    if not root.exists():
        return []
    rows = []
    with os.scandir(root) as scan:
        for index, entry in enumerate(scan):
            if index >= MAX_EDITIONS:
                raise SynthesisError("Local edition inventory limit")
            if not is_digest(entry.name):
                continue
            folder = edition.workspace(config,entry.name)
            path = folder / edition.POINTER
            if edition.linked(path):
                raise SynthesisError("Linked local edition pointer")
            if not path.exists():
                continue
            pointer = read_object(path,16384)
            if not isinstance(pointer,dict):
                raise SynthesisError("Invalid local edition pointer")
            if "delivery" in pointer:
                auth = pointer["delivery"]
                keys = {"schema","parent_job_id","completion_id","output_sha256","plan_sha256",
                        "request_sha256","project_id","intent_id","destination_key","production_acceptance","authorization_id"}
                if (not isinstance(auth,dict) or set(auth)!=keys or auth["schema"]!=AUTH
                        or auth["parent_job_id"]!=entry.name or auth["production_acceptance"] is not False
                        or any(not is_digest(auth[k]) for k in keys-{"schema","production_acceptance"})
                        or seal({k:v for k,v in auth.items() if k!="authorization_id"},"authorization_id")!=auth
                        or pointer.get("completion_id")!=auth["completion_id"]
                        or pointer.get("output_sha256")!=auth["output_sha256"]
                        or pointer.get("audio") not in (edition.AUDIO,edition.LEGACY_AUDIO)):
                    raise SynthesisError("Invalid derived delivery authorization")
                rows.append((folder,pointer,auth))
    return rows


def protects(config, plans):
    return any(auth["plan_sha256"] in plans for _,_,auth in pointers(config))


def receipt(folder, auth):
    path = folder / FILE
    if edition.linked(path):
        raise SynthesisError("Linked derived delivery receipt")
    if not path.exists():
        return None
    row = read_object(path,32768)
    keys = {"schema","authorization_id","state","phase","checks","next_at","item_id","target","receipt_id"}
    if (not isinstance(row,dict) or set(row) not in (keys, keys | {"derived_tag"}) or row["schema"]!=RECEIPT
            or ("derived_tag" in row and (row["phase"]!="indexed" or row["derived_tag"] not in ("confirmed","missing","unknown")))
            or row["authorization_id"]!=auth["authorization_id"]
            or row["phase"] not in api.STATES or row["state"] not in worker.RESULTS
            or type(row["checks"]) is not int or not 1<=row["checks"]<=worker.MAX_CHECKS
            or type(row["next_at"]) is not int or row["next_at"]<0
            or not isinstance(row["target"],dict) or sha(canonical(row["target"]))!=auth["destination_key"]
            or (identifier(row["item_id"])!=row["item_id"] if row["phase"]=="indexed" else row["item_id"] is not None)
            or seal({k:v for k,v in row.items() if k!="receipt_id"},"receipt_id")!=row):
        raise SynthesisError("Invalid derived delivery receipt")
    return row


def write(folder,auth,target,phase,state,count,now,item=None,*,derived_tag=None):
    if count>=worker.MAX_CHECKS and state not in worker.TERMINAL | {"occupied","upgrade_required","upload_denied"}:
        state="exhausted"
    row=seal({"schema":RECEIPT,"authorization_id":auth["authorization_id"],"target":target,
              "phase":phase,"state":state,"checks":count,"next_at":now+min(worker.MAX_DELAY,worker.INTERVAL*2**min(count-1,5)),
              "item_id":item, **({"derived_tag": derived_tag} if derived_tag is not None else {})},"receipt_id")
    path=folder/FILE
    if edition.linked(path):
        raise SynthesisError("Linked derived delivery receipt")
    atomic_bytes(path,canonical(row))
    return row


def status(folder,auth):
    row=receipt(folder,auth)
    result = {"destination_key": auth["destination_key"]}
    if row is None:
        return {**result, "state":"pending", "phase":"pending"}
    return {**result, "state":row["state"], "phase":row["phase"], "checks":row["checks"],
            "next_at":row["next_at"],
            **({"derived_tag":row.get("derived_tag","unknown")} if row["phase"]=="indexed" else {})}


def summaries(config):
    result={}
    for folder,_,auth in pointers(config):
        key=auth["project_id"]
        if key in result:
            raise SynthesisError("Multiple derived delivery authorizations for project")
        result[key]=status(folder,auth)
    return result


def due(config,now):
    result=[]
    for folder,pointer,auth in pointers(config):
        row=receipt(folder,auth)
        if row and (row["phase"]=="indexed" or row["state"] in worker.TERMINAL or row["next_at"]>now
                    or row["checks"]>=worker.MAX_CHECKS):
            continue
        result.append((folder,pointer,auth,row))
    return sorted(result,key=lambda item:(item[3]["next_at"] if item[3] else 0,item[2]["parent_job_id"]))


def inputs(config,folder,pointer,auth,*,pending):
    project,raw=read_project(config,auth["project_id"])
    intent=lifecycle.read_intent(config,project)
    if (project["plan_sha256"]!=auth["plan_sha256"] or not intent or intent["mode"]!="api"
            or intent["intent_id"]!=auth["intent_id"] or intent["destination_key"]!=auth["destination_key"]):
        raise SynthesisError("Approved derived destination changed")
    directory=folder/auth["completion_id"]
    ledger,record=edition.checked(directory,auth["parent_job_id"],auth["plan_sha256"],
                                  auth["completion_id"],audio=pointer["audio"])
    if (record["output_sha256"]!=auth["output_sha256"] or ledger["request_sha256"]!=auth["request_sha256"]
            or ledger["authorization"]["statement"]!=statement(intent)
            or ledger["production_acceptance"] is not False):
        raise SynthesisError("Derived completion approval or output changed")
    if (not isinstance(record.get("title"), str) or not record["title"].strip()
            or len(record["title"]) > 300):
        raise SynthesisError("Invalid derived mastering title for delivery")
    books=list_books(config)
    if pending and (books["truncated"] or books["skipped"] or
                    any(b["plan_sha256"]==auth["plan_sha256"] for b in books["books"])):
        raise SynthesisError("Ordinary mastered output exists or inventory is incomplete")
    return project,raw,directory,{**record,"job_id":auth["parent_job_id"]}


def tick(config,library,*,now=None):
    clock=now
    now=int(time.time()) if clock is None else clock
    tasks=due(config,now)
    if not tasks:
        return None
    destinations,upload=api.library_access(library)
    accessible={r["key"]:r["target"] for r in destinations}
    for folder,pointer,auth,prior in tasks:
        target=accessible.get(auth["destination_key"])
        phase=prior["phase"] if prior else "pending"
        if target is None or (phase=="pending" and not upload):
            continue
        if prior and prior["target"]!=target:
            continue
        count=prior["checks"]+1 if prior else 1
        row=write(folder,auth,target,phase,"attempting",count,now)
        state="blocked"
        try:
            project,raw,directory,record=inputs(config,folder,pointer,auth,pending=phase=="pending")
            if phase=="pending":
                existing=api.post_json(library,"/api/filesystem/pathexists",
                    {"directory":api.directory_name(record),"folderPath":target["root"]})
                if existing.get("exists") is False:
                    stream,size=edition.open_audio(directory,auth["parent_job_id"],auth["plan_sha256"],
                                                   auth["completion_id"],audio=pointer["audio"])
                    with stream:
                        phase="uncertain"
                        count=1
                        write(folder,auth,target,phase,"attempting",count,now)
                        recovery.reserve(folder,auth["authorization_id"],target,now)
                        api.upload(library,target,record,raw,stream,size)
                    phase="transferred"
                    state="transferred"
                else:
                    phase="uncertain"
                    count=1
                    write(folder,auth,target,phase,"attempting",count,now)
                    state="uncertain"
            else:
                result=api.find_index(library,target,record,project)
                state=result["state"]
                if phase=="uncertain" and state!="indexed":
                    state=recovery.classify(folder,auth["authorization_id"],target,record,library,state,now,
                                            can_upload=upload)
                    if state=="retry":
                        project,raw,directory,record=inputs(config,folder,pointer,auth,pending=True)
                        if api.resolve_destination(library,auth["destination_key"])!=target:
                            raise SynthesisError("Approved derived destination changed")
                        stream,size=edition.open_audio(directory,auth["parent_job_id"],auth["plan_sha256"],
                                                       auth["completion_id"],audio=pointer["audio"])
                        with stream:
                            existing=api.post_json(library,"/api/filesystem/pathexists",
                                {"directory":api.directory_name(record),"folderPath":target["root"]})
                            if existing.get("exists") is not False:
                                state="occupied"
                            elif not recovery.supported(library):
                                state="upgrade_required"
                            else:
                                recovery.mark_retry(folder,auth["authorization_id"],target,now)
                                api.upload(library,target,record,raw,stream,size)
                                phase,state,count="transferred","transferred",1
                if state=="indexed":
                    phase="indexed"
                    tag=result.get("derived_tag","unknown")
                    if tag not in ("confirmed","missing","unknown"):
                        tag="unknown"
                    row=write(folder,auth,target,phase,state,count,now,identifier(result["item_id"]),derived_tag=tag)
                    return auth
        except SourceError as error:
            state="sign_in" if error.code in ("unauthorized","login_rejected") else "unavailable"
        except (OSError,ValueError,TypeError,KeyError,RecursionError):
            state="blocked"
        write(folder,auth,target,phase,state,count,int(time.time()) if clock is None else clock)
        return auth
    return None
