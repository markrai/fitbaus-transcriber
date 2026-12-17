import re
import unicodedata

from .narrator_planner import sentence_starts
from .narrator_qualification import sha
from .narrator_synthesis import MAX_SEGMENT_CHARS, SynthesisError


PRESENTATION = "pause-v1"
SPOKEN_PRESENTATION = "spoken-v1"
NOTES_PRESENTATION = "spoken-notes-v1"
SPOKEN_PRESENTATION_V2 = "spoken-v2"
NOTES_PRESENTATION_V2 = "spoken-notes-v2"
SPOKEN_PRESENTATION_V3 = "spoken-v3"
NOTES_PRESENTATION_V3 = "spoken-notes-v3"
SPOKEN_PRESENTATION_V4 = "spoken-v4"
NOTES_PRESENTATION_V4 = "spoken-notes-v4"
NOTES_PRESENTATIONS = (NOTES_PRESENTATION, NOTES_PRESENTATION_V2, NOTES_PRESENTATION_V3, NOTES_PRESENTATION_V4)
VERSIONS = {SPOKEN_PRESENTATION: 1, NOTES_PRESENTATION: 1, SPOKEN_PRESENTATION_V2: 2, NOTES_PRESENTATION_V2: 2,
            SPOKEN_PRESENTATION_V3: 3, NOTES_PRESENTATION_V3: 3,
            SPOKEN_PRESENTATION_V4: 4, NOTES_PRESENTATION_V4: 4}
SPOKEN_PRESENTATIONS = tuple(VERSIONS)
PRESENTATIONS = (PRESENTATION, *SPOKEN_PRESENTATIONS)
CLASSIFICATION = "structured-blocks-v1"
SEGMENTATION = "sentence-cap-v1"
SEGMENTATION_V2 = "sentence-cap-v2"
SEGMENTATIONS = (SEGMENTATION, SEGMENTATION_V2)
SENTENCE_BOUNDARY = re.compile(r"""(?:[.!?]["'”’)]*\s+|\n\s*\n\s*)""")
CLAUSE_BOUNDARY = re.compile(r"""(?:[,;:—–]["'”’)]*\s+|\n\s*)""")
WHITESPACE = re.compile(r"\s+")
LOCATOR = re.compile(r"(?:^\d{1,4}$)|(?:[,\s.]\s*\d{1,4}(?:\s*[-–—]\s*\d{1,4})?$)")
MIN_STRUCTURED_LINES = 6
MIN_LOCATORS = 2
SENTENCE_CHARS = 60
SENTENCE_WORDS = 8
MAX_PIECES = 32
MAX_LEVEL = 3


def present(span_text, presentation=PRESENTATION, *, note_omissions=None, section_start=False):
    version = VERSIONS.get(presentation, 1)
    if presentation in NOTES_PRESENTATIONS:
        if note_omissions is None:
            raise SynthesisError("Note presentation requires a sealed omission list")
        return present_notes(span_text, note_omissions, version, section_start)
    if note_omissions is not None:
        raise SynthesisError("Note omissions require the note-aware presentation")
    if presentation in SPOKEN_PRESENTATIONS:
        return present_spoken(span_text, version, section_start)
    if presentation != PRESENTATION:
        raise SynthesisError("Unknown presentation")
    stripped = span_text.strip()
    if not stripped:
        raise SynthesisError("Cannot present an empty piece")
    offset = len(span_text) - len(span_text.lstrip())
    edits, parts, last = [], [], 0
    for match in re.finditer(r"[ \t]*\n\s*", stripped):
        before = stripped[:match.start()].rstrip()
        replacement = " " if before and before[-1] in ".,;:!?" else ". "
        parts += [stripped[last:match.start()], replacement]
        edits.append({"source_start": offset + match.start(), "source_end": offset + match.end(),
                      "source": match.group(), "spoken": replacement})
        last = match.end()
    parts.append(stripped[last:])
    if stripped[-1] not in ".!?\"'”’)":
        parts.append(".")
        edits.append({"source_start": offset + len(stripped), "source_end": offset + len(stripped),
                      "source": "", "spoken": "."})
    spoken = "".join(parts)
    if re.sub(r"[\s.]", "", spoken) != re.sub(r"[\s.]", "", stripped):
        raise SynthesisError("Presentation changed source words")
    return spoken, edits


