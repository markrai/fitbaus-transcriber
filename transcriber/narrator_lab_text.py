import re
import unicodedata

from .narrator_fidelity import align_words, normalized_words
from .narrator_qualification import sha
from .narrator_segmentation import catalogue_spans
from .narrator_synthesis import SynthesisError

SEGMENTATIONS = ("whole", "balanced", "entries", "auto")
PRESENTATIONS = ("raw", "pause-v1")
EQUIVALENCE = "spoken-equivalence-v1"
SENTENCE_BOUNDARY = r"""(?:[.!?]["'”’)]*\s+|\n\s*\n\s*)"""
MAX_PIECES = 64

ONES = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen".split())}
TENS = {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
SPELLING = {"thee": "the", "oh": "0"}


def boundary_candidates(text, mode):
    if mode == "entries":
        return [end for _, end in catalogue_spans(text)[:-1]]
    return sorted({m.end() for m in re.finditer(SENTENCE_BOUNDARY, text) if 0 < m.end() < len(text)})


def balanced_spans(text, limit, mode="sentence"):
    if limit <= 0:
        raise SynthesisError("Invalid piece limit")
    cuts = [0, *boundary_candidates(text, mode), len(text)]
    fewest = {0: 0}
    for j in range(1, len(cuts)):
        options = [fewest[i] + 1 for i in range(j) if i in fewest and cuts[j] - cuts[i] <= limit]
        if options:
            fewest[j] = min(options)
    last = len(cuts) - 1
    if last not in fewest:
        raise SynthesisError("No lossless boundary layout fits the piece limit")
    count = fewest[last]
    target = len(text) / count
    layout = {(0, 0): (0.0, None)}
    for k in range(1, count + 1):
        for j in range(1, len(cuts)):
            for i in range(j):
                if (k - 1, i) in layout and cuts[j] - cuts[i] <= limit:
                    cost = layout[(k - 1, i)][0] + (cuts[j] - cuts[i] - target) ** 2
                    if (k, j) not in layout or cost < layout[(k, j)][0]:
                        layout[(k, j)] = (cost, i)
    spans, k, j = [], count, last
    while k:
        i = layout[(k, j)][1]
        spans.append((cuts[i], cuts[j]))
        k, j = k - 1, i
    return list(reversed(spans))


def grouped_entries(text, group):
    entries = catalogue_spans(text)
    if group <= 0:
        raise SynthesisError("Invalid entry group")
    count = -(-len(entries) // group)
    size, extra = divmod(len(entries), count)
    spans, position = [], 0
    for i in range(count):
        width = size + (i < extra)
        spans.append((entries[position][0], entries[position + width - 1][1]))
        position += width
    return spans


def segment(text, policy):
    kind = policy.get("kind")
    if kind == "whole":
        spans = [(0, len(text))]
    elif kind == "balanced":
        spans = balanced_spans(text, int(policy["limit"]), policy.get("boundary", "sentence"))
    elif kind == "entries":
        spans = grouped_entries(text, int(policy["group"]))
    elif kind == "auto":
        try:
            spans = grouped_entries(text, int(policy["group"]))
        except SynthesisError:
            spans = [(0, len(text))]
    else:
        raise SynthesisError("Unknown segmentation policy")
    if (not 1 <= len(spans) <= MAX_PIECES or "".join(text[a:b] for a, b in spans) != text
            or any(not text[a:b].strip() for a, b in spans)):
        raise SynthesisError("Invalid lossless segmentation")
    return [{"start": a, "end": b, "text_sha256": sha(text[a:b].encode("utf-8"))} for a, b in spans]


def present(span_text, presentation):
    stripped = span_text.strip()
    if presentation == "raw":
        return stripped, []
    if presentation != "pause-v1":
        raise SynthesisError("Unknown presentation")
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


def parse_words(values):
    groups = []
    for value in values:
        if groups:
            prior = groups[-1]
            if value == 100 and 0 < prior < 10:
                groups[-1] = prior * 100
                continue
            if 100 <= prior < 1000 and prior % 100 == 0 and value < 100:
                groups[-1] = prior + value
                continue
            if 20 <= prior < 100 and prior % 10 == 0 and 0 < value < 10:
                groups[-1] = prior + value
                continue
        groups.append(value)
    return groups


def merge_readings(groups):
    merged = []
    for value in groups:
        if merged and merged[-1] < 10 and 10 <= value < 100:
            merged[-1] = merged[-1] * 100 + value
        elif merged and 100 <= merged[-1] < 1000 and merged[-1] % 100 == 0 and value < 100:
            merged[-1] += value
        else:
            merged.append(value)
    if len(merged) == 3 and all(v < 10 for v in merged):
        merged = [merged[0] * 100 + merged[1] * 10 + merged[2]]
    return merged


def number_runs(words):
    output, run, spoken = [], [], []

    def flush_words():
        if spoken:
            run.extend(parse_words(spoken))
            spoken.clear()

    def flush():
        flush_words()
        output.extend(str(v) for v in merge_readings(run))
        run.clear()

    for i, word in enumerate(words):
        if word.isdigit() and len(word) <= 4:
            flush_words()
            run.append(int(word))
        elif word in ONES or word in TENS:
            spoken.append(ONES.get(word, TENS.get(word)))
        elif word == "hundred" and spoken:
            spoken.append(100)
        elif (word == "and" and spoken and spoken[-1] == 100 and i + 1 < len(words)
              and (words[i + 1] in ONES or words[i + 1] in TENS)):
            continue
        else:
            if run or spoken:
                flush()
            output.append(word)
    if run or spoken:
        flush()
    return output


def equivalence_words(text):
    text = unicodedata.normalize("NFKC", text).replace("œ", "oe").replace("Œ", "Oe")
    words = [SPELLING.get(w, w) for w in normalized_words(text)]
    return number_runs(words)


def equivalence_score(expected, actual):
    ref, hyp = equivalence_words(expected), equivalence_words(actual)
    if not ref:
        raise ValueError("Reference contains no scorable words")
    changes = align_words(ref, hyp)
    counts = {op: sum(row["op"] == op for row in changes) for op in ("substitution", "deletion", "insertion")}
    runs, current = [], 0
    for row in changes:
        if row["op"] == "insertion":
            current += 1
        else:
            if current:
                runs.append(current)
            current = 0
    if current:
        runs.append(current)
    tail = ref[-6:]
    return {"normalization": EQUIVALENCE, "reference_words": len(ref), "transcript_words": len(hyp),
            "word_edits": len(changes), "word_error_rate": len(changes) / len(ref), **counts,
            "longest_insertion_run": max(runs, default=0), "ending_exact": hyp[-len(tail):] == tail,
            "changes": changes}


def spoken_length(text):
    text = unicodedata.normalize("NFKC", text)
    letters = sum(c.isalpha() for c in text)
    digits = sum(c.isdigit() for c in text)
    return letters + 4 * digits


def duration_ratio(text, seconds, letters_per_second=13.0):
    expected = spoken_length(text) / letters_per_second
    return seconds / max(expected, 0.5)


def soundex_digits(word):
    codes = {**dict.fromkeys("bfpv", "1"), **dict.fromkeys("cgjkqsxz", "2"), **dict.fromkeys("dt", "3"),
             "l": "4", **dict.fromkeys("mn", "5"), "r": "6"}
    digits, previous = [], codes.get(word[0], "")
    for char in word[1:]:
        code = codes.get(char, "")
        if code and code != previous:
            digits.append(code)
        if char not in "hw":
            previous = code
    return "".join(digits)[:3].ljust(3, "0")


NAME_EQUIVALENCE = "name-equivalence-v1"
NAME_EQUIVALENTS = {
    "cary": {"carey"}, "dunne": {"dunn"}, "burdette": {"burdett"}, "carryl": {"carroll", "carol"},
    "gelett": {"gillette", "gillet"}, "seffy": {"seffie", "seffi", "cephe"}, "whitcomb": {"whitcombe"},
    "finley": {"finlay"}, "bagatelle": {"bagatel"}, "suitors": {"suiters"},
}


def homophone(expected, actual):
    return (expected.isalpha() and actual.isalpha() and min(len(expected), len(actual)) >= 3
            and expected[0] == actual[0] and soundex_digits(expected) == soundex_digits(actual))


def name_equivalent(expected, actual):
    return actual in NAME_EQUIVALENTS.get(expected, ())


def piece_verdict(score):
    material = [c for c in score["changes"]
                if not (c["op"] == "substitution" and name_equivalent(c["expected"], c["actual"]))]
    phonetic = sum(c["op"] == "substitution" and homophone(c["expected"], c["actual"]) for c in material)
    return {"normalization": NAME_EQUIVALENCE, "material_edits": len(material),
            "name_equivalent_substitutions": len(score["changes"]) - len(material),
            "phonetic_candidates": phonetic, "passed": not material}
