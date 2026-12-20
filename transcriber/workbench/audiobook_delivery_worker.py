"""Resume approved API transfers and reconcile indexing without a browser."""
import threading
import time

from transcriber.audiobookshelf import SourceError
from transcriber.narrator_synthesis import SynthesisError, atomic_bytes, canonical, read_object, seal, sha
from . import audiobook_api_delivery as api, audiobook_lifecycle as lifecycle
from .audiobook_delivery import delivery_receipt
from .audiobook_library import list_books, library_root
from .audiobook_projects import list_projects

SCHEMA = "fitbaus.narrator-delivery-monitor/v1"
INTERVAL = 15
MAX_CHECKS = 20
MAX_DELAY = 300
TERMINAL = frozenset({"indexed", "conflict", "exhausted", "retry_exhausted", "legacy_hold"})
RESULTS = TERMINAL | {"attempting", "pending", "uncertain", "transferred", "not_indexed",
                      "incomplete", "inconclusive", "unavailable", "sign_in", "blocked",
                      "occupied", "settling", "upgrade_required", "upload_denied"}


def monitor_path(config, job):
    return api.receipt_path(config, job).with_name("delivery-monitor.json")


def read_monitor(config, job, book_id):
    path = monitor_path(config, job)
    if path.is_symlink():
        raise SynthesisError("Linked delivery monitor")
    if not path.exists():
        return None
    row = read_object(path, 16384)
    keys = {"schema","job_id","book_id","target_key","phase","checks","next_at","state","monitor_id"}
    from transcriber.narrator_synthesis import is_digest
    if (not isinstance(row, dict) or set(row) != keys or row["schema"] != SCHEMA
            or row["job_id"] != job or row["book_id"] != book_id or not is_digest(row["target_key"])
            or row["phase"] not in ("pending","uncertain","transferred","indexed")
            or type(row["checks"]) is not int or not 1 <= row["checks"] <= MAX_CHECKS
            or type(row["next_at"]) is not int or row["next_at"] < 0 or row["state"] not in RESULTS
            or seal({k:v for k,v in row.items() if k != "monitor_id"},"monitor_id") != row):
        raise SynthesisError("Invalid delivery monitor")
    return row


def write_monitor(config, job, book_id, key, phase, count, now, state):
    if count >= MAX_CHECKS and state not in TERMINAL:
        state = "exhausted"
    delay = min(MAX_DELAY, INTERVAL * 2 ** min(count-1, 5))
    row = seal({"schema":SCHEMA,"job_id":job,"book_id":book_id,"target_key":key,
                "phase":phase,"checks":count,"next_at":now+delay,"state":state},"monitor_id")
    path = monitor_path(config, job)
    if path.is_symlink():
        raise SynthesisError("Linked delivery monitor")
    atomic_bytes(path,canonical(row))
    return row


def summary(config, job, book_id):
    try:
        row = read_monitor(config,job,book_id)
        if row is None:
            return None
        receipt = api.api_receipt(config,job,book_id)
        if receipt and (receipt["state"] == "indexed" or row["target_key"] != sha(canonical(receipt["target"]))):
            return None
        return {k:row[k] for k in ("state","checks","next_at")}
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return {"state":"blocked"}


