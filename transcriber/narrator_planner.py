"""sentence-chunks-v2: an explicitly selected, experimental sentence-aware narration planner.

Planner v1 (exact-source-chunks-v1 in narrator_synthesis) cuts the last sentence end in the second half of an
800-character window, otherwise the last whitespace, and treats any "x. " as a sentence end. Retained books
showed narration defects where a segment starts inside a sentence. This planner:

- cuts only at paragraph and sentence boundaries while every sentence fits the 800-character limit;
- does not treat abbreviations, initials, dotted abbreviations or a lowercase continuation as a sentence end;
- splits a sentence longer than the limit at line, then clause, then word boundaries, preferring cuts that
  leave at least MIN_FRAGMENT characters of the sentence on each side (a preference, not a hard rule);
- prefers segments of at least SOFT_MIN characters;
- keeps every segment an exact, contiguous slice of the source (no normalisation) and records how each
  segment starts.

It is deterministic: a pure function of the section text and the constants below, which are part of the
planner's identity. Changing them requires a new planner name.
"""
import re

from .narrator_synthesis import MAX_SEGMENT_CHARS, SynthesisError


NAME = "sentence-chunks-v2"
SOFT_MIN = 200
MIN_FRAGMENT = 120
SEGMENT_COST = 1.0
SHORT_WEIGHT = 3.0
FRAGMENT_WEIGHT = 6.0
CUT_COSTS = {"paragraph": 0.0, "sentence": 0.05, "line": 1.0, "clause": 2.0, "word": 4.0}
START_KINDS = ("section", "paragraph", "sentence", "line", "clause", "word")
INTRA_SENTENCE = ("line", "clause", "word")
CLOSERS = "\"'”’)]»"
OPENERS = "\"'“‘([«"
TERMINAL = re.compile(r"(?:\.\.\.|…|[.!?])+[\"'”’)\]»]*(\s+)")
PARAGRAPH = re.compile(r"\n[ \t]*\n\s*")
LINE = re.compile(r"[ \t]*\n\s*")
CLAUSE = re.compile(r"[,;:—–][\"'”’)\]»]*\s+")
WORD = re.compile(r"\s+")
TOKEN = re.compile(r"(?<![^\W\d_])([^\W\d_]+(?:\.[^\W\d_]+)*)$")
# Abbreviations that do not end a sentence when followed by a capital or a number.
NON_TERMINAL = frozenset("""
mr mrs ms mx dr prof st sr jr rev gen col capt lt sgt hon messrs mme mlle
ca c cf fl d r b ed eds trans vol vols no nos pp p ch chap fig figs op cit ibid al viz vs esp approx
ff n nn sec art ps mt ft dept est
jan feb mar apr jun jul aug sep sept oct nov dec
""".split())
# Dotted abbreviations that may end a sentence when a capital follows.
SENTENCE_CAPABLE = frozenset("a.d b.c b.c.e c.e a.h b.p a.m p.m etc inc ltd co corp".split())
FIXED_CONSTANTS = {"max_chars": MAX_SEGMENT_CHARS, "soft_min": SOFT_MIN, "min_fragment": MIN_FRAGMENT,
                   "segment_cost": SEGMENT_COST, "short_weight": SHORT_WEIGHT,
                   "fragment_weight": FRAGMENT_WEIGHT, "cut_costs": CUT_COSTS}


def next_letter(text, position):
    while position < len(text) and text[position] in OPENERS:
        position += 1
    return text[position] if position < len(text) else ""


def ends_sentence(text, match):
    """Whether a terminal punctuation run followed by whitespace ends a sentence."""
    following = next_letter(text, match.end())
    if not following or not (following.isdigit() or (following.isalpha() and not following.islower())):
        return False
    punctuation = text[match.start():match.start(1)].rstrip(CLOSERS)
    if punctuation != ".":
        return True
    token = TOKEN.search(text, max(0, match.start() - 32), match.start())
    if token is None:
        return True
    word = token.group(1)
    lowered = word.lower()
    if lowered in SENTENCE_CAPABLE:
        return following.isupper()
    if "." in word or lowered in NON_TERMINAL:
        return False
    if len(word) == 1 and word.isupper():
        return False
    if following.isdigit() and word.islower() and len(word) <= 4:
        return False
    return True


def sentence_starts(text):
    """Positions where a sentence or paragraph starts (after the separating whitespace), with the kind."""
    starts = {}
    for match in TERMINAL.finditer(text):
        if match.end() < len(text) and ends_sentence(text, match):
            starts[match.end()] = "sentence"
    for match in PARAGRAPH.finditer(text):
        if match.end() < len(text):
            starts[match.end()] = "paragraph"
    return starts


def candidates(text):
    found = {0: ("section", None), **{p: (kind, None) for p, kind in sentence_starts(text).items()}}
    sentences = sorted({*found, len(text)})
    for a, b in zip(sentences, sentences[1:]):
        if b - a <= MAX_SEGMENT_CHARS:
            continue
        for kind, pattern in (("line", LINE), ("clause", CLAUSE), ("word", WORD)):
            for match in pattern.finditer(text, a, b):
                if a < match.end() < b and match.end() not in found:
                    found[match.end()] = (kind, (a, b))
    return found


def cut_cost(kind, sentence, position):
    cost = CUT_COSTS[kind]
    if sentence is not None:
        fragment = min(position - sentence[0], sentence[1] - position)
        if fragment < MIN_FRAGMENT:
            cost += FRAGMENT_WEIGHT * ((MIN_FRAGMENT - fragment) / MIN_FRAGMENT) ** 2
    return cost


def plan_section(text):
    """[(start, end, start_kind)] covering text exactly, each at most MAX_SEGMENT_CHARS."""
    if not isinstance(text, str) or not text.strip():
        raise SynthesisError("Empty sections must be explicitly omitted")
    size = len(text)
    found = candidates(text)
    points = sorted({*found, size})
    best = {0: (0.0, None)}
    for j in range(1, len(points)):
        end = points[j]
        step = 0.0 if end == size else cut_cost(found[end][0], found[end][1], end)
        for i in range(j - 1, -1, -1):
            start = points[i]
            if end - start > MAX_SEGMENT_CHARS:
                break
            if start not in best or not text[start:end].strip():
                continue
            length = end - start
            short = (SHORT_WEIGHT * ((SOFT_MIN - length) / SOFT_MIN) ** 2
                     if size > MAX_SEGMENT_CHARS and length < SOFT_MIN else 0.0)
            cost = best[start][0] + SEGMENT_COST + short + step
            if end not in best or cost < best[end][0]:
                best[end] = (cost, start)
    if size not in best:
        raise SynthesisError("Source contains a token longer than the segment limit")
    spans, end = [], size
    while end:
        start = best[end][1]
        spans.append((start, end, found[start][0]))
        end = start
    spans.reverse()
    if ("".join(text[a:b] for a, b, _ in spans) != text
            or any(b - a > MAX_SEGMENT_CHARS or not text[a:b].strip() for a, b, _ in spans)):
        raise SynthesisError("Invalid lossless narration plan")
    return spans
