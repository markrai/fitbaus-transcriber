from pathlib import Path, PurePosixPath

from transcriber import narrator_contract, narrator_jobs, narrator_policy
from transcriber.narrator_presentation import NOTES_PRESENTATIONS, SPOKEN_PRESENTATIONS
from transcriber.narrator_synthesis import PLANNER_NOTES, PLANNER_V2, POLICY, SynthesisError, is_digest, read_object


POLICY_KEYS = frozenset({"policy", "verifier_python"})
PLANNER_KEYS = frozenset({"planner"})
ORIGINAL_EPUB = "original.epub"
OUTCOMES = ("accepted", "needs_review")
RUN_STATES = ("research_complete", "needs_review", "paused")


class RouteError(SynthesisError):
    pass


def presentation_of(key):
    """The presentation of a registered policy, or None without one."""
    policy = narrator_policy.REGISTRY.get(key)
    return policy["presentation"]["name"] if policy else None


def note_aware(key):
    return presentation_of(key) in NOTES_PRESENTATIONS


def checked_policy_settings(value):
    present = POLICY_KEYS & set(value)
    if "planner" in value and (value["planner"] not in (POLICY, PLANNER_V2, PLANNER_NOTES) or present != POLICY_KEYS):
        raise ValueError()
    if not present:
        return
    if present != POLICY_KEYS:
        raise ValueError()
    try:
        policy = narrator_policy.require_runnable(narrator_policy.registered(value["policy"]))
        if (policy["presentation"]["name"] in NOTES_PRESENTATIONS) != (value.get("planner") == PLANNER_NOTES):
            raise ValueError()
    except SynthesisError:
        raise ValueError() from None
    if not PurePosixPath(value["verifier_python"]).is_absolute():
        raise ValueError()


def saved_job(config, plan):
    try:
        found = narrator_jobs.plan_jobs(Path(config["work_dir"]), plan["plan_sha256"])
    except (OSError, ValueError, TypeError, SynthesisError):
        raise RouteError("Saved narration could not be read; resume refused. Check the local checkpoint store.") from None
    if len(found) > 1:
        raise RouteError("Multiple saved narration identities match this project")
    return found[0] if found else None


def policy_for(config, plan):
    planner = plan.get("policy", POLICY)
    modern = planner in (PLANNER_V2, PLANNER_NOTES)
    if config.get("backend") != "mlx":
        if modern:
            raise RouteError("Sentence-aware plans require the verified macOS MLX route.")
        return None
    job = saved_job(config, plan)
    if job is not None and job["schema"] == narrator_jobs.JOB_SCHEMA:
        if modern:
            raise RouteError("Sentence-aware plans cannot use legacy narration checkpoints.")
        return None
    if job is not None:
        if job.get("contract_schema") == narrator_contract.BATCH_SCHEMA:
            raise RouteError("This experimental batch job requires its original CLI runtime and explicit batch size. Existing audio is retained.")
        if note_aware(job["policy"]) != (planner == PLANNER_NOTES):
            raise RouteError("Saved narration policy and note-aware planner disagree.")
        try:
            narrator_policy.require_runnable(narrator_policy.registered(job["policy"]))
        except SynthesisError:
            raise RouteError("This book's saved narration uses generation policy %s, which this version cannot "
                             "continue. Existing audio is retained." % job["policy"]) from None
        if "verifier_python" not in config:
            raise RouteError("This book's saved narration uses verified generation policy %s. Configure the local "
                             "verifier (policy and verifier_python) to continue." % job["policy"])
        return job["policy"]
    if modern and not POLICY_KEYS <= set(config):
        raise RouteError("Sentence-aware plans require a configured generation policy and local verifier.")
    selected = config.get("policy")
    if note_aware(selected) != (planner == PLANNER_NOTES):
        raise RouteError("Note-aware synthesis requires the matching sentence-notes-v1 planner and generation policy.")
    if planner != PLANNER_V2 and presentation_of(selected) in SPOKEN_PRESENTATIONS and not note_aware(selected):
        raise RouteError("Spoken presentation requires the sentence-chunks-v2 planner.")
    return selected


def policy_command(config, directory, max_new, progress, stop_file, root):
    prefix = ["/usr/bin/env", "PYTHONPATH=" + str(root), "HF_HUB_OFFLINE=1", "TRANSFORMERS_OFFLINE=1"]
    if progress:
        prefix += ["FITBAUS_NARRATOR_PROGRESS_MODEL=" + config["model_sha256"],
                   "FITBAUS_NARRATOR_STOP_FILE=" + str(stop_file)]
        if config.get("expected_job_id"):
            prefix += ["FITBAUS_NARRATOR_EXPECTED_JOB=" + config["expected_job_id"]]
    prefix += [config["python"], "-B", "-m", "transcriber.narrator_n5", "policy-run"]
    for name in ("source", "review", "plan"):
        prefix += ["--" + name, str(directory / (name + ".json"))]
    for name in ("profile", "reference_audio", "reference_text", "model", "model_sha256", "verifier_python"):
        prefix += ["--" + name.replace("_", "-"), config[name]]
    if note_aware(config["narration_policy"]):
        prefix += ["--original-epub", str(directory / ORIGINAL_EPUB)]
    return prefix + ["--policy", config["narration_policy"], "--work-dir", str(directory.parent.parent),
                     "--max-new", str(max_new), "--accept-research-license"]


