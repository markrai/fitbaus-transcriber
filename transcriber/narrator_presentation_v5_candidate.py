"""Unregistered spoken-v5 candidate and risk preflight. Never invoked by production jobs."""
import re

from . import narrator_equivalence as equivalence
from . import narrator_presentation as baseline
from .narrator_linguistic_resources import Catalog

NAME = "spoken-v5-candidate-v1"
HONORIFICS = ("Mr.", "Mrs.", "Dr.", "Capt.")
INCOMPLETE_YEAR = re.compile(r"(?<!\w)\d{2,3}[—–](?!\d)")
AMBIGUOUS_M = re.compile(r"(?<!\w)M\.\s+[A-Z][^\W\d_]+")
BRACKET = re.compile(r"\[[^\[\]\n]*\]")
ARCHAIC = re.compile(r"(?<!\w)\d{1,2}d(?!\w)", re.IGNORECASE)


def resources(catalog):
    months = {row[0] for row in catalog.nemo_rows("date/month_name.tsv")}
    abbreviations = {row[0]: row[1] for row in catalog.nemo_rows("date/month_abbr.tsv")}
    titles = {}
    for row in catalog.nemo_rows("whitelist/tts.tsv"):
        if len(row) == 2 and row[0] in HONORIFICS:
            titles.setdefault(row[0], set()).add(row[1])
    return months, abbreviations, {k: next(iter(v)) for k, v in titles.items() if len(v) == 1}


def propose(source, catalog=None, *, section_start=False):
    """Return exact source-coordinate edits and protected spans; no source mutation."""
    catalog = Catalog() if catalog is None else catalog
    months, abbreviations, titles = resources(catalog)
    month_names = "|".join(re.escape(x.title()) for x in sorted(months, key=lambda x: (-len(x), x)))
    short_names = "|".join(re.escape(x.title()) for x in sorted(abbreviations, key=lambda x: (-len(x), x)))
    month = rf"(?:{month_names}|(?:{short_names})\.?)"
    day = r"(?P<day>(?:[1-9]|[12][0-9]|3[01]))(?P<suffix>st|nd|rd|th|d)"
    patterns = (rf"(?<!\w){month}[ \t]+{day}(?!\w)", rf"(?<!\w){day}[ \t]+of[ \t]+{month}(?!\w)")
    _, edits = baseline.present(source, baseline.SPOKEN_PRESENTATION_V4, section_start=section_start)
    edits = list(edits)
    protected = baseline.protected_spans(source, baseline.SPOKEN_PRESENTATION_V4, section_start=section_start)
    risks = []

    def risk(start, end, kind):
        risks.append({"source_start": start, "source_end": end, "source": source[start:end], "kind": kind})

    def add(start, end, replacement, rule, pstart, pend, upstream=None):
        if any(start < e["source_end"] and end > e["source_start"] for e in edits):
            risk(start, end, "overlapping-transform")
            return False
        edits.append({"source_start": start, "source_end": end, "source": source[start:end],
                      "spoken": replacement, "rule": rule, "resource": upstream})
        protected.append((pstart, pend))
        return True

    normalized = set()
    for pattern in patterns:
        for match in re.finditer(pattern, source):
            value = int(match["day"])
            suffix = match["suffix"]
            standard = "th" if 11 <= value % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")
            if suffix != standard and not (suffix == "d" and standard in ("nd", "rd")):
                risk(match.start(), match.end(), "invalid-ordinal")
                continue
            start, end = match.start("day"), match.end("suffix")
            if (start, end) in normalized:
                continue
            spoken = " ".join(equivalence.ordinal(equivalence.cardinal(value)))
            if add(start, end, spoken, "explicit-date-ordinal", match.start(), match.end(),
                   "nemo/date/month_name.tsv"):
                normalized.add((start, end))

    for title, replacement in sorted(titles.items()):
        for match in re.finditer(r"(?<!\w)" + re.escape(title) + r"(?=[ \t]+[A-Z][^\W\d_]+)", source):
            name = re.match(r"[ \t]+[A-Z][^\W\d_]+", source[match.end():])
            add(match.start(), match.end(), replacement.capitalize(), "title-before-name",
                match.start(), match.end() + name.end(), "nemo/whitelist/tts.tsv")

    for match in BRACKET.finditer(source):
        inner = match.group()[1:-1]
        words = inner.split()
        if (not 2 <= len(words) <= 12 or not all(any(c.isalpha() for c in w) for w in words)
                or not all(c.isalpha() or c.isspace() or c in "'’-,.!?" for c in inner)
                or source[match.start()-1:match.start()].isalnum()
                or source[match.end():match.end()+1].isalnum()
                or any(match.start() < e["source_end"] and match.end() > e["source_start"] for e in edits)):
            risk(match.start(), match.end(), "ambiguous-bracket")
            continue
        before = source[:match.start()].rstrip()
        after = source[match.end():].lstrip()
        opening = "" if not before or before[-1] in ".!?;:,(" else ", "
        closing = "" if not after or after[0] in ".,;:!?)]" or inner.rstrip()[-1:] in ".!?" else ","
        add(match.start(), match.start()+1, opening, "literary-square-bracket", match.start(), match.end())
        add(match.end()-1, match.end(), closing, "literary-square-bracket", match.start(), match.end())

    for pattern, kind in ((INCOMPLETE_YEAR, "incomplete-year"), (AMBIGUOUS_M, "ambiguous-honorific"),
                          (ARCHAIC, "ambiguous-archaic-number")):
        for match in pattern.finditer(source):
            if kind == "ambiguous-archaic-number" and (match.start(), match.end()) in normalized:
                continue
            risk(match.start(), match.end(), kind)
    for match in re.finditer(r"(?im)^.*(?:project gutenberg|end of the project gutenberg).*$", source):
        risk(match.start(), match.end(), "possible-publisher-boilerplate")

    edits.sort(key=lambda e: (e["source_start"], e["source_end"]))
    spoken = baseline.apply_spoken_edits(source, edits)
    baseline.refuse_vocal_command(spoken)
    return {"identity": NAME, "spoken": spoken, "edits": edits,
            "protected_spans": sorted(set(protected)),
            "risks": sorted(risks, key=lambda r: (r["source_start"], r["source_end"], r["kind"]))}
