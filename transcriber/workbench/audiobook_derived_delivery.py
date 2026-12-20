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
SAVED_AUTH = "fitbaus.narrator-derived-delivery-authorization/v2"
SAVED_STATEMENT = "I authorize private Audiobookshelf delivery of this exact saved derived edition and its original EPUB. This is not listening approval or production verification."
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


def edition_pointers(config):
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
            rows.append((folder,pointer))
    return rows


def pointers(config):
    rows = []
    for folder,pointer in edition_pointers(config):
        if "delivery" in pointer:
            auth = pointer["delivery"]
            keys = {"schema","parent_job_id","completion_id","output_sha256","plan_sha256",
                    "request_sha256","project_id","intent_id","destination_key","production_acceptance","authorization_id"}
            saved = isinstance(auth,dict) and auth.get("schema")==SAVED_AUTH
            expected = keys | {"statement","ledger_sha256"} if saved else keys
            digests = keys-{"schema","production_acceptance","intent_id"}
            if (not isinstance(auth,dict) or set(auth)!=expected or auth["schema"] not in (AUTH,SAVED_AUTH)
                    or auth["parent_job_id"]!=folder.name or auth["production_acceptance"] is not False
                    or any(not is_digest(auth[k]) for k in digests)
                    or (not is_digest(auth["intent_id"]) and not (saved and auth["intent_id"] is None))
                    or (saved and (auth["statement"]!=SAVED_STATEMENT or not is_digest(auth["ledger_sha256"])))
                    or seal({k:v for k,v in auth.items() if k!="authorization_id"},"authorization_id")!=auth
                    or pointer.get("completion_id")!=auth["completion_id"]
                    or pointer.get("output_sha256")!=auth["output_sha256"]
                    or pointer.get("audio") not in (edition.AUDIO,edition.LEGACY_AUDIO)):
                raise SynthesisError("Invalid derived delivery authorization")
            rows.append((folder,pointer,auth))
    return rows


def local_candidate(config, folder, pointer):
    if not isinstance(pointer,dict):
        raise SynthesisError("Invalid local-only edition pointer")
    if "delivery" in pointer:
        return None
    if set(pointer) not in ({"completion_id","output_sha256"},{"completion_id","output_sha256","audio"}):
        raise SynthesisError("Invalid local-only edition pointer")
    identity=pointer["completion_id"]
    audio=pointer.get("audio",edition.LEGACY_AUDIO)
    if not is_digest(identity) or audio not in (edition.AUDIO,edition.LEGACY_AUDIO):
        raise SynthesisError("Invalid local-only edition identity")
    directory=folder/identity
    if edition.linked(directory):
        raise SynthesisError("Linked local edition")
    ledger=read_object(directory/"completion.json",edition.completion.MAX)
    plan=ledger.get("plan_sha256")
    if not is_digest(plan):
        raise SynthesisError("Invalid local edition plan")
    ledger,record=edition.checked(directory,folder.name,plan,identity,audio=audio)
    if record["output_sha256"]!=pointer["output_sha256"]:
        raise SynthesisError("Local edition pointer changed")
    if ledger["authorization"]["statement"]!=edition.APPROVAL:
        return None
    if any(path.exists() or edition.linked(path) for path in (folder/FILE,folder/recovery.FILE)):
        raise SynthesisError("Prior derived delivery history exists")
    return ledger,record,audio


def local_summaries(config,projects):
    by_plan={}
    for project in projects:
        by_plan.setdefault(project["plan_sha256"],[]).append(project)
    result={}
    for folder,pointer in edition_pointers(config):
        candidate=local_candidate(config,folder,pointer)
        if candidate is None:
            continue
        ledger,record,audio=candidate
        matches=by_plan.get(ledger["plan_sha256"],[])
        if len(matches)!=1:
            continue
        project=matches[0]
        ident=project["project_id"]
        if ident in result:
            raise SynthesisError("Ambiguous local editions")
        intent=lifecycle.read_intent(config,project)
        result[ident]={"job_id":folder.name,"completion_id":ledger["completion_id"],
                       "output_sha256":record["output_sha256"],"project_id":ident,
                       "intent_id":intent["intent_id"] if intent else None,
                       "destination_key":intent["destination_key"] if intent and intent["mode"]=="api" else None,
                       "can_deliver":not intent or intent["mode"] in ("local","api")}
    return result