HISTORICAL_DATE = re.compile(r"(?<=\()([ \t]*)(r|ca|fl)\.(?=([ \t]+\d{3,4})(?![\d.,]))")
HISTORICAL_WORDS = {"r": "reigned", "ca": "circa", "fl": "flourished"}
CHAPTER_HEADING = re.compile(r"(?im)^(?P<heading>chapter)[ \t]*(?:[ \t]+|\n[ \t\n]*)(?P<number>[1-9]\d?|[IVXLCDM]+)(?=[ \t]*(?:$|[:.]))")
SMALL_NUMBERS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
                 "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
                 "seventeen", "eighteen", "nineteen")
TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
ROMAN_TOKENS = ((90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))


def chapter_number(value):
    if value.isdecimal():
        number = int(value)
    else:
        if value != value.upper():
            return None
        remainder, number = value, 0
        for amount, token in ROMAN_TOKENS:
            while remainder.startswith(token):
                remainder = remainder[len(token):]
                number += amount
        if remainder or not 1 <= number <= 99:
            return None
        canonical, remaining = "", number
        for amount, token in ROMAN_TOKENS:
            count, remaining = divmod(remaining, amount)
            canonical += token * count
        if canonical != value:
            return None
    if not 1 <= number <= 99:
        return None
    if number < 20:
        return SMALL_NUMBERS[number]
    tens, ones = divmod(number, 10)
    return TENS[tens] + ("-" + SMALL_NUMBERS[ones] if ones else "")


# spoken-v2. A date abbreviation inside parentheses, directly after the opening one or after a comma or semicolon.
PARENTHETICAL = re.compile(r"\([^()\n]{1,160}")
# Years below 100 count only as part of a range or with an era: "(r. 98–117 CE)", but not "(c. 12)".
DATE_ABBREVIATION = re.compile(r"(?:(?<=\()|(?<=[,;])|(?<=[–—-]))[ \t]*(?P<word>r|ca|c|fl|b|d)\.(?=[ \t]*(?:"
                               r"\d{3,4}(?!\d|[.,]\d)|\d{1,2}[ \t]?[–-][ \t]?\d{2,4}(?!\d|[.,]\d)"
                               r"|\d{1,2}[ \t]+(?:B\.?[ \t]?C|C\.?[ \t]?E|A\.?[ \t]?D)))")
DATE_WORDS = {**HISTORICAL_WORDS, "c": "circa", "b": "born", "d": "died"}
# Two numbers joined by a dash. "Chain" characters on either side mean a longer code ("978-0-14-044"), a decimal or
# a sign, none of which is a range.
NUMBER_RANGE = re.compile(r"(?<![\w.,/$£€+–—−-])(?:(?P<chapter>\d{1,3}):)?(?P<low>\d{1,4})(?P<dash>[ \t]?[-–—][ \t]?)"
                          r"(?P<high>\d{1,4})(?![\w/%°]|[.,:]\d|[ \t]?[–—−-][ \t]?\d)")
BEFORE_CHRIST = re.compile(r"[ \t]*B\.?[ \t]?C")
BARE_HEADING = re.compile(r"\s*(?P<number>[1-9]\d?|[IVXLC]+)(?P<stop>\.?)[ \t]*\n\s*(?=[^\s\d])")
MASK = "\ue000"


def is_range(match, text):
    """Whether two dashed numbers are the ends of a range, so that the dash is spoken "to"."""
    low, high, dash = match.group("low"), match.group("high"), match.group("dash").strip()
    if low[0] == "0" or high[0] == "0" and len(high) == len(low):
        return False
    shortened = len(high) < len(low) and len(low) >= 3 and int(high) > int(low[-len(high):])
    ascending = int(high) > int(low) or shortened
    if dash == "-":
        # A hyphen also writes scores, codes and compounds: only years and verses are ranges.
        years = len(low) >= 3 and len(high) == len(low) or len(low) == 4 and shortened
        return ascending and (years or match.group("chapter") is not None)
    return ascending or len(low) >= 2 and BEFORE_CHRIST.match(text, match.end()) is not None


