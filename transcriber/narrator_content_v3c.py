"""risk-v3c: risk-v3 with spoken-equivalence-v3 and corroboration that requires the same defect.

risk-v3 (narrator_content) rejects a difference of the first reading when the second reading, the same audio after
the preceding accepted audio, shows a difference "near" it, and sends it to review when it does not. Phase FR.3A
found two faults in that test:

- `near` counts spans that only touch: a substitution at word 7 is "confirmed" by a missing word 8, and an insertion
  before word 7 by any difference that starts or ends at word 7;
- it ignores what the difference is: a substitution heard as one word is "confirmed" by the second reading hearing
  another word, or by a missing word, or by an insertion.

So substantively different findings counted as one corroborated defect and rejected (which retries, then
reviews) where the readings in fact disagreed (which reviews). And a second-reading difference beside an unrelated
first-reading one was never examined.

risk-v3c corroborates a first-reading difference only with a second-reading difference that is the same defect:

- missing words: only the shared missing reference positions are confirmed; any remainder is reported as disagreement;
- heard words (substitutions, numbers, added words): the second reading hears the same words, by spoken
  equivalence, at the same place. "The same place" is an overlap of at least one reference word, or, where either
  difference is an insertion between two words, touching that insertion point. The two readings' alignments may
  describe one defect differently: a junk word after "17" is an insertion in one reading and "17" heard as the junk
  word in the other. What makes them one defect is the heard word, not the label.

A missing word never corroborates a heard word or the reverse, and a different wrong word never corroborates
another: those are readings that disagree.

A second-reading difference that corroborates nothing is judged by risk-v3's second-reading rule (a missing first
or last word rejects, a repetition goes to review, anything else decides nothing). Everything else is risk-v3:
the categories, the long-run rule without a second reading, reference marks, stock phrases, and the rule that the
second reading never clears a difference of the first. Thresholds come from the same policy keys.

Changing corroboration can only move a verdict between reject and review, or add a second-reading reason; it never
accepts a piece that risk-v3 with spoken-equivalence-v3 would not accept. risk-v3 and narrator_content are unchanged.
This module is not registered as a production policy: it is used by offline replay until a later phase qualifies it.
"""
import copy

from . import narrator_content as v1
from . import narrator_equivalence_v3 as equivalence
from . import narrator_verifier
from .narrator_lab_text import duration_ratio
from .narrator_synthesis import SynthesisError


NAME = "risk-v3c"
BASE = "risk-v3"
CORROBORATION = "same-defect-v1"
REASONS = v1.REASONS
REJECTIONS = v1.REJECTIONS
REVIEWS = v1.REVIEWS


def differences(expected, transcript, context=""):
    """As risk-v3's differences, under spoken-equivalence-v3."""
    found, aside = [], []
    result = equivalence.compare(expected, transcript, context)
    for row in result["edits"]:
        stock = (row["kind"] == "extra" and row["start"] == result["reference_units"]
                 and "".join(c for c in row["heard"].lower() if c.isalpha()) in v1.STOCK_PHRASES)
        (aside if row["kind"] == "variant" or stock else found).append(row)
    return result, found, aside


def printed_marks(expected):
    """risk-v3's reference-mark positions, counted in spoken-equivalence-v3's units."""
    text = equivalence.plain(expected)
    return {n for n, unit in enumerate(equivalence.tokens(expected)) if unit.kind == "number" and unit.text.isdigit()
            and unit.start and not text[unit.start - 1].isspace() and text[unit.start - 1] not in "([{-–—−/:$£€#'\""
            and not text[unit.end:unit.end + 1].isalnum()}


def hears(container, part):
    """Whether the words `part` occur, by spoken equivalence, as a run inside the words `container`."""
    x, y = equivalence.tokens(container), equivalence.tokens(part)
    if not x or not y or len(y) > len(x):
        return False
    return any(equivalence.same(x[n:n + len(y)], y) for n in range(len(x) - len(y) + 1))


def meets(a, b):
    """Overlap by at least one reference word; an insertion (no reference words) meets what touches its point."""
    if a["start"] == a["end"] or b["start"] == b["end"]:
        return a["start"] <= b["end"] and b["start"] <= a["end"]
    return a["start"] < b["end"] and b["start"] < a["end"]


def same_defect(first, second):
    """Whether a second-reading difference reports the same defect as a first-reading difference."""
    if first["kind"] == "missing" or second["kind"] == "missing":
        return (first["kind"] == second["kind"] == "missing"
                and second["start"] <= first["start"] < first["end"] <= second["end"])
    return meets(first, second) and hears(second["heard"], first["heard"])


def missing_spans(row, others):
    """Return exact corroborating intersections and uncovered half-open reference spans."""
    confirmed = []
    covered = set()
    for index, other in enumerate(others):
        if other["kind"] != "missing":
            continue
        start, end = max(row["start"], other["start"]), min(row["end"], other["end"])
        if start < end:
            confirmed.append({"reading_index": index, "start": start, "end": end})
            covered.update(range(start, end))
    uncovered = []
    for pos in range(row["start"], row["end"]):
        if pos not in covered:
            if uncovered and uncovered[-1]["end"] == pos:
                uncovered[-1]["end"] += 1
            else:
                uncovered.append({"start": pos, "end": pos + 1})
    return confirmed, uncovered


def classify(row, second, marks):
    """risk-v3's reason for one first-reading difference, corroborated only by the same defect."""
    if not any(same_defect(row, other) for other in second):
        return "readings-disagree"
    if row["kind"] == "missing" and set(range(row["start"], row["end"])) <= marks:
        return "reference-mark-missing"
    if row["kind"] == "extra":
        return "words-repeated" if row["repeat"] else "words-added"
    if row["kind"] == "substitution":
        if v1.ending_only(row["expected"], row["heard"]):
            return "word-ending"
        if not equivalence.common(row["expected"]):
            return "name-uncertain"
    return REASONS[row["kind"]]