def candidates(config, now):
    inventory = list_books(config)
    if inventory["truncated"] or inventory["skipped"]:
        raise SynthesisError("Incomplete delivery inventory")
    projects = None
    result = []
    for book in inventory["books"]:
        job, book_id = book["job_id"], book["book_id"]
        try:
            receipt = api.api_receipt(config,job,book_id)
            if delivery_receipt(config,job,book_id) is not None:
                continue
            if receipt is not None:
                if receipt["state"] == "indexed":
                    continue
                key, phase, project = sha(canonical(receipt["target"])), receipt["state"], receipt["project_id"]
            else:
                if not book["local_audio"]:
                    continue
                if projects is None:
                    projects = list_projects(config)
                matches = [p for p in projects["projects"] if p["plan_sha256"] == book["plan_sha256"]]
                if projects["truncated"] or projects["skipped"] or len(matches) != 1:
                    continue
                intent = lifecycle.read_intent(config,matches[0])
                if not intent or intent["mode"] != "api":
                    continue
                key, phase, project = intent["destination_key"], "pending", matches[0]["project_id"]
            prior = read_monitor(config,job,book_id)
            if prior and prior["target_key"] != key:
                continue
            if prior and prior["phase"] == phase:
                if prior["state"] in TERMINAL or prior["checks"] >= MAX_CHECKS or prior["next_at"] > now:
                    continue
                count = prior["checks"]+1
            else:
                count = 1
            result.append({"job_id":job,"book_id":book_id,"project_id":project,
                           "plan_sha256":book["plan_sha256"],"key":key,
                           "phase":phase,"receipt":receipt,"count":count,
                           "due":prior["next_at"] if prior else 0})
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            continue
    return sorted(result,key=lambda row:(row["due"],row["job_id"]))


def tick(config, library, *, now=None):
    clock = now
    now = int(time.time()) if clock is None else clock
    pending = candidates(config,now)
    if not pending:
        return None
    destinations, upload = api.library_access(library)
    accessible = {row["key"]:row["target"] for row in destinations}
    for task in pending:
        target = accessible.get(task["key"])
        if target is None or (task["phase"] == "pending" and not upload):
            continue
        job, book_id, project, key, phase, count = (task[k] for k in (
            "job_id","book_id","project_id","key","phase","count"))
        receipt = api.api_receipt(config,job,book_id)
        if receipt != task["receipt"]:
            continue
        if receipt is None:
            current_intent = lifecycle.read_intent(config,{"project_id":project,"plan_sha256":task["plan_sha256"]})
            if not current_intent or current_intent["mode"] != "api" or current_intent["destination_key"] != key:
                continue
            receipt = api.prepare_delivery(config,job,book_id,project,target)
        if receipt["target"] != target or receipt["project_id"] != project:
            continue
        write_monitor(config,job,book_id,key,phase,count,now,"attempting")
        state = "unavailable"
        try:
            if phase == "pending":
                result = api.deliver_api(config,library,job,book_id,project,target)
            else:
                result = api.check_api_index(config,library,job,book_id)
            state = result["state"]
            if phase == "uncertain" and state in ("not_indexed", "incomplete", "inconclusive"):
                from . import audiobook_upload_recovery
                if audiobook_upload_recovery.path_for(api.receipt_path(config, job).parent).exists():
                    state = api.recover_uncertain(config, library, job, book_id, can_upload=upload,
                                                  now=now, index_state=state)
            if state not in RESULTS:
                state = "inconclusive"
        except SourceError as error:
            state = "sign_in" if error.code in ("unauthorized","login_rejected") else "unavailable"
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            state = "blocked"
        current = api.api_receipt(config,job,book_id)
        if current is None or current["target"] != target:
            raise SynthesisError("Delivery receipt changed")
        if current["state"] == "indexed":
            state = "indexed"
        final_phase = current["state"]
        if final_phase != phase:
            count = 1
        write_monitor(config,job,book_id,key,final_phase,count,
                      int(time.time()) if clock is None else clock,state)
        return {"job_id":job,"book_id":book_id,"state":final_phase}
    return None


class DeliveryWorker:
    def __init__(self, cycle):
        self.cycle = cycle
        self.stop_event = threading.Event()
        self.thread = None

    def start(self):
        if self.thread is not None:
            raise RuntimeError("Delivery worker already started")
        self.thread = threading.Thread(target=self.run,name="fitbaus-delivery",daemon=False)
        self.thread.start()

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.cycle()
            except (OSError, ValueError, TypeError, KeyError, RecursionError, RuntimeError):
                pass
            if self.stop_event.wait(INTERVAL):
                break

    def stop(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join()
