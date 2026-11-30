import http.client
import json
import time

from .background import prepared_id
from .transcript_retirement import PlanUnavailable, plan_retirement

SCHEMA = "fitbaus.supersession-qualification/v1"
MAX_PROBES = 16
MAX_RESPONSE_BYTES = 1024 * 1024 + 4096


def request_status(config, token, path):
    headers = {"Authorization": "Bearer " + config.token}
    if token is not None:
        headers["X-Audiobookshelf-Token"] = token
    conn = http.client.HTTPConnection("127.0.0.1", config.port, timeout=10)
    try:
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("Qualification response exceeds limit")
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError("Invalid qualification response")
        return response.status, body
    finally:
        conn.close()


def qualify_supersession(plan, request, *, limit=MAX_PROBES, timeout=60):
    if type(limit) is not int or not 1 <= limit <= MAX_PROBES:
        raise ValueError("Invalid qualification limit")
    identity = {key: plan[key] for key in ("source_id", "item_id", "audio_revision")}
    replacement = plan["replacement"]
    candidates = sorted(
        (row for row in plan["live_jobs"]["candidates"]
         if row["state"] == "ready" and row["assessment"] == "review_only"),
        key=lambda row: (row["start_ms"], row["end_ms"], row["job_id"]))
    output = {"schema": SCHEMA, **identity, "plan_digest": plan["plan_digest"],
              "replacement_parent_id": replacement["parent_id"] if replacement else None,
              "eligible_windows": len(candidates), "requested_limit": limit,
              "windows": [], "checks": 0, "failed_checks": 0,
              "submission_exercised": False, "replacement_transcript_http_exercised": False,
              "physical_trainer_exercised": False, "deletion_authorized": False}
    if replacement is None or not candidates:
        output["verdict"] = "NOT_QUALIFIED_NO_COMPARABLE_WINDOWS"
        return output

    deadline = time.monotonic() + timeout

    def check(path, authorized, predicate):
        if time.monotonic() >= deadline:
            raise PlanUnavailable("supersession_qualification_budget")
        status, body = request(path, authorized)
        passed = bool(predicate(status, body))
        output["checks"] += 1
        output["failed_checks"] += int(not passed)
        return {"http_status": status, "passed": passed}

    def conflict(status, body):
        return status == 409 and body.get("error") == "superior_transcript_available"

    def missing_credential(status, body):
        return status == 401 and body.get("error") == "source_credential_required"

    for row in candidates[:limit]:
        old = "/v1/jobs/" + row["job_id"]
        new_id = prepared_id(replacement["parent_id"], row["start_ms"], row["end_ms"])
        expected = {**identity, "job_id": new_id, "start_ms": row["start_ms"],
                    "end_ms": row["end_ms"], "profile": replacement["profile"],
                    "state": "ready", "prepared": True, "dispatch": "idle"}

        def ready(status, body):
            return (status == 200 and body.get("prepared") is True
                    and all(body.get(key) == value for key, value in expected.items())
                    and type(body.get("start_ms")) is int and type(body.get("end_ms")) is int)

        checks = {"stale_status": check(old, True, conflict),
                  "stale_transcript": check(old + "/transcript", True, conflict),
                  "missing_source_credential": check(old, False, missing_credential),
                  "replacement_status": check("/v1/jobs/" + new_id, True, ready)}
        output["windows"].append({"old_job_id": row["job_id"], "replacement_job_id": new_id,
                                  "start_ms": row["start_ms"], "end_ms": row["end_ms"], "checks": checks})
    if output["failed_checks"]:
        output["verdict"] = "FAIL"
    elif len(candidates) > limit:
        output["verdict"] = "SAMPLED_SERVER_BOUNDARY_PASS"
    else:
        output["verdict"] = "SERVER_BOUNDARY_PASS"
    return output


def qualify_deployed(config, manifest, token, *, limit=MAX_PROBES):
    plan = plan_retirement(config.data_dir / "background" / "background.sqlite3", manifest,
                           config.engine, data_dir=config.data_dir)
    return qualify_supersession(plan, lambda path, authorized: request_status(
        config, token if authorized else None, path), limit=limit)