def content_verdict(rules, expected, transcript, edges):
    """(disposition, reasons, evidence) for the words of one piece."""
    if not isinstance(edges, dict) or set(edges) != {"inside", "context_text", "corroborate"}:
        raise SynthesisError("risk-v3c verification needs the piece's context")
    result, first, aside = differences(expected, transcript)
    evidence = {"inside": edges["inside"], "normalization": equivalence.NAME, "corroboration": CORROBORATION,
                "reference_units": result["reference_units"], "heard_units": result["heard_units"],
                "differences": first, "set_aside": aside, "second": None}
    if not result["heard_units"]:
        return "reject", ["words-missing"], evidence
    long_runs = {("words-repeated" if row["repeat"] else REASONS[row["kind"]]) for row in first
                 if row["kind"] in ("missing", "extra") and row["words"] >= rules["max_run_words"]}
    if long_runs:
        return "reject", sorted(long_runs), evidence
    reading = edges["corroborate"]()
    if not isinstance(reading, dict) or not isinstance(reading.get("transcript"), str):
        raise SynthesisError("Corroboration returned no transcript")
    second, other, other_aside = differences(expected, reading["transcript"], edges["context_text"])
    evidence["second"] = {"transcript": reading["transcript"], "context": reading.get("context"),
                          "differences": other, "set_aside": other_aside}
    marks, reasons = printed_marks(expected), set()
    for row in first:
        row["corroborated_by"] = next((n for n, seen in enumerate(other) if same_defect(row, seen)), None)
        if row["kind"] == "missing":
            confirmed, uncovered = missing_spans(row, other)
            row["corroborated_spans"] = confirmed
            row["uncorroborated_spans"] = uncovered
            row_reasons = set()
            if confirmed:
                positions = {pos for span in confirmed for pos in range(span["start"], span["end"])}
                row_reasons.add("reference-mark-missing" if positions <= marks else "words-missing")
            if uncovered:
                row_reasons.add("readings-disagree")
            row["reasons"] = sorted(row_reasons)
            row["reason"] = "words-missing" if "words-missing" in row_reasons else (
                "readings-disagree" if uncovered else "reference-mark-missing")
            reasons.update(row_reasons)
        else:
            row["reason"] = classify(row, other, marks)
            reasons.add(row["reason"])
    for row in other:
        if row["kind"] == "missing":
            confirmed, uncovered = missing_spans(row, first)
            row["corroborated_spans"] = confirmed
            row["uncorroborated_spans"] = uncovered
            second_reasons = {v1.only_second({**row, **span}, result["reference_units"]) for span in uncovered}
            second_reasons.discard(None)
            row["reasons"] = sorted(second_reasons)
            row["reason"] = next(iter(row["reasons"]), None)
            reasons.update(second_reasons)
        elif not any(same_defect(seen, row) for seen in first):
            row["reason"] = v1.only_second(row, result["reference_units"])
            if row["reason"] is not None:
                reasons.add(row["reason"])
    if reasons & set(REJECTIONS):
        return "reject", sorted(reasons), evidence
    return ("review" if reasons else "accept"), sorted(reasons), evidence


def content_result(rules, content_class, source_text, transcript, checks, reasons, edges):
    """As narrator_verifier.content_result, under risk-v3c."""
    disposition = "reject"
    if not reasons:
        try:
            disposition, reasons, checks["content"] = content_verdict(rules, source_text, transcript, edges)
        except ValueError:
            reasons = ["unscorable"]
    return {"policy": NAME, "content_class": content_class, "check": "content", "transcript": transcript,
            "checks": checks, "passed": not reasons, "reasons": sorted(set(reasons)), "disposition": disposition}


def preliminary(policy, source_text, audio_s, token_limited, quiet):
    """risk-v3's checks before the words: token limit, duration ratio, the audio cap and silences."""
    rules = policy["verification"]
    reasons = []
    if token_limited:
        reasons.append("token-limit")
    ratio = duration_ratio(source_text, audio_s)
    if ratio < rules["min_duration_ratio"]:
        reasons.append("duration-short")
    if ratio > rules["max_duration_ratio"]:
        reasons.append("duration-long")
    if audio_s > policy["segmentation"]["max_audio_s"]:
        reasons.append("over-cap")
    if (quiet["leading_s"] > narrator_verifier.MAX_LEADING_SILENCE_S or quiet["internal_s"] > rules["max_silence_s"]
            or quiet["trailing_s"] > rules["max_silence_s"]):
        reasons.append("silence")
    return reasons, {"duration_ratio": ratio, "silence": quiet}


def verdict(policy, content_class, source_text, transcript, raw_wav, render, edges=None):
    """A full risk-v3c verdict for one piece, with the same inputs as narrator_verifier.verdict."""
    if policy["verification"].get("name") != NAME:
        raise SynthesisError("risk-v3c verdict needs a risk-v3c policy")
    quiet = narrator_verifier.silences(narrator_verifier.pcm(raw_wav))
    reasons, checks = preliminary(policy, source_text, render["audio_s"], render.get("token_limited"), quiet)
    return content_result(policy["verification"], content_class, source_text, transcript, checks, reasons, edges)


def derived_policy(policy):
    """A copy of a risk-v3 policy that verifies with risk-v3c. Not registered and not runnable as a job policy."""
    if policy.get("verification", {}).get("name") != "risk-v3":
        raise SynthesisError("risk-v3c derives only from a risk-v3 policy")
    derived = copy.deepcopy(policy)
    derived["verification"]["name"] = NAME
    return derived