def masked(text, notes):
    """The text with its sealed note markers blanked, so "1914–19183" is read as a range with a marker."""
    for row in notes or ():
        a, b = row["start"], row["end"]
        text = text[:a] + MASK * (b - a) + text[b:]
    return text


def spoken_rules_v2(text, section_start=False):
    """The spoken-v2 word changes: (protected start, protected end, start, end, spoken, rule), in order."""
    rows = []
    # The number is spoken as printed, without naming what it numbers: the plan records that a section starts here,
    # not whether it is a chapter, a part, a letter or a poem. The comma is the form Breeze drops least often.
    heading = BARE_HEADING.match(text) if section_start else None
    if heading is not None and chapter_number(heading.group("number")) is not None:
        # Protected up to the next paragraph, so the number is never narrated as a piece of its own.
        rows.append((0, heading.end() + 1, heading.start("number"), heading.end(),
                     chapter_number(heading.group("number")).capitalize() + ", ", "section-number"))
    for match in CHAPTER_HEADING.finditer(text):
        number = chapter_number(match.group("number"))
        if number is not None:
            rows.append((match.start(), match.end(), match.start(), match.end(),
                         match.group("heading") + " " + number, "chapter-number"))
    for group in PARENTHETICAL.finditer(text):
        for match in DATE_ABBREVIATION.finditer(text, group.start(), group.end()):
            end = re.compile(r"[ \t]*\d{1,4}").match(text, match.end()).end()
            glued = text[match.end()].isdigit()
            rows.append((group.start(), end, match.start("word"), match.end(),
                         DATE_WORDS[match.group("word")] + (" " if glued else ""), "historical-date"))
    for match in NUMBER_RANGE.finditer(text):
        if is_range(match, text):
            rows.append((match.start(), match.end(), match.start("dash"), match.end("dash"), " to ", "number-range"))
    return sorted(rows, key=lambda row: row[2:4])


# spoken-v3. Breeze documents "(laugh)", "(cough)", "(clears throat)" and "(sigh)" as vocal commands, so a short literary
# aside in round brackets can be taken for one and left unspoken. The brackets become punctuation; the words stay.
SHORT_ASIDE = re.compile(r"\((?P<before>\s*)(?P<content>[^()\n]{1,80}?)(?P<after>\s*)\)")
VOCAL_EVENT = re.compile(r"(?i:laugh(?:s|ed|ing|ter)?|cough(?:s|ed|ing)?|sigh(?:s|ed|ing)?"
                         r"|clear(?:s|ed|ing)?[ \t]+(?:(?:his|her|their|my|your|its|the)[ \t]+)?throat)[.!?…]*")
VOCAL_COMMAND = re.compile(r"\(\s*" + VOCAL_EVENT.pattern + r"\s*\)")
MAX_ASIDE_WORDS = 3
WORD_MARKS = "'’‘ʼ-‐‑"
QUOTES = "\"'“”‘’«»"


def is_short_aside(content):
    """One to three lower-case words. A single letter or numeral, "(a)" or "(iv)", numbers a list and is left alone."""
    words = content.split()
    if not 1 <= len(words) <= MAX_ASIDE_WORDS or content != content.lower():
        return False
    if len(words) == 1 and (sum(c.isalpha() for c in content) < 2 or chapter_number(content.upper()) is not None):
        return False
    return all(any(c.islower() for c in word)
               and all(c.isalpha() or c in WORD_MARKS or unicodedata.combining(c) for c in word) for word in words)


REFERENCE_ASIDE = re.compile(r"(?:[A-Z][^\W\d_]*(?:[ \t]+[^\W\d_]+){0,2}[ \t]+)?"
                             r"[1-9][0-9]{0,2}:[1-9][0-9]{0,2}(?:[ \t]*[-–—][ \t]*[1-9][0-9]{0,2})?")


