"""risk-v4: risk-v3 with a stricter idea of confirmation, and with spoken-equivalence-v3.

What changes against risk-v3 (narrator_content):

- **Confirmation means the same defect.** risk-v3 took a difference as confirmed when the second reading had any difference
  beside it, so "these" for "this" confirmed "men" for "man". Now both readings must differ at the same printed words, or
  hear extra words at the same point. Where the two alignments put one fault on neighbouring words, the heard words must
  agree. Anything else goes to review as `readings-disagree`; it is never accepted.
- **Exact homophones** are recorded and set aside, because no transcript can tell them apart.
- **Joined numbers** are set aside if the token can only be the printed numbers, or if the other reading heard them
  as printed. If both readings write one token that could be a single number, the piece goes to review as
  `number-format-uncertain`: "328,336" may have been read as 328 thousand.

Everything else is as in risk-v3: each difference counts wherever it is, the second reading never clears a word of the
first, a run of at least `max_run_words` rejects alone, and a first or last word missing only with context rejects.
"""
from .narrator_content import REASONS, REJECTIONS, REVIEWS, STOCK_PHRASES, ending_only, only_second, printed_marks
from .narrator_equivalence import common
from .narrator_equivalence_v3 import NAME as EQUIVALENCE
from .narrator_equivalence_v3 import compare
from .narrator_synthesis import SynthesisError


REVIEWS = (*REVIEWS, "number-format-uncertain")
NEUTRAL = ("variant", "homophone")


def differences(expected, transcript, context=""):
    """The edits that could be defects, numbers only written differently, and those that are no evidence."""
    found, formats, aside = [], [], []
    result = compare(expected, transcript, context)
    for row in result["edits"]:
        stock = (row["kind"] == "extra" and row["start"] == result["reference_units"]
                 and "".join(c for c in row["heard"].lower() if c.isalpha()) in STOCK_PHRASES)
        if row["kind"] in NEUTRAL or stock or row["kind"] == "joined-number" and row["certain"]:
            aside.append(row)
        else:
            (formats if row["kind"] == "joined-number" else found).append(row)
    return result, found, formats, aside


def heard_words(row):
    return {"".join(c for c in word.lower() if c.isalnum()) for word in row["heard"].split()} - {""}


def same_place(a, b):
    """Whether two differences concern the same printed words, or extra words at the same point."""
    if a["start"] == a["end"] or b["start"] == b["end"]:
        return a["start"] == b["start"] and a["end"] == b["end"]
    return a["start"] < b["end"] and b["start"] < a["end"]


def confirms(a, b):
    """Whether the second reading's difference `b` shows the same defect as the first reading's `a`."""
    if same_place(a, b):
        return True
    touching = a["start"] <= b["end"] and b["start"] <= a["end"]
    if a.get("repeat") and b.get("repeat"):
        # A repeated phrase can be placed before or after its twin.
        touching = abs(a["start"] - b["start"]) <= max(a["words"], b["words"])
    extra = a["start"] == a["end"] or b["start"] == b["end"]
    return touching and extra and bool(heard_words(a) & heard_words(b))


def classify(row, second, marks):
    """The reason for one difference of the first reading, given the differences of the second."""
    if not any(confirms(row, other) for other in second):
        return "readings-disagree"
    if row["kind"] == "missing" and set(range(row["start"], row["end"])) <= marks:
        return "reference-mark-missing"
    if row["kind"] == "extra":
        return "words-repeated" if row["repeat"] else "words-added"
    if row["kind"] == "substitution":
        if ending_only(row["expected"], row["heard"]):
            return "word-ending"
        if not common(row["expected"]):
            return "name-uncertain"
    return REASONS[row["kind"]]


def content_verdict(rules, expected, transcript, edges):
    """(disposition, reasons, evidence) for the words of one piece."""
    if not isinstance(edges, dict) or set(edges) != {"inside", "context_text", "corroborate"}:
        raise SynthesisError("risk-v4 verification needs the piece's context")
    result, first, formats, aside = differences(expected, transcript)
    evidence = {"inside": edges["inside"], "normalization": EQUIVALENCE, "reference_units": result["reference_units"],
                "heard_units": result["heard_units"], "differences": first, "number_formats": formats,
                "set_aside": aside, "second": None}
    if not result["heard_units"]:
        return "reject", ["words-missing"], evidence
    long_runs = {("words-repeated" if row["repeat"] else REASONS[row["kind"]]) for row in first
                 if row["kind"] in ("missing", "extra") and row["words"] >= rules["max_run_words"]}
    if long_runs:
        return "reject", sorted(long_runs), evidence
    reading = edges["corroborate"]()
    if not isinstance(reading, dict) or not isinstance(reading.get("transcript"), str):
        raise SynthesisError("Corroboration returned no transcript")
    second, other, other_formats, other_aside = differences(expected, reading["transcript"], edges["context_text"])
    evidence["second"] = {"transcript": reading["transcript"], "context": reading.get("context"), "differences": other,
                          "number_formats": other_formats, "set_aside": other_aside}
    marks, reasons = printed_marks(expected), set()
    for row in first:
        row["reason"] = classify(row, other, marks)
        reasons.add(row["reason"])
    for row in formats:
        settled = not any(same_place(row, seen) for seen in other + other_formats)
        row["reason"] = None if settled else "number-format-uncertain"
        if not settled:
            reasons.add(row["reason"])
    for row in other:
        if any(confirms(seen, row) for seen in first):
            continue
        row["reason"] = only_second(row, result["reference_units"])
        if row["reason"] is not None:
            reasons.add(row["reason"])
    if reasons & set(REJECTIONS):
        return "reject", sorted(reasons), evidence
    return ("review" if reasons else "accept"), sorted(reasons), evidence