def retained_policy(directory, job):
    policy = narrator_jobs.read_policy(directory, job)
    if job["schema"] == narrator_jobs.JOB_SCHEMA_V3:
        narrator_jobs.read_contract(directory, job)
    return policy


def saved_terminal_job(config, plan):
    job = saved_job(config, plan)
    if job is None or job["schema"] not in narrator_jobs.VERSIONED_JOB_SCHEMAS:
        return None
    directory = Path(config["work_dir"]) / narrator_jobs.STORE / job["job_id"]
    retained_policy(directory, job)
    state = narrator_jobs.job_state(directory, job, plan)
    return job if not state["pending"] else None


def regeneration_refusal(config, job):
    if job.get("contract_schema") == narrator_contract.BATCH_SCHEMA:
        return "This experimental batch job requires the original CLI runtime for regeneration."
    if job["schema"] == narrator_jobs.JOB_SCHEMA_V3 and job["contract_schema"] not in narrator_contract.SERIAL_SCHEMAS:
        return "This saved narration uses an older synthesis contract. Restore the original qualified checkout and environment before requesting regeneration."
    if config.get("backend") != "mlx" or not POLICY_KEYS <= set(config):
        return "Configure the original local verifier and narration policy before requesting regeneration."
    return None


def opened_job(root, plan, job_id, adapter_sha256):
    directory = Path(root) / narrator_jobs.STORE / job_id
    if not is_digest(job_id) or directory.is_symlink() or directory.parent.is_symlink():
        raise SynthesisError("Invalid private job directory")
    job = narrator_jobs.sealed_job(read_object(directory / "job.json", 16384), job_id)
    if (job["schema"] not in narrator_jobs.VERSIONED_JOB_SCHEMAS or job["plan_sha256"] != plan["plan_sha256"]
            or job["segment_count"] != plan["segment_count"] or job["adapter_sha256"] != adapter_sha256):
        raise SynthesisError("Saved narration metadata changed")
    retained_policy(directory, job)
    return directory, job


def checked_result(root, plan, config, result):
    count = plan["segment_count"]
    review = result.get("needs_review_segments")
    if (result.get("schema") != narrator_jobs.RUN_SCHEMA or result.get("research_only") is not True
            or result.get("synthesis_qualified") is not False
            or result.get("model_sha256") != config["model_sha256"] or result.get("segment_count") != count
            or result.get("policy") != config["narration_policy"] or result.get("state") not in RUN_STATES
            or type(result.get("completed_segments")) is not int or type(result.get("generated_segments")) is not int
            or not isinstance(review, list) or any(type(i) is not int or not 0 <= i < count for i in review)):
        raise SynthesisError("Invalid verified narration report")
    directory, job = opened_job(root, plan, result.get("job_id"), result.get("adapter_sha256"))
    state = narrator_jobs.job_state(directory, job, plan)
    if (len(state["accepted"]) != result["completed_segments"] or state["needs_review"] != review
            or state["audio_frames"] != result.get("audio_frames")
            or len(state["pending"]) != result.get("pending_segments")):
        raise SynthesisError("Verified narration report disagrees with saved checkpoints")
    return state


def checked_event(event, plan, config, budget):
    count = plan["segment_count"]
    if (not isinstance(event, dict) or event.get("plan_sha256") != plan["plan_sha256"]
            or event.get("model_sha256") != config["model_sha256"] or event.get("segment_count") != count
            or event.get("policy") != config["narration_policy"]
            or not is_digest(event.get("job_id")) or not is_digest(event.get("adapter_sha256"))
            or any(type(event.get(key)) is not int for key in
                   ("completed_segments", "needs_review_segments", "generated_segments", "audio_frames"))
            or not 0 <= event["generated_segments"] <= budget
            or not 0 <= event["completed_segments"] + event["needs_review_segments"] <= count
            or not 0 <= event["audio_frames"] <= event["completed_segments"] * 24000 * 120):
        raise SynthesisError("Invalid live checkpoint progress")
    if ("last_segment" in event) != (event["generated_segments"] > 0):
        raise SynthesisError("Invalid live checkpoint progress")
    if "last_segment" in event and (type(event["last_segment"]) is not int or not 0 <= event["last_segment"] < count
                                    or event.get("last_outcome") not in OUTCOMES):
        raise SynthesisError("Invalid live checkpoint progress")
    return event


def verified_policy_audio(root, plan, job_id, adapter_sha256, index):
    directory, job = opened_job(root, plan, job_id, adapter_sha256)
    found = narrator_jobs.verified_segment(directory, job, plan["segments"][index])
    if found is None:
        raise SynthesisError("Narration checkpoint is missing")
    return found[0]


def review_passages(root, plan, job_id, adapter_sha256, indices, titles):
    directory, job = opened_job(root, plan, job_id, adapter_sha256)
    passages = []
    for index in indices:
        segment = plan["segments"][index]
        request = narrator_jobs.review_request(directory, job, segment)
        if request is None:
            raise SynthesisError("Review request is missing")
        section = segment["section_index"]
        passages.append({"index": index, "section_index": section,
                         "section_title": titles.get(section, "Section %d" % (section + 1)),
                         "reasons": request["reasons"], "text": segment["text"]})
    return passages