def literary_parentheses(text, *, references=False):
    """The spoken-v3 edits: only brackets and the spaces beside them change, never a letter, digit or note marker."""
    rows = []
    for match in SHORT_ASIDE.finditer(text):
        raw = match.group("content")
        content = raw.replace(MASK, "").strip()
        event = VOCAL_EVENT.fullmatch(content) is not None
        head, tail = text[:match.start()].rstrip(MASK), text[match.end():].lstrip(MASK)
        reference = (references and MASK not in raw and REFERENCE_ASIDE.fullmatch(content) is not None
                     and head.rstrip()[-1:] != "(" and tail.lstrip()[:1] != ")")
        if not event and (not (is_short_aside(content) or reference) or head[-1:].isalnum() or tail[:1].isalnum()):
            continue
        # A quotation mark that touches the bracket opens a quotation; after a space it closes the one before.
        line = head.rstrip(" \t\u00a0")
        said = line.rstrip(QUOTES + ")]")
        opens = not line or line[-1] == "\n" or line == head and head[-1] in QUOTES or said[-1:] in (".", "!", "?", "…")
        start = match.start()
        adjacent = references and rows and rows[-1][1] == len(line) and rows[-1][4] in (",", ".")
        if adjacent:
            opening = " " if line == head else ""
        elif opens or line[-1] in ",;:—–-([":
            opening = ""
        else:
            opening = ", "
            while text[start - 1] in " \t\u00a0":
                start -= 1
        # A stop inside the bracket, "(Laughs.)", goes with it.
        stop = match.start("content") + len(raw.rstrip(".!?…"))
        stopped = stop < match.end("content")
        following = tail.lstrip(" \t\u00a0")
        last = not following.strip(QUOTES + " \t\u00a0\n")
        # At the end, a piece that stops on a bracket or a quotation mark gets no terminal pause of its own.
        if not stopped and content[-1] in ".!?…" or (text.rstrip()[-1] == MASK if last else following[0] in ".,;:!?…—–)]\n"):
            closing = ""
        elif last or (opens or stopped) and following.lstrip(QUOTES)[:1].isupper():
            closing = "."
        else:
            closing = ","
        if tail[:1].isalnum():
            closing = (closing or ",") + " "
        rule = "parenthesized-reference" if reference else "literary-parenthesis"
        rows += [(start, match.end(), start, match.end("before"), opening, rule),
                 (start, match.end(), stop if stopped else match.start("after"), match.end(), closing, rule)]
    return rows


def refuse_vocal_command(spoken):
    """The last check before rendering: no bracket that Breeze documents as a vocal command may reach it."""
    if VOCAL_COMMAND.search(spoken):
        raise SynthesisError("Spoken text still contains a bracketed vocal command")


def spoken_rules(text, version, section_start=False):
    rows = spoken_rules_v2(text, section_start)
    return rows if version == 2 else sorted(rows + literary_parentheses(text, references=version >= 4),
                                            key=lambda row: row[2:4])


def protected_spans(text, presentation=SPOKEN_PRESENTATION, notes=None, section_start=False):
    version = VERSIONS.get(presentation, 1)
    if version >= 2:
        return [(a, b) for a, b, *_ in spoken_rules(masked(text, notes), version, section_start)]
    spans = [(match.start() - 1, match.end(3)) for match in HISTORICAL_DATE.finditer(text)]
    spans.extend((match.start(), match.end()) for match in CHAPTER_HEADING.finditer(text)
                 if chapter_number(match.group("number")) is not None)
    return spans


def apply_spoken_edits(source, edits):
    parts, previous = [], 0
    for edit in edits:
        start, end = edit["source_start"], edit["source_end"]
        if not previous <= start <= end <= len(source) or source[start:end] != edit["source"]:
            raise SynthesisError("Invalid spoken-text transformation")
        parts.extend((source[previous:start], edit["spoken"]))
        previous = end
    parts.append(source[previous:])
    return "".join(parts)


