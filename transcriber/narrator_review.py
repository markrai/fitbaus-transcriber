from . import narrator_jobs as jobs
from . import narrator_presentation
from .narrator_policy import MAX_REGENERATION_ROUNDS
from .narrator_synthesis import SynthesisError, job_lock


MAX_NOTE_CHARS = 1024


def current_layout(directory, policy, segment):
    level = jobs.layout_level(directory, segment["index"])
    return narrator_presentation.layout(segment["text"], policy, level)


def reviewed_layout(directory, job, policy, segment):
    request = jobs.review_request(directory, job, segment)
    if request is None:
        raise SynthesisError("This passage is not awaiting review")
    layout = current_layout(directory, policy, segment)
    if jobs.layout_identity(layout) != request["layout_sha256"]:
        raise SynthesisError("Review request does not match the saved passage layout")
    return request, layout


def detail(directory, job, policy, segment):
    request = jobs.review_request(directory, job, segment)
    accepted = jobs.verified_segment(directory, job, segment)
    layout = current_layout(directory, policy, segment)
    if request is not None and accepted is None and jobs.layout_identity(layout) != request["layout_sha256"]:
        raise SynthesisError("Review request does not match the saved passage layout")
    rounds = jobs.regeneration_rounds(directory, segment["index"])
    pieces = []
    for piece, span in enumerate(layout["pieces"]):
        history = jobs.piece_attempts(directory, job, segment, layout, piece, jobs.MAX_ATTEMPT_FILES)
        pieces.append({"piece": piece, "content_class": span["content_class"],
                       "text": segment["text"][span["start"]:span["end"]],
                       "attempts": [{"attempt": record["attempt"], "route": record["route"],
                                     "precision": record["precision"], "outcome": record["outcome"],
                                     "reasons": record["verification"]["reasons"],
                                     "transcript": record["verification"].get("transcript", ""),
                                     "audio_s": round(record["frames"] / 24000, 2)}
                                    for record, _ in history]})
        if policy["presentation"]["name"] == narrator_presentation.SPOKEN_PRESENTATION:
            source = segment["text"][span["start"]:span["end"]]
            spoken, edits = narrator_presentation.present(source, narrator_presentation.SPOKEN_PRESENTATION)
            pieces[-1]["presentation"] = narrator_presentation.presentation_evidence(
                source, spoken, edits, narrator_presentation.SPOKEN_PRESENTATION)
    state = "accepted" if accepted is not None else "needs_review" if request is not None else "pending"
    return {"index": segment["index"], "state": state, "reasons": request["reasons"] if request else [],
            "decision": accepted[1]["decision"] if accepted else None, "layout_level": layout["level"],
            "regeneration_rounds_used": rounds, "regeneration_rounds_left": MAX_REGENERATION_ROUNDS - rounds,
            "pieces": pieces}


def attempt_audio(directory, job, policy, segment, piece, attempt):
    layout = current_layout(directory, policy, segment)
    if type(piece) is not int or not 0 <= piece < len(layout["pieces"]) or type(attempt) is not int \
            or not 0 <= attempt < jobs.MAX_ATTEMPT_FILES:
        raise SynthesisError("Attempt unavailable")
    found = jobs.read_attempt(directory, job, segment, layout, piece, attempt)
    if found is None:
        raise SynthesisError("Attempt unavailable")
    return found[1]


def checked_note(note):
    if not isinstance(note, str) or not note.strip() or len(note) > MAX_NOTE_CHARS or "\x00" in note:
        raise SynthesisError("Describe what you checked when accepting a passage (up to 1,024 characters)")
    return note.strip()


def accept(directory, job, policy, segment, choices, note):
    note = checked_note(note)
    with job_lock(directory):
        _, layout = reviewed_layout(directory, job, policy, segment)
        if (not isinstance(choices, list) or len(choices) != len(layout["pieces"])
                or any(type(choice) is not int for choice in choices)):
            raise SynthesisError("Choose one attempt for every piece of the passage")
        records = []
        for piece, choice in enumerate(choices):
            found = (jobs.read_attempt(directory, job, segment, layout, piece, choice)
                     if 0 <= choice < jobs.MAX_ATTEMPT_FILES else None)
            if found is None:
                raise SynthesisError("Choose one saved attempt for every piece of the passage")
            records.append(found)
        return jobs.commit_segment(directory, job, segment, layout, records, "human-accepted", {"note": note})


def regenerate(directory, job, policy, segment):
    with job_lock(directory):
        reviewed_layout(directory, job, policy, segment)
        return jobs.grant_regeneration(directory, job, segment)