def authorize_saved(config,library,request):
    from .audiobook_projects import list_projects
    project,raw=read_project(config,request["project_id"])
    inventory=list_projects(config)
    matches=[row for row in inventory["projects"] if row["plan_sha256"]==project["plan_sha256"]]
    if inventory["truncated"] or inventory["skipped"] or len(matches)!=1 or matches[0]["project_id"]!=project["project_id"]:
        raise SynthesisError("Cannot uniquely identify the saved source project")
    folder=edition.workspace(config,request["job_id"])
    path=folder/edition.POINTER
    if edition.linked(path):
        raise SynthesisError("Linked edition pointer")
    pointer=read_object(path,16384)
    candidate=local_candidate(config,folder,pointer)
    if candidate is None:
        raise SynthesisError("Edition already authorized or not a local Workbench edition")
    ledger,record,audio=candidate
    if (ledger["plan_sha256"]!=project["plan_sha256"] or ledger["completion_id"]!=request["completion_id"]
            or record["output_sha256"]!=request["output_sha256"]):
        raise SynthesisError("Saved edition changed; refresh the collection")
    intent=lifecycle.read_intent(config,project)
    previous=intent["intent_id"] if intent else None
    if previous!=request["intent_id"]:
        raise SynthesisError("Saved destination intent changed; refresh the collection")
    key=request["api_destination"]
    if intent and (intent["mode"]=="filesystem" or (intent["mode"]=="api" and intent["destination_key"]!=key)):
        raise SynthesisError("Delivery must use the previously approved API destination")
    target=api.resolve_destination(library,key)
    if sha(canonical(target))!=key:
        raise SynthesisError("Destination changed")
    books=list_books(config)
    if books["truncated"] or books["skipped"] or any(b["plan_sha256"]==ledger["plan_sha256"] for b in books["books"]):
        raise SynthesisError("Ordinary mastered output exists or inventory is incomplete")
    if protects(config,{ledger["plan_sha256"]}):
        raise SynthesisError("Another derived edition already has delivery authorization")
    stream,_=edition.open_audio(folder/ledger["completion_id"],folder.name,ledger["plan_sha256"],
                               ledger["completion_id"],audio=audio)
    stream.close()
    if read_object(path,16384)!=pointer or lifecycle.read_intent(config,project)!=intent:
        raise SynthesisError("Saved edition or destination changed")
    auth=seal({"schema":SAVED_AUTH,"parent_job_id":folder.name,"completion_id":ledger["completion_id"],
               "output_sha256":record["output_sha256"],"plan_sha256":ledger["plan_sha256"],
               "request_sha256":ledger["request_sha256"],"ledger_sha256":ledger["ledger_sha256"],
               "project_id":project["project_id"],"intent_id":previous,"destination_key":key,
               "statement":SAVED_STATEMENT,"production_acceptance":False},"authorization_id")
    atomic_bytes(path,canonical({**pointer,"audio":audio,"delivery":auth}))
    return status(folder,auth)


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
    saved=auth["schema"]==SAVED_AUTH
    if (project["plan_sha256"]!=auth["plan_sha256"]
            or (intent["intent_id"] if intent else None)!=auth["intent_id"]
            or (not saved and (not intent or intent["mode"]!="api"))
            or (intent and (intent["mode"]=="filesystem" or
                (intent["mode"]=="api" and intent["destination_key"]!=auth["destination_key"])))):
        raise SynthesisError("Approved derived destination changed")
    directory=folder/auth["completion_id"]
    ledger,record=edition.checked(directory,auth["parent_job_id"],auth["plan_sha256"],
                                  auth["completion_id"],audio=pointer["audio"])
    if (record["output_sha256"]!=auth["output_sha256"] or ledger["request_sha256"]!=auth["request_sha256"]
            or ledger["authorization"]["statement"]!=(edition.APPROVAL if saved else statement(intent))
            or (saved and ledger["ledger_sha256"]!=auth["ledger_sha256"])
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
        uploading=False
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
                        uploading=True
                        api.upload(library,target,record,raw,stream,size)
                        uploading=False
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
                                uploading=True
                                api.upload(library,target,record,raw,stream,size)
                                uploading=False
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
            # A failed or unconfirmed transfer is uncertain, not a blocked approval or input.
            state="uncertain" if uploading else "blocked"
        write(folder,auth,target,phase,state,count,int(time.time()) if clock is None else clock)
        return auth
    return None