def present_spoken(span_text, version=1, section_start=False, notes=None):
    stripped = span_text.strip()
    if not stripped:
        raise SynthesisError("Cannot present an empty piece")
    offset = len(span_text) - len(span_text.lstrip())
    end = offset + len(stripped)
    edits = []

    def add(start, stop, spoken, rule):
        edits.append({"source_start": start, "source_end": stop,
                      "source": span_text[start:stop], "spoken": spoken, "rule": rule})

    if offset:
        add(0, offset, "", "trim")
    if end < len(span_text):
        add(end, len(span_text), "", "trim")
    if version >= 2:
        for _, _, start, stop, spoken, rule in spoken_rules(masked(span_text, notes), version, section_start):
            add(start, stop, spoken, rule)
    else:
        for match in HISTORICAL_DATE.finditer(stripped):
            start = match.start(2)
            add(offset + start, offset + match.end(), HISTORICAL_WORDS[match.group(2)], "historical-date")
        for match in CHAPTER_HEADING.finditer(stripped):
            number = chapter_number(match.group("number"))
            if number is not None:
                add(offset + match.start(), offset + match.end(), match.group("heading") + " " + number,
                    "chapter-number")
    for match in re.finditer(r"[ \t]*\n\s*", stripped):
        start, stop = offset + match.start(), offset + match.end()
        if any(start < edit["source_end"] and stop > edit["source_start"] for edit in edits):
            continue
        before = stripped[:match.start()].rstrip()
        add(start, stop, " " if before and before[-1] in ".,;:!?" else ". ", "paragraph-pause")
    if stripped[-1] not in ".!?\"'”’)":
        add(end, end, ".", "terminal-pause")
    edits.sort(key=lambda edit: (edit["source_start"], edit["source_end"]))
    spoken = apply_spoken_edits(span_text, edits)
    if version >= 3 and notes is None:
        refuse_vocal_command(spoken)
    return spoken, edits


def local_notes(notes, start, end):
    result = []
    for row in notes:
        a, b = row["start"], row["end"]
        if a < end and b > start:
            if not start <= a < b <= end:
                raise SynthesisError("Piece splits a sealed note marker")
            result.append({**row, "start": a - start, "end": b - start})
    return result


def present_notes(source, notes, version=1, section_start=False):
    _, edits = present_spoken(source, version, section_start, notes)
    previous = 0
    for row in notes:
        a, b = row["start"], row["end"]
        if (type(a) is not int or type(b) is not int or not previous <= a < b <= len(source)
                or row["text"] != source[a:b]
                or not re.fullmatch(r"(?:[0-9]{1,4}|\[[0-9]{1,4}\])", row["text"])):
            raise SynthesisError("Invalid sealed note marker")
        if any(a < edit["source_end"] and b > edit["source_start"] for edit in edits):
            raise SynthesisError("Note marker overlaps a spoken-text transformation")
        replacement = ""
        if a and source[a - 1].isalnum() and b < len(source):
            if source[b].isalnum() or any(other["start"] == b for other in notes):
                replacement = " "
        edits.append({"source_start": a, "source_end": b, "source": row["text"], "spoken": replacement,
                      "rule": "selected-note-reference", "target": row["target"], "semantics": row["semantics"]})
        previous = b
    edits.sort(key=lambda edit: (edit["source_start"], edit["source_end"]))
    spoken = apply_spoken_edits(source, edits)
    if not any(c.isalnum() for c in spoken):
        raise SynthesisError("Note omission would leave no spoken words")
    if version >= 3:
        refuse_vocal_command(spoken)
    return spoken, edits


def present_piece(segment, span, presentation):
    start, end = span["start"], span["end"]
    notes = segment.get("note_omissions")
    if presentation in NOTES_PRESENTATIONS:
        if notes is None:
            raise SynthesisError("Note presentation requires a sealed omission list")
        notes = local_notes(notes, start, end)
    return present(segment["text"][start:end], presentation, note_omissions=notes,
                   section_start=start == 0 and opens_section(segment))


def opens_section(segment):
    """Whether a segment is the first of its section, as the sentence-aware planners record it."""
    return segment.get("start_boundary") == "section"


def presentation_evidence(source, spoken, edits, presentation):
    if presentation not in SPOKEN_PRESENTATIONS:
        raise SynthesisError("Spoken-text evidence requires the explicit presentation policy")
    if apply_spoken_edits(source, edits) != spoken:
        raise SynthesisError("Spoken text does not match the recorded edits")
    return {"policy": presentation, "source_sha256": sha(source.encode("utf-8")),
            "spoken_sha256": sha(spoken.encode("utf-8")), "spoken_text": spoken, "edits": edits}


def spoken_length(text):
    text = unicodedata.normalize("NFKC", text)
    return sum(c.isalpha() for c in text) + 4 * sum(c.isdigit() for c in text)


