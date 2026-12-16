"""risk-v3: whether everything in a piece was said, judged from the verifier's transcript.

risk-v1 and risk-v2 accept one- and two-word omissions and wrong numbers inside a passage, although the transcript
shows them. risk-v3 looks at every difference that spoken-equivalence-v2 reports, wherever it is:

- accept: no difference, or only differences that are no evidence of a defect (see below);
- reject: a difference that changes what was said and that a second reading of the same audio confirms. The piece is
  regenerated within the policy's existing retry bound and goes to review when that is used up;
- review: a difference that the same recogniser cannot settle. The two readings
  disagree, the word is a name the recogniser may not know, only a word ending differs, or a reference mark printed
  against a word was not spoken. Nothing is regenerated and nothing is accepted.

The second reading is the corroboration probe of risk-v2: the piece after the preceding accepted audio (or silence)
and before silence. Every piece gets one, because at the start of a clip the recogniser tends to supply a first word
that was never spoken; with audio before it, it does not. So a first or last word missing only from the second
reading rejects, and a repetition heard only there goes to review. Other differences that only the second reading
shows are recorded and decide nothing. A run of at least `max_run_words` missing or added words in the first reading
rejects without a second, as in risk-v1.

No evidence of a defect: spelling variants of names and rare terms, and stock phrases the recogniser adds after the
last word ("Thank you."). Both are recorded with the verdict. The second reading never clears a difference of the first:
in owner listening (Phase 5D clip 6) a spoken "Sotu" was real, and the second reading had left it out.

Pure functions. Thresholds come from the policy.
"""
from .narrator_equivalence import NAME as EQUIVALENCE
from .narrator_equivalence import common, compare, plain, tokens
from .narrator_synthesis import SynthesisError


STOCK_PHRASES = {"you", "thankyou", "thankyouthankyou", "thankyouverymuch", "thankyouforwatching",
                 "thanksforwatching", "thankyouforlistening", "bye", "byebye"}
WORD_ENDINGS = ("s", "es", "d", "ed", "ing", "ly")
REASONS = {"missing": "words-missing", "number": "number-wrong", "extra": "words-added", "substitution": "word-wrong"}
REJECTIONS = (*REASONS.values(), "words-repeated")
REVIEWS = ("readings-disagree", "name-uncertain", "word-ending", "reference-mark-missing")


def differences(expected, transcript, context=""):
    """The edits that could be defects, and those set aside as spelling variants or recogniser artefacts."""
    found, aside = [], []
    result = compare(expected, transcript, context)
    for row in result["edits"]:
        stock = (row["kind"] == "extra" and row["start"] == result["reference_units"]
                 and "".join(c for c in row["heard"].lower() if c.isalpha()) in STOCK_PHRASES)
        (aside if row["kind"] == "variant" or stock else found).append(row)
    return result, found, aside


def near(a, b):
    return a["start"] <= b["end"] and b["start"] <= a["end"]


def ending_only(a, b):
    """Whether two words differ only in an inflectional ending, which speech often hides ("claim the", "claimed the")."""
    a, b = sorted((a.lower().replace("'", ""), b.lower().replace("'", "")), key=len)
    return len(a) >= 3 and any(b in (a + end, a[:-1] + end if a[-1] == "e" else None) for end in WORD_ENDINGS)


def printed_marks(expected):
    """Positions of bare numbers printed directly against the preceding word or its closing punctuation, as a note
    reference is. A number that belongs to the sentence stands after a space."""
    text = plain(expected)
    return {n for n, unit in enumerate(tokens(expected)) if unit.kind == "number" and unit.text.isdigit()
            and unit.start and not text[unit.start - 1].isspace() and text[unit.start - 1] not in "([{-–—−/:$£€#'\""
            and not text[unit.end:unit.end + 1].isalnum()}


def classify(row, second, marks):
    """The reason for one difference of the first reading, given the differences of the second."""
    if not any(near(row, other) for other in second):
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


def only_second(row, units):
    """The reason for a difference that only the second reading shows, or None if it decides nothing."""
    if row["kind"] == "missing" and (row["start"] == 0 or row["end"] == units):
        return "words-missing"
    return "readings-disagree" if row["repeat"] else None


def content_verdict(rules, expected, transcript, edges):
    """(disposition, reasons, evidence) for the words of one piece."""
    if not isinstance(edges, dict) or set(edges) != {"inside", "context_text", "corroborate"}:
        raise SynthesisError("risk-v3 verification needs the piece's context")
    result, first, aside = differences(expected, transcript)
    evidence = {"inside": edges["inside"], "normalization": EQUIVALENCE, "reference_units": result["reference_units"],
                "heard_units": result["heard_units"], "differences": first, "set_aside": aside, "second": None}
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
        row["reason"] = classify(row, other, marks)
        reasons.add(row["reason"])
    for row in other:
        if any(near(row, seen) for seen in first):
            continue
        row["reason"] = only_second(row, result["reference_units"])
        if row["reason"] is not None:
            reasons.add(row["reason"])
    if reasons & set(REJECTIONS):
        return "reject", sorted(reasons), evidence
    return ("review" if reasons else "accept"), sorted(reasons), evidence
