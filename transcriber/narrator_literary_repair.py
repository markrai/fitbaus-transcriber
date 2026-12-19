"""Explicit, source-preserving repairs for confirmed literary narration defects."""
import re

from . import narrator_presentation as presentation
from .narrator_planner import sentence_starts
from .narrator_qualification import canonical, sha
from .narrator_synthesis import MAX_SEGMENT_CHARS, SynthesisError, seal

NAME = "literary-repair-v1"
BRACKETS = re.compile(r"\[([^\[\]\n]+)\]")
QUOTES = re.compile(r'“([^“”\n]+)”|"([^"\n]+)"')
START_I = re.compile(r'^\s*["“‘(]*I\b')


def literary(text):
    return (any(c.isalpha() for c in text) and not any(c.isdigit() for c in text)
            and all(c.isalpha() or c.isspace() or c in "'’‘\"“”.,;:!?-–—" for c in text))


def propose(segment, start, end, policy_name, *, brackets=False, quotes=False):
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(segment["text"]):
        raise SynthesisError("Invalid repair source span")
    if policy_name not in presentation.SPOKEN_PRESENTATIONS or policy_name in presentation.NOTES_PRESENTATIONS:
        raise SynthesisError("Repair requires an original non-note spoken policy")
    span = {"start": start, "end": end}
    source = segment["text"][start:end]
    old, edits = presentation.present_piece(segment, span, policy_name)
    edits = list(edits)
    changes = []
    bracket_depth = 0
    nested_or_unbalanced = False
    for char in source:
        if char == "[":
            bracket_depth += 1
            nested_or_unbalanced |= bracket_depth > 1
        elif char == "]":
            bracket_depth -= 1
            nested_or_unbalanced |= bracket_depth < 0
    brackets_safe = not nested_or_unbalanced and bracket_depth == 0
    for enabled, pattern, rule in ((brackets and brackets_safe, BRACKETS, "literary-bracket-delimiter"),
                                   (quotes, QUOTES, "literary-quote-delimiter")):
        if not enabled:
            continue
        for match in pattern.finditer(source):
            inner = next(g for g in match.groups() if g is not None)
            if not literary(inner):
                continue
            if ((match.start() and source[match.start()-1].isalnum())
                    or (match.end() < len(source) and source[match.end()].isalnum())):
                continue
            for pos in (match.start(), match.end()-1):
                if any(e["source_start"] <= pos < e["source_end"] for e in edits):
                    raise SynthesisError("Repair conflicts with original presentation")
                changes.append({"source_start": pos, "source_end": pos+1,
                                "source": source[pos], "spoken": "", "rule": rule})
    edits.extend(changes)
    edits.sort(key=lambda e: (e["source_start"], e["source_end"]))
    spoken = presentation.apply_spoken_edits(source, edits)
    def words(text):
        return re.sub(r'[\[\]"“”]', "", text)
    if words(old) != words(spoken):
        raise SynthesisError("Repair changed more than literary delimiters")
    presentation.refuse_vocal_command(spoken)
    return seal({"schema": NAME, "segment_index": segment["index"], "segment_text_sha256": segment["text_sha256"],
                 "start": start, "end": end, "source_sha256": sha(source.encode("utf-8")),
                 "original_policy": policy_name, "brackets": brackets, "quotes": quotes,
                 "original_spoken": old, "spoken": spoken, "spoken_sha256": sha(spoken.encode("utf-8")),
                 "edits": edits, "repair_edits": changes, "acceptance_authorized": False}, "repair_sha256")


def opening_boundary(segment, layout, piece, policy):
    """Suggest moving an internal cut before an I-opening piece; never cross a passage boundary."""
    from .narrator_jobs import checked_layout
    checked_layout(segment, layout)
    pieces = layout["pieces"]
    if type(piece) is not int or not 0 <= piece < len(pieces):
        raise SynthesisError("Invalid repair piece")
    text = segment["text"]
    if not START_I.match(text[pieces[piece]["start"]:pieces[piece]["end"]]):
        return None
    if piece == 0 or pieces[piece-1]["content_class"] != "prose" or pieces[piece]["content_class"] != "prose":
        return None
    left, cut, right = pieces[piece-1]["start"], pieces[piece]["start"], pieces[piece]["end"]
    name = policy["presentation"]["name"]
    if name in presentation.NOTES_PRESENTATIONS:
        return None
    protected = presentation.protected_spans(text, name, section_start=presentation.opens_section(segment))
    protected += [(m.start(), m.end()) for pattern in (BRACKETS, QUOTES) for m in pattern.finditer(text)]
    candidates = []
    for position, kind in sentence_starts(text).items():
        if not left < position < cut or any(a < position < b for a,b in protected):
            continue
        if not text[left:position].strip() or START_I.match(text[position:right]):
            continue
        if right-position > MAX_SEGMENT_CHARS:
            continue
        projections = [propose(segment, a,b,name) for a,b in ((left,position),(position,right))]
        cap = policy["segmentation"]["max_audio_s"]
        rate = policy["segmentation"]["letters_per_s"]
        if all(presentation.estimated_seconds(p["spoken"], rate) <= cap for p in projections):
            candidates.append((position, projections))
    if not candidates:
        return None
    position, projections = max(candidates, key=lambda row: row[0])
    return {"identity": NAME, "old_boundary": cut, "new_boundary": position,
            "replaced_pieces": [piece-1,piece], "projections": projections,
            "acceptance_authorized": False}