def estimated_seconds(text, letters_per_s):
    return spoken_length(text) / letters_per_s


def line_units(text):
    starts = [m.start() for m in re.finditer(r"[^\n]*\S[^\n]*", text)]
    if not starts:
        return []
    bounds = [0] + starts[1:] + [len(text)]
    return [(bounds[i], bounds[i + 1]) for i in range(len(starts))]


def line_kind(line):
    value = line.strip()
    words = len(value.split())
    if value.isdigit() or (LOCATOR.search(value) and len(value) < SENTENCE_CHARS):
        return "locator"
    if len(value) >= SENTENCE_CHARS or (value[-1:] in ".!?" and words >= SENTENCE_WORDS):
        return "sentence"
    return "short"


def regions(text):
    units = line_units(text)
    kinds = [line_kind(text[a:b]) for a, b in units]
    marked = ["prose"] * len(units)
    i = 0
    while i < len(units):
        if kinds[i] == "sentence":
            i += 1
            continue
        j = i
        while j < len(units) and kinds[j] != "sentence":
            j += 1
        if j - i >= MIN_STRUCTURED_LINES and kinds[i:j].count("locator") >= MIN_LOCATORS:
            marked[i:j] = ["structured"] * (j - i)
        i = j
    spans = []
    for (a, b), kind in zip(units, marked):
        if spans and spans[-1][2] == kind:
            spans[-1] = (spans[-1][0], b, kind)
        else:
            spans.append((a, b, kind))
    return spans


def entry_spans(text, start, end):
    units = [(a, b) for a, b in line_units(text[start:end])]
    entries, first = [], 0
    for position, (a, b) in enumerate(units):
        if line_kind(text[start + a:start + b]) == "locator":
            entries.append((first, position + 1))
            first = position + 1
    if first < len(units):
        if entries:
            entries[-1] = (entries[-1][0], len(units))
        else:
            entries.append((first, len(units)))
    return [(start + units[i][0], start + units[j - 1][1]) for i, j in entries]


def balanced(cuts, fits, size, minimum):
    best = {(0, 0): (0.0, None)}
    last = len(cuts) - 1
    for count in range(1, last + 1):
        for j in range(1, len(cuts)):
            for i in range(j):
                if (count - 1, i) in best and fits(cuts[i], cuts[j]):
                    cost = best[(count - 1, i)][0] + size(cuts[i], cuts[j]) ** 2
                    if (count, j) not in best or cost < best[(count, j)][0]:
                        best[(count, j)] = (cost, i)
        if count >= minimum and (count, last) in best:
            spans, j = [], last
            for k in range(count, 0, -1):
                i = best[(k, j)][1]
                spans.append((cuts[i], cuts[j]))
                j = i
            return list(reversed(spans))
    return None


def sentence_cuts(text, start, end, segmentation):
    """Sentence and paragraph starts inside text[start:end]: punctuation followed by whitespace for
    sentence-cap-v1, planner v2's sentence detector for sentence-cap-v2."""
    if segmentation == SEGMENTATION_V2:
        return [start + position for position in sentence_starts(text[start:end])]
    return [start + m.end() for m in SENTENCE_BOUNDARY.finditer(text[start:end])]


def capped(text, start, end, letters_per_s, cap, minimum=1, segmentation=SEGMENTATION,
           presentation=PRESENTATION, note_omissions=None, section_start=False):
    def rendered(a, b):
        source = text[a:b]
        if not source.strip() or presentation == PRESENTATION:
            return source
        try:
            notes = local_notes(note_omissions, a, b) if note_omissions is not None else None
            return present(source, presentation, note_omissions=notes, section_start=section_start and a == 0)[0]
        except SynthesisError:
            if presentation not in NOTES_PRESENTATIONS:
                raise
            return ""

    def fits(a, b):
        value = rendered(a, b)
        return (value.strip() and estimated_seconds(value, letters_per_s) <= cap
                and (presentation == PRESENTATION or len(value) <= MAX_SEGMENT_CHARS))

    def size(a, b):
        return estimated_seconds(rendered(a, b), letters_per_s)
    if minimum == 1 and fits(start, end):
        return [(start, end)]
    fallback = None
    protected = (protected_spans(text, presentation, note_omissions, section_start)
                 if presentation in SPOKEN_PRESENTATIONS else [])
    if note_omissions is not None:
        protected.extend((row["start"], row["end"]) for row in note_omissions)
    for pattern in ("sentences", CLAUSE_BOUNDARY, WHITESPACE):
        found = (sentence_cuts(text, start, end, segmentation) if pattern == "sentences"
                 else [start + m.end() for m in pattern.finditer(text[start:end])])
        cuts = sorted({start, end, *(cut for cut in found if start < cut < end
                                     and not any(a < cut < b for a, b in protected))})
        spans = balanced(cuts, fits, size, min(minimum, len(cuts) - 1))
        if spans is not None and len(spans) >= minimum:
            return spans
        fallback = fallback or spans
    if fallback is None:
        raise SynthesisError("A word is longer than the continuous generation cap")
    return fallback


