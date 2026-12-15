import re
import unicodedata

from .narrator_qualification import sha
from .narrator_synthesis import SynthesisError


PRESENTATION = "pause-v1"
CLASSIFICATION = "structured-blocks-v1"
SEGMENTATION = "sentence-cap-v1"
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
TIGHTEN = 0.85


def present(span_text, presentation=PRESENTATION):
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


def fewest_balanced(cuts, fits, size):
    best = {0: (0, 0.0, None)}
    for j in range(1, len(cuts)):
        for i in range(j):
            if i in best and fits(cuts[i], cuts[j]):
                count, cost, _ = best[i]
                candidate = (count + 1, cost + size(cuts[i], cuts[j]) ** 2, i)
                if j not in best or candidate[:2] < best[j][:2]:
                    best[j] = candidate
    last = len(cuts) - 1
    if last not in best:
        return None
    spans, j = [], last
    while j:
        i = best[j][2]
        spans.append((cuts[i], cuts[j]))
        j = i
    return list(reversed(spans))


def capped(text, start, end, letters_per_s, cap):
    def fits(a, b):
        return text[a:b].strip() and estimated_seconds(text[a:b], letters_per_s) <= cap

    def size(a, b):
        return estimated_seconds(text[a:b], letters_per_s)
    if estimated_seconds(text[start:end], letters_per_s) <= cap:
        return [(start, end)]
    for pattern in (SENTENCE_BOUNDARY, CLAUSE_BOUNDARY, WHITESPACE):
        cuts = sorted({start, end, *(start + m.end() for m in pattern.finditer(text[start:end])
                                    if 0 < m.end() < end - start)})
        spans = fewest_balanced(cuts, fits, size)
        if spans is not None:
            return spans
    raise SynthesisError("A word is longer than the continuous generation cap")


def grouped(text, entries, group, letters_per_s, cap):
    spans, position = [], 0
    while position < len(entries):
        width = min(group, len(entries) - position)
        while width > 1 and estimated_seconds(
                text[entries[position][0]:entries[position + width - 1][1]], letters_per_s) > cap:
            width -= 1
        a, b = entries[position][0], entries[position + width - 1][1]
        spans.extend(capped(text, a, b, letters_per_s, cap))
        position += width
    return spans


def layout(text, policy, level=0):
    segmentation = policy["segmentation"]
    if (policy["presentation"]["name"] != PRESENTATION or policy["classification"]["name"] != CLASSIFICATION
            or segmentation["name"] != SEGMENTATION):
        raise SynthesisError("Unsupported presentation, classification or segmentation policy")
    if not isinstance(text, str) or not text.strip():
        raise SynthesisError("Expected a nonempty segment")
    if type(level) is not int or not 0 <= level <= MAX_LEVEL:
        raise SynthesisError("Invalid re-layout level")
    cap = segmentation["max_audio_s"]
    scale = TIGHTEN ** level
    pieces = []
    blocks = regions(text)
    for index, (start, end, kind) in enumerate(blocks):
        if index == 0:
            start = 0
        if index == len(blocks) - 1:
            end = len(text)
        if kind == "structured":
            spans = grouped(text, entry_spans(text, start, end), segmentation["structured_group"],
                            segmentation["structured_letters_per_s"] * scale, cap)
        else:
            spans = capped(text, start, end, segmentation["letters_per_s"] * scale, cap)
        pieces.extend((a, b, kind) for a, b in spans)
    if (not 1 <= len(pieces) <= MAX_PIECES or "".join(text[a:b] for a, b, _ in pieces) != text
            or any(not text[a:b].strip() for a, b, _ in pieces)):
        raise SynthesisError("Invalid lossless piece layout")
    return {"level": level, "pieces": [{"start": a, "end": b, "content_class": kind,
                                        "spoken_sha256": sha(present(text[a:b])[0].encode("utf-8"))}
                                       for a, b, kind in pieces]}
