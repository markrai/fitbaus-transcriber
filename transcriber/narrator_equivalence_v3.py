"""spoken-equivalence-v3: spoken-equivalence-v2 plus five closed, context-aware rules for spellings that a
recogniser cannot hear.

Phase FR.3A found that most passages held for review in the first full BF16 book differed from the text only in how
the recogniser spelled a word that was said correctly. v3 gives such spellings one spoken form. Each rule is a
property of English orthography, not a list of words from one book, and each fires only in the context where the
two spellings stand for the same word:

1. Interjection O: a standalone "O" or "o" (not an initial, not part of a name such as O'Brien) is the
   interjection "oh". Recognisers write the vocative "O" and "oh" interchangeably.
2. Assent ay: "ay" followed by punctuation, the end of the text or another "ay" is the archaic spelling of "aye".
   "I", although it sounds the same, is another word and stays a difference.
3. Archaic ordinals: "2d", "3d", "22d" are the old spellings of "2nd", "3rd", "22nd". Only in explicit date constructions,
   because "2d" is also twopence. Ambiguous contexts remain differences.
4. Spelling variants: doubled "l" before "-ity" and "-ize" ("tranquillity"), the verbs that drop a final "l" in
   British spelling ("fulfil", "instil"), and archaic spellings with an unchanged pronunciation ("nought"/"naught",
   "shew"/"show", "gaol"/"jail"). These extend spoken-equivalence-v2's British and American rules.
5. Inflected homophones: the "-s" forms of a v2 homophone group ("airs" and "heirs") share a form when every member's
   "-s" form is an English word in the lexicon. Groups with an irregular or non-existent "-s" form get nothing.

What v3 does not do, on purpose: no similarity threshold, no phonetic key, no new homophone groups. Words that
differ in a sound, even slightly ("residence" and "residents", "fishermen" and "fisherman", "assistants" and
"assistance", "allusion" and "illusion", "pause" and "pours"), remain differences, and so do numbers heard for words
("two" for "too"). Word rules add spoken forms, but ordinal token grouping and changed alignment can change reported differences.

spoken-equivalence-v2 and every policy that names it are unchanged: this module reuses v2's tokenizer, alignment and
edit resolution and changes only the forms of the units it produces.
"""
import re

from . import narrator_equivalence as v2
from .narrator_lexicon import COMMON


NAME = "spoken-equivalence-v3"
BASE = v2.NAME

INTERJECTION_O = "oh"
ASSENT = "aye"
FOLLOWING_PUNCTUATION = set(",.;:!?—–-)]\"'")
ORDINAL_SUFFIX = {"2": "nd", "3": "rd"}
SPELLINGS = [(re.compile(pattern), replacement) for pattern, replacement in (
    (r"(?<=[a-z][aeiou])ll(ity|ities|ize[ds]?|izing|izer|izers|ise[ds]?|ising)$", r"l\1"),
    (r"^(fulfil|instil|distil|enrol|enthral)l$", r"\1"),
)]
ARCHAIC = {"nought": "naught", "noughts": "naughts", "shew": "show", "shews": "shows", "shewn": "shown",
           "shewed": "showed", "shewing": "showing", "gaol": "jail", "gaols": "jails", "gaoler": "jailer",
           "gaolers": "jailers", "despatch": "dispatch", "despatched": "dispatched", "despatches": "dispatches"}


def homophone_members():
    members = {}
    for word, groups in v2.SAME_SOUND.items():
        for group in groups:
            members.setdefault(group, set()).add(word)
    return members


MEMBERS = homophone_members()
INFLECTED = {group for group, words in MEMBERS.items() if all(word + "s" in COMMON for word in words)}


def spelling(bare):
    """v3's one spelling for a lower-case word without apostrophes, after v2's British and American rules."""
    word = ARCHAIC.get(bare, bare)
    word = v2.orthography(word)
    for pattern, replacement in SPELLINGS:
        word = pattern.sub(replacement, word)
    return word


def following(text, unit):
    """The first non-space character after a unit, or "" at the end of the text."""
    rest = text[unit.end:].lstrip()
    return rest[:1]


def inflected_homophones(bare):
    if len(bare) < 4 or not bare.endswith("s") or bare.endswith("ss"):
        return set()
    return {group + "+s" for group in v2.SAME_SOUND.get(bare[:-1], ()) if group in INFLECTED}


