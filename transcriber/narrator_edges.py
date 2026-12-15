"""Opening- and closing-word checks for verified narration (risk-v2).

Boundary evidence from the qualification book showed narration that drops or garbles the first words of a
piece, most often when a synthesis unit starts inside a sentence. A word-error-rate check over the whole
piece misses that, and so did risk-v1's run-length check. This module measures each edge separately,
counting missing words (deletions) apart from misrecognised ones (substitutions), so that ASR spelling and
pronunciation disagreements are not mistaken for missing content.

All functions are pure. Thresholds come from the policy.
"""
import io
import wave

from .narrator_fidelity import align_words
from .narrator_lab_text import equivalence_words
from .narrator_planner import sentence_starts
from .narrator_synthesis import SynthesisError


JUDGE_WINDOW = 200
SAMPLE_RATE = 24000
MAX_CONTEXT_WORDS = 400


def edge_counts(changes, first, last):
    """Leading and trailing deletions and substitutions of reference words in [first, last)."""
    deleted, substituted = set(), set()
    for change in changes:
        index = change["reference_index"]
        if first <= index < last:
            if change["op"] == "deletion":
                deleted.add(index)
            elif change["op"] == "substitution":
                substituted.add(index)
    matched = [i for i in range(first, last) if i not in deleted and i not in substituted]
    if not matched:
        return {"opening_deletions": len(deleted), "opening_substitutions": len(substituted),
                "closing_deletions": len(deleted), "closing_substitutions": len(substituted),
                "anchored": False}
    head, tail = range(first, matched[0]), range(matched[-1] + 1, last)
    return {"opening_deletions": sum(i in deleted for i in head),
            "opening_substitutions": sum(i in substituted for i in head),
            "closing_deletions": sum(i in deleted for i in tail),
            "closing_substitutions": sum(i in substituted for i in tail), "anchored": True}


def measure(expected, transcript, context=""):
    """Edge counts of `expected` within `transcript`, which may begin with audio of `context`."""
    reference = equivalence_words(expected)
    if not reference:
        raise ValueError("Reference contains no scorable words")
    prefix = equivalence_words(context)[-MAX_CONTEXT_WORDS:] if context else []
    changes = align_words(prefix + reference, equivalence_words(transcript))
    return edge_counts(changes, len(prefix), len(prefix) + len(reference))


def opens_inside_sentence(previous_text, start_boundary=None, text=""):
    """Whether a unit starts inside a sentence: recorded by planner v2, otherwise judged from the
    preceding text of the same section and the unit's own text (planner v1 plans and sub-segment pieces
    record nothing). The judgement uses planner v2's sentence detector, so an abbreviation, initial or
    date such as "(d. 390" before the unit is not mistaken for the end of a sentence."""
    if start_boundary is not None:
        return start_boundary in ("line", "clause", "word")
    if previous_text is None:
        return False
    tail = previous_text[-JUDGE_WINDOW:]
    head = text[:JUDGE_WINDOW]
    start = len(tail) + len(head) - len(head.lstrip())
    if not head.strip():
        return False
    return start not in sentence_starts(tail + head)


def flags(counts, rules, inside):
    """Edges whose counts need a second reading. With `word_review_deletions` (policy r4), fewer missing
    words than the rejection floor also need one: they can only lead to review, never to regeneration."""
    opening_floor = min(rules["opening_deletions"], rules.get("word_review_deletions", rules["opening_deletions"]))
    closing_floor = min(rules["closing_deletions"], rules.get("word_review_deletions", rules["closing_deletions"]))
    found = []
    if counts["opening_deletions"] >= opening_floor or (
            inside and counts["opening_deletions"] + counts["opening_substitutions"] >= rules["inside_opening_edits"]):
        found.append("opening")
    if counts["closing_deletions"] >= closing_floor:
        found.append("closing")
    if not counts["anchored"]:
        found = ["opening", "closing"]
    return found


def frames_of(raw_wav):
    with wave.open(io.BytesIO(raw_wav), "rb") as stream:
        if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) != (1, 2, SAMPLE_RATE):
            raise SynthesisError("Expected 24 kHz mono PCM16 audio for corroboration")
        return stream.readframes(stream.getnframes())


def corroboration_probe(piece_wav, context_wav=None, context_s=6.0, pad_s=1.0):
    """The piece preceded by the tail of the preceding accepted audio (or silence) and followed by silence,
    so the recogniser never judges the piece's first or last words at a clip edge."""
    lead = b"\x00\x00" * int(SAMPLE_RATE * pad_s)
    if context_wav is not None:
        pcm = frames_of(context_wav)
        lead = pcm[-int(SAMPLE_RATE * context_s) * 2:]
    body = lead + frames_of(piece_wav) + b"\x00\x00" * int(SAMPLE_RATE * pad_s)
    stream = io.BytesIO()
    with wave.open(stream, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(body)
    return stream.getvalue()
