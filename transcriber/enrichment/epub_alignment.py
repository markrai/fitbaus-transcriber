from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass, field
import hashlib
import json
import re
import unicodedata
import zipfile

from .epub_inventory import EpubError, archive_members, inspect_epub, read_xml


SCHEMA = "fitbaus.epub-alignment-preview/v1"
ANCHOR_WORDS = 8
MAX_WORDS = 500000
MAX_TEXT_BYTES = 32 * 1024 * 1024
MAX_CUES = 100000
MAX_TRANSCRIPT_BYTES = 32 * 1024 * 1024
XHTML = "{http://www.w3.org/1999/xhtml}"
BLOCKS = frozenset("address article blockquote br dd div dl dt h1 h2 h3 h4 h5 h6 hr li ol p pre section table td th tr ul".split())
SKIP = frozenset("aside audio canvas figure figcaption iframe nav noscript script style video".split())
WORD = re.compile(r"[^\W_]+", re.UNICODE)


class AlignmentError(ValueError):
    pass


@dataclass(frozen=True)
class Section:
    spine_index: int
    path: str
    words: tuple[str, ...]
    positions: dict[tuple[int, ...], int] = field(default_factory=dict)


def words(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return tuple(WORD.findall(normalized))


def project_body_text(body, locations=()):
    targets = {}
    for path in locations:
        node = body
        for index in path:
            if not 0 <= index < len(node):
                raise AlignmentError("Visual location is outside reading-order document")
            node = node[index]
        targets[id(node)] = path
    pieces, offsets = [], {}
    length = 0

    def append(text):
        nonlocal length
        pieces.append(text)
        length += len(text)

    stack = [(body, False)]
    while stack:
        node, leaving = stack.pop()
        local = node.tag.removeprefix(XHTML)
        block = local in BLOCKS
        if leaving:
            if block:
                append(" ")
            if node is not body and node.tail:
                append(node.tail)
            continue
        if "hidden" in node.attrib or node.get("aria-hidden") == "true":
            append(" ")
            if node.tail:
                append(node.tail)
            continue
        if id(node) in targets:
            offsets[targets[id(node)]] = length
        if not node.tag.startswith(XHTML) or local in SKIP:
            append(" ")
            if node.tail:
                append(node.tail)
            continue
        if block:
            append(" ")
        if node.text:
            append(node.text)
        stack.append((node, True))
        stack.extend((child, False) for child in reversed(node))
    return "".join(pieces), offsets


def body_text(body):
    return project_body_text(body)[0]


def body_projection(body, locations=()):
    text, offsets = project_body_text(body, locations)
    tokens = words(text)
    if not offsets:
        return tokens, {}
    boundaries = sorted(set(offsets.values()))
    split_tokens, positions = [], {}
    previous = 0
    for boundary in boundaries:
        split_tokens.extend(words(text[previous:boundary]))
        positions[boundary] = len(split_tokens)
        previous = boundary
    split_tokens.extend(words(text[previous:]))
    if tuple(split_tokens) != tokens:
        return tokens, {}
    return tokens, {path: positions[offset] for path, offset in offsets.items()}


def read_sections(stream, *, locations=None):
    inventory = inspect_epub(stream)
    sections = []
    total_bytes = total_words = 0
    try:
        with zipfile.ZipFile(stream) as archive:
            members = archive_members(archive)
            for index, row in enumerate(inventory["spine"]):
                if not row["linear"] or row["media_type"] != "application/xhtml+xml":
                    continue
                path = row["path"]
                total_bytes += members[path].file_size
                if total_bytes > MAX_TEXT_BYTES:
                    raise AlignmentError("EPUB reading-order text exceeds preview limit")
                root = read_xml(archive, members, path, allow_html_doctype=True)
                body = root.find(XHTML + "body")
                if root.tag != XHTML + "html" or body is None:
                    raise AlignmentError("Unsupported XHTML reading-order document")
                tokens, positions = body_projection(body, (locations or {}).get(index, ()))
                total_words += len(tokens)
                if total_words > MAX_WORDS:
                    raise AlignmentError("EPUB word count exceeds preview limit")
                sections.append(Section(index, path, tokens, positions))
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, NotImplementedError):
        raise EpubError("Invalid or unsupported EPUB reading-order archive") from None
    return inventory, sections


def shingles(tokens):
    for index in range(len(tokens) - ANCHOR_WORDS + 1):
        yield index, tokens[index:index + ANCHOR_WORDS]