def word_forms(unit, after, text):
    """Spoken forms that v3 adds to one word unit of v2."""
    lowered = unit.text.lower()
    bare = lowered.replace("'", "")
    added = set()
    if bare != spelling(bare):
        added.add(spelling(bare))
    added |= inflected_homophones(bare)
    nxt = following(text, unit)
    if lowered == "o" and nxt not in (".", "'"):
        added.add(INTERJECTION_O)
    if lowered == "ay" and (nxt == "" or nxt in FOLLOWING_PUNCTUATION
                            or after is not None and after.text.lower() == "ay"):
        added.add(ASSENT)
    return added


def is_month(unit):
    return (unit is not None and unit.text[:1].isupper()
            and (unit.text.lower().rstrip(".") in v2.MONTHS or unit.text.lower() in v2.MONTH_NAMES))


def archaic_ordinal(units, n, text):
    """Whether units[n] (digits) and units[n + 1] ("d") together write an ordinal such as "2d"."""
    number, letter = units[n], units[n + 1] if n + 1 < len(units) else None
    digits = number.text
    if (letter is None or letter.text.lower() != "d" or number.end != letter.start or not digits.isdigit()
            or digits[-1] not in ORDINAL_SUFFIX or digits[-2:] in ("12", "13")):
        return False
    if len(digits) > 2 or not 1 <= int(digits) <= 31 or digits.startswith("0"):
        return False
    before = units[n - 1] if n else None
    after = units[n + 2] if n + 2 < len(units) else None
    month = units[n + 3] if n + 3 < len(units) else None
    if is_month(before):
        gap = text[before.end:number.start]
        if gap.isspace() or (before.text.lower() in v2.MONTHS and re.fullmatch(r"\.\s+", gap)):
            return True
    return (after is not None and after.text.lower() == "of" and is_month(month)
            and text[letter.end:after.start].isspace() and text[after.end:month.start].isspace())


def tokens(text):
    """v2's spoken units of a text, with v3's added forms and archaic ordinals joined into one unit."""
    plain = v2.plain(text)
    units = v2.tokens(text)
    out, n = [], 0
    while n < len(units):
        unit = units[n]
        if unit.kind == "number" and archaic_ordinal(units, n, plain):
            letter = units[n + 1]
            forms = {"".join(v2.ordinal(v2.cardinal(int(unit.text))))}
            out.append(v2.Unit(plain[unit.start:letter.end], forms, "number", unit.start, letter.end))
            n += 2
            continue
        if unit.kind == "word":
            after = units[n + 1] if n + 1 < len(units) else None
            added = word_forms(unit, after, plain)
            if added:
                unit = v2.Unit(unit.text, unit.forms | added, unit.kind, unit.start, unit.end)
        out.append(unit)
        n += 1
    return out


def same(reference, heard):
    return v2.same(reference, heard)


def repeats(body, row):
    added, at = tokens(row["heard"]), row["start"]
    n = len(added)
    return bool(n) and any(len(near) == n and v2.same(near, added) for near in (body[max(0, at - n):at], body[at:at + n]))


def compare(expected, transcript, context=""):
    """As spoken-equivalence-v2's compare, with v3's units. Positions count units of `expected`, in v3's units."""
    prefix, body = tokens(context) if context else [], tokens(expected)
    if all(u.silent for u in body):
        raise ValueError("Reference contains no scorable words")
    reference, heard, skip = prefix + body, tokens(transcript), len(prefix)
    found = []
    for start, rows in v2.stretches(v2.align(reference, heard), reference, heard):
        found += v2.resolve(reference, heard, rows, start)
    edits = []
    for row in v2.joined(found):
        if row["start"] < skip or skip and row["kind"] == "extra" and row["start"] == skip:
            if row["end"] <= skip:
                continue
            row["expected"] = " ".join(u.text for u in body[:row["end"] - skip])
            row["start"] = skip
        row.update(start=row["start"] - skip, end=row["end"] - skip)
        row["repeat"] = row["kind"] == "extra" and repeats(body, row)
        row["where"] = "opening" if row["start"] == 0 else "closing" if row["end"] >= len(body) else "interior"
        edits.append(row)
    return {"normalization": NAME, "reference_units": len(body), "heard_units": len(heard), "edits": edits}


common = v2.common
plain = v2.plain
