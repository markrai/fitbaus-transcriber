"""spoken-equivalence-v3: spoken-equivalence-v2 with two corrections for what a transcript cannot show.

- **Words that sound exactly the same.** A recogniser picks one spelling ("Inc" for "Ink"), and nothing in the audio
  says which is right. v2 excused a hand-written list silently. v3 uses reviewed pairs (narrator_homophones) and reports
  each one as a `homophone` edit. It applies only to a single word whose neighbours on both sides were heard as written,
  and to "a" plus a word ("a loan" for "alone"). Similar words, numbers, negations and words with two pronunciations
  stay ordinary differences.
- **Numbers a recogniser joins.** Where the source prints separate whole numbers ("328, 336"), a transcript may write one
  token ("328,336"). If the token splits into exactly the printed numbers, in order, the edit is `joined-number`.
  It is `certain` if the token cannot be one number. "328,336" and "62.68" can, so they are not.

The module reports. What each kind means for a piece is decided by the policy (narrator_content_v4).
spoken-equivalence-v2 and the policies that use it are unchanged.
"""
import re

from .narrator_equivalence import MAX_UNITS, Unit, align, joined, plain, repeats, resolve, stretches, tokens
from .narrator_homophones import ARTICLE_JOINS, PAIRS


NAME = "spoken-equivalence-v3"
WHOLE_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+|\d+")
VERSE = re.compile(r"\d{1,3}:\d{1,3}")
DIGITS = re.compile(r"\d+(?:[.,:]\d+)*")
ONE_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+|\d+\.\d+")
BETWEEN_NUMBERS = re.compile(r"[\s,;.:–—-]*")


def units(text):
    """The units of spoken-equivalence-v2 without its silent homophone groups."""
    return [Unit(u.text, [form for form in u.forms if form[:1] != "~"], u.kind, u.start, u.end) for u in tokens(text)]


def plain_word(text):
    return text.lower().replace("’", "'")


def spellings(word):
    return {word, word.replace("'", "")} if word.endswith(("'s", "s'")) else {word}


def homophone(expected, heard):
    """Whether two runs of words sound exactly the same: one word against one, or "a" and a word against one."""
    expected, heard = [plain_word(w) for w in expected], [plain_word(w) for w in heard]
    if len(expected) == len(heard) == 1:
        # A possessive sounds like the plural: "cock's" and "cox".
        return any("/".join(sorted((x, y))) in PAIRS for x in spellings(expected[0]) for y in spellings(heard[0]))
    long, short = (expected, heard) if len(expected) > len(heard) else (heard, expected)
    return len(short) == 1 and len(long) == 2 and long[0] == "a" and short[0] + "/" + long[1] in ARTICLE_JOINS


def printed_numbers(body, source, start, end):
    """The whole numbers the source prints separately at these units, or None if anything else stands there."""
    values = []
    for n in range(start, end):
        unit = body[n]
        if n > start and not BETWEEN_NUMBERS.fullmatch(source[body[n - 1].end:unit.start]):
            return None
        if WHOLE_NUMBER.fullmatch(unit.text):
            values.append(unit.text.replace(",", ""))
        elif VERSE.fullmatch(unit.text):
            values += unit.text.split(":")
        else:
            return None
    return values


def joined_number(body, source, start, end, heard):
    """None, or whether the heard tokens are certainly the printed numbers written as fewer tokens."""
    if not heard or not all(DIGITS.fullmatch(word) for word in heard):
        return None
    values = printed_numbers(body, source, start, end)
    if values is None or len(values) < 2 or len(heard) >= len(values):
        return None
    if [part for word in heard for part in re.split(r"[.,:]", word)] != values:
        return None
    return not any(ONE_NUMBER.fullmatch(word) for word in heard)


def clusters(edits):
    """Edits with no matching word between them, together."""
    out = []
    for row in edits:
        if out and row["start"] <= out[-1][-1]["end"]:
            out[-1].append(row)
        else:
            out.append([row])
    return out


def explained(group, body, source):
    """One edit that explains a whole cluster, or the cluster as it is."""
    start, end = group[0]["start"], max(row["end"] for row in group)
    heard = [word for row in group for word in row["heard"].split()]
    merged = {"start": start, "end": end, "words": max(end - start, len(heard)),
              "expected": " ".join(u.text for u in body[start:end]), "heard": " ".join(heard)}
    if not any(row["kind"] == "number" for row in group) and not any(u.kind == "number" for u in body[start:end]):
        if homophone([u.text for u in body[start:end]], heard):
            return [{"kind": "homophone", **merged}]
        return group
    certain = joined_number(body, source, start, end, heard)
    return group if certain is None else [{"kind": "joined-number", **merged, "certain": certain}]


def compare(expected, transcript, context=""):
    """Located edits, as in spoken-equivalence-v2, with the kinds `homophone` and `joined-number` added."""
    source = plain(expected)
    prefix, body = units(context) if context else [], units(expected)
    if all(u.silent for u in body):
        raise ValueError("Reference contains no scorable words")
    reference, heard, skip = prefix + body, units(transcript), len(prefix)
    if max(len(reference), len(heard)) > MAX_UNITS:
        raise ValueError("Transcript exceeds bounded word alignment")
    found = []
    for start, rows in stretches(align(reference, heard), reference, heard):
        found += resolve(reference, heard, rows, start)
    edits = []
    for row in joined(found):
        if row["start"] < skip or skip and row["kind"] == "extra" and row["start"] == skip:
            if row["end"] <= skip:
                continue
            row["expected"] = " ".join(u.text for u in body[:row["end"] - skip])
            row["start"] = skip
        row.update(start=row["start"] - skip, end=row["end"] - skip)
        edits.append(row)
    out = []
    for group in clusters(edits):
        for row in explained(group, body, source):
            row["repeat"] = row["kind"] == "extra" and repeats(body, row)
            row["where"] = "opening" if row["start"] == 0 else "closing" if row["end"] >= len(body) else "interior"
            out.append(row)
    return {"normalization": NAME, "reference_units": len(body), "heard_units": len(heard), "edits": out}