def grouped(text, entries, group, letters_per_s, cap, presentation=PRESENTATION, note_omissions=None,
            section_start=False):
    spans, position = [], 0
    while position < len(entries):
        width = min(group, len(entries) - position)
        while width > 1 and estimated_seconds(
                text[entries[position][0]:entries[position + width - 1][1]], letters_per_s) > cap:
            width -= 1
        a, b = entries[position][0], entries[position + width - 1][1]
        spans.extend(capped(text, a, b, letters_per_s, cap, presentation=presentation,
                            note_omissions=note_omissions, section_start=section_start))
        position += width
    return spans


def layout(text, policy, level=0, *, note_omissions=None, section_start=False):
    segmentation = policy["segmentation"]
    presentation = policy["presentation"]["name"]
    if (presentation not in PRESENTATIONS or policy["classification"]["name"] != CLASSIFICATION
            or segmentation["name"] not in SEGMENTATIONS):
        raise SynthesisError("Unsupported presentation, classification or segmentation policy")
    if not isinstance(text, str) or not text.strip():
        raise SynthesisError("Expected a nonempty segment")
    if (presentation in NOTES_PRESENTATIONS) != (note_omissions is not None):
        raise SynthesisError("Note presentation and sealed omission list must agree")
    if type(level) is not int or not 0 <= level <= MAX_LEVEL:
        raise SynthesisError("Invalid re-layout level")
    cap = segmentation["max_audio_s"]
    pieces = []
    blocks = regions(text)
    for index, (start, end, kind) in enumerate(blocks):
        if index == 0:
            start = 0
        if index == len(blocks) - 1:
            end = len(text)
        if kind == "structured":
            spans = grouped(text, entry_spans(text, start, end), max(1, segmentation["structured_group"] - level),
                            segmentation["structured_letters_per_s"], cap, presentation, note_omissions,
                            section_start)
        else:
            spans = capped(text, start, end, segmentation["letters_per_s"], cap, level + 1, segmentation["name"],
                           presentation, note_omissions, section_start)
        pieces.extend((a, b, kind) for a, b in spans)
    if (not 1 <= len(pieces) <= MAX_PIECES or "".join(text[a:b] for a, b, _ in pieces) != text
            or any(not text[a:b].strip() for a, b, _ in pieces)):
        raise SynthesisError("Invalid lossless piece layout")
    if presentation in SPOKEN_PRESENTATIONS:
        protected = protected_spans(text, presentation, note_omissions, section_start)
        if note_omissions is not None:
            protected.extend((row["start"], row["end"]) for row in note_omissions)
        if any(a < cut < b for a, b in protected for cut, _, _ in pieces):
            raise SynthesisError("Piece layout would split a spoken-text transformation")
    segment = {"text": text}
    if note_omissions is not None:
        segment["note_omissions"] = note_omissions
    if section_start:
        segment["start_boundary"] = "section"
    return {"level": level, "pieces": [{"start": a, "end": b, "content_class": kind,
                                        "spoken_sha256": sha(present_piece(segment, {"start": a, "end": b},
                                                                             presentation)[0].encode("utf-8"))}
                                       for a, b, kind in pieces]}


def layout_segment(segment, policy, level=0):
    return layout(segment["text"], policy, level, note_omissions=segment.get("note_omissions"),
                  section_start=opens_section(segment))