def unique_transcript(windows):
    digest = hashlib.sha256()
    cues, unique = [], {}
    total_words = total_bytes = 0
    for window in windows:
        encoded = json.dumps(window, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
        total_bytes += len(encoded)
        if total_bytes > MAX_TRANSCRIPT_BYTES:
            raise AlignmentError("Retained transcript exceeds preview size limit")
        digest.update(encoded + b"\n")
        for cue in window["cues"]:
            tokens = words(cue["text"])
            total_words += len(tokens)
            if total_words > MAX_WORDS or len(cues) >= MAX_CUES:
                raise AlignmentError("Retained transcript exceeds preview word or cue limit")
            cue_index = len(cues)
            cues.append((cue["start_ms"], cue["end_ms"], len(tokens)))
            for offset, key in shingles(tokens):
                unique[key] = None if key in unique else (cue_index, offset)
    return cues, unique, digest.hexdigest()


def monotonic_chain_lengths(candidates, *, reverse=False):
    points = sorted({point for _, start, end, _, _ in candidates for point in (start, end)})
    tree = [0] * (len(points) + 1)
    lengths = [0] * len(candidates)
    order = range(len(candidates) - 1, -1, -1) if reverse else range(len(candidates))
    for index in order:
        _, start, end, _, _ = candidates[index]
        if reverse:
            query = len(points) - bisect_left(points, end)
            update = len(points) - bisect_left(points, start)
        else:
            query = bisect_right(points, start)
            update = bisect_left(points, end) + 1
        best = 0
        while query:
            best = max(best, tree[query])
            query -= query & -query
        lengths[index] = best + 1
        while update < len(tree):
            tree[update] = max(tree[update], lengths[index])
            update += update & -update
    return lengths


def consensus_chain(candidates):
    forward = monotonic_chain_lengths(candidates)
    backward = monotonic_chain_lengths(candidates, reverse=True)
    longest = max(forward, default=0)
    eligible = [index for index, (left, right) in enumerate(zip(forward, backward))
                if left + right - 1 == longest]
    ranks = Counter(forward[index] for index in eligible)
    return {candidates[index][0] for index in eligible if ranks[forward[index]] == 1}, longest


def match_anchors(sections, windows, *, include_conflicts=False):
    cues, transcript, digest = unique_transcript(windows)
    occurrences = {}
    for section in sections:
        for offset, key in shingles(section.words):
            if transcript.get(key) is not None:
                occurrences[key] = None if key in occurrences else (section.spine_index, offset)
    by_cue = {}
    conflicts = set()
    for key, location in occurrences.items():
        if location is None:
            continue
        cue_index, cue_offset = transcript[key]
        section, offset = location
        diagonal = (section, offset - cue_offset)
        previous = by_cue.get(cue_index)
        if previous is None:
            by_cue[cue_index] = (diagonal, [cue_offset])
        elif previous[0] != diagonal:
            conflicts.add(cue_index)
        else:
            previous[1].append(cue_offset)

    candidates = []
    for cue_index, (diagonal, offsets) in sorted(by_cue.items()):
        if cue_index in conflicts:
            continue
        offsets.sort()
        runs = []
        for offset in offsets:
            if runs and offset <= runs[-1][1]:
                runs[-1] = (runs[-1][0], offset + ANCHOR_WORDS)
            else:
                runs.append((offset, offset + ANCHOR_WORDS))
        first, last = max(runs, key=lambda run: (run[1] - run[0], -run[0]))
        section, shift = diagonal
        candidates.append((cue_index, (section, shift + first), (section, shift + last), first, last))

    accepted, longest = consensus_chain(candidates)
    rejected = {candidate[0] for candidate in candidates} - accepted

    anchors = []
    paths = {section.spine_index: section.path for section in sections}
    for cue_index, start, end, first, last in candidates:
        if cue_index in rejected:
            continue
        start_ms, end_ms, _ = cues[cue_index]
        anchors.append({"cue_index": cue_index, "start_ms": start_ms, "end_ms": end_ms,
                        "spine_index": start[0], "path": paths[start[0]],
                        "ebook_word_start": start[1], "ebook_word_end": end[1],
                        "cue_word_start": first, "cue_word_end": last})
    return {"transcript_sha256": digest, "cue_count": len(cues),
            "eligible_cue_count": sum(count >= ANCHOR_WORDS for _, _, count in cues),
            "matched_cue_count": len(anchors), "conflicting_cue_count": len(conflicts | rejected),
            "candidate_cue_count": len(by_cue), "diagonal_conflict_count": len(conflicts),
            "ordering_rejected_count": len(rejected), "maximum_chain_length": longest,
            "anchors": anchors,
            **({"rejected_cue_indices": sorted(conflicts | rejected)} if include_conflicts else {})}


def preview(stream, windows):
    inventory, sections = read_sections(stream)
    result = match_anchors(sections, windows)
    matched_sections = {anchor["spine_index"] for anchor in result["anchors"]}
    return {"schema": SCHEMA, "epub_sha256": inventory["sha256"],
            "edition_verified": False, "anchor_words": ANCHOR_WORDS,
            "ebook_word_count": sum(len(section.words) for section in sections),
            "section_count": len(sections), "matched_section_count": len(matched_sections),
            **result}
