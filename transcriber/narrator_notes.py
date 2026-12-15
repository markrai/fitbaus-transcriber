import re
from collections import Counter
from urllib.parse import unquote, urlsplit

from .enrichment.epub_alignment import XHTML
from .enrichment.epub_inventory import EpubError, XML_BASE, resolve_href


SCHEMA = "fitbaus.narrator-note-references/v1"
EPUB_TYPE = "{http://www.idpf.org/2007/ops}type"
MAX_REFERENCES = 4096
MARKER = re.compile(r"(?:[0-9]{1,4}|\[[0-9]{1,4}\])")
SENTINEL = re.compile("\ue000([0-9]+)\ue001")


class NoteEvidenceError(ValueError):
    pass


def reference_semantics(node):
    if "noteref" in node.get(EPUB_TYPE, "").split():
        return "epub:noteref"
    if "doc-noteref" in node.get("role", "").split():
        return "role:doc-noteref"
    return None


def note_semantics(node):
    types = set(node.get(EPUB_TYPE, "").split())
    roles = set(node.get("role", "").split())
    if "footnote" in types or "doc-footnote" in roles:
        return "footnote"
    if "endnote" in types or "doc-endnote" in roles:
        return "endnote"
    return None


def marker_leaf(node):
    if not len(node):
        leaf = node
    elif (len(node) == 1 and not (node.text or "").strip()
          and node[0].tag in (XHTML + "sup", XHTML + "span")
          and not len(node[0]) and not (node[0].tail or "").strip()
          and "hidden" not in node[0].attrib and node[0].get("aria-hidden") != "true"):
        leaf = node[0]
    else:
        return None
    return leaf if MARKER.fullmatch(leaf.text or "") else None


def target_reference(member, href):
    if (not isinstance(href, str) or not href or len(href) > 2048
            or href != href.strip() or re.search(r"%(?![0-9a-fA-F]{2})", href)
            or any(ord(c) < 32 or ord(c) == 127 for c in href)):
        return None
    try:
        parsed = urlsplit(href)
        fragment = unquote(parsed.fragment, errors="strict")
        if (parsed.scheme or parsed.netloc or parsed.query or not fragment or len(fragment) > 256
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in fragment)):
            return None
        target = resolve_href(member, parsed.path) if parsed.path else member
    except (EpubError, ValueError, UnicodeError):
        return None
    return target, fragment


def visible_nodes(body, visible):
    stack = [(body, False, False)]
    while stack:
        node, in_note, in_link = stack.pop()
        if not visible(node):
            continue
        yield node, in_note, in_link
        is_note = in_note or note_semantics(node) is not None
        is_link = in_link or node.tag == XHTML + "a"
        stack.extend((child, is_note, is_link) for child in reversed(node))


def unique_body_span(text, note_text):
    if not note_text or not any(c.isalpha() for c in note_text):
        return None
    start = text.find(note_text)
    if start < 0 or text.find(note_text, start + 1) >= 0:
        return None
    end = start + len(note_text)
    if (start and text[start - 2:start] != "\n\n") or (end < len(text) and text[end:end + 2] != "\n\n"):
        return None
    return start, end


def document_evidence(root, body, text, member, extract, visible, block_tags):
    if (any(XML_BASE in node.attrib or node.tag == XHTML + "base" for node in root.iter())
            or "\ue000" in text or "\ue001" in text):
        return [], {}
    counts = Counter(node.get("id") for node in root.iter() if node.get("id"))
    candidates, targets, replacements = [], {}, {}
    note_count = 0
    for node, in_note, in_link in visible_nodes(body, visible):
        kind = note_semantics(node)
        if kind and not in_note and node.tag.removeprefix(XHTML) in block_tags:
            note_count += 1
            if note_count > MAX_REFERENCES:
                raise NoteEvidenceError("EPUB note target limit exceeded")
            ident = node.get("id")
            if (ident and len(ident) <= 256 and counts[ident] == 1
                    and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in ident)):
                note_text, _ = extract(node)
                span = unique_body_span(text, note_text)
                if span:
                    targets[(member, ident)] = {"start": span[0], "end": span[1], "kind": kind}
        if in_note or in_link or kind or node.tag != XHTML + "a":
            continue
        semantics = reference_semantics(node)
        leaf = marker_leaf(node) if semantics else None
        if leaf is None:
            continue
        target = target_reference(member, node.get("href"))
        if target is None:
            continue
        number = len(candidates)
        candidates.append({"text": leaf.text, "target": target, "semantics": semantics})
        replacements[leaf] = "\ue000" + str(number) + "\ue001"
        if len(candidates) > MAX_REFERENCES:
            raise NoteEvidenceError("EPUB note reference limit exceeded")
    if not candidates:
        return [], targets
    annotated, _ = extract(body, replacements=replacements)
    parts, previous, offset, seen, references = [], 0, 0, set(), []
    for match in SENTINEL.finditer(annotated):
        number = int(match.group(1))
        if not 0 <= number < len(candidates) or number in seen:
            raise NoteEvidenceError("Invalid EPUB note reference mapping")
        seen.add(number)
        prefix = annotated[previous:match.start()]
        candidate = candidates[number]
        offset += len(prefix)
        marker = candidate["text"]
        references.append({**candidate, "start": offset, "end": offset + len(marker)})
        parts.extend((prefix, marker))
        offset += len(marker)
        previous = match.end()
    parts.append(annotated[previous:])
    if len(seen) != len(candidates) or "".join(parts) != text:
        raise NoteEvidenceError("EPUB note mapping does not reproduce extracted source")
    return references, targets


def resolve_evidence(documents):
    by_member = {}
    for index, member, _, targets in documents:
        for key, target in targets.items():
            by_member.setdefault(key, []).append({"section_index": index, "member": member,
                                                "id": key[1], **target})
    references, unresolved = [], 0
    for index, member, candidates, _ in documents:
        for row in candidates:
            targets = by_member.get(row["target"], [])
            if len(targets) != 1:
                unresolved += 1
                continue
            references.append({"section_index": index, "member": member, "start": row["start"],
                               "end": row["end"], "text": row["text"], "semantics": row["semantics"],
                               "target": targets[0]})
        if len(references) + unresolved > MAX_REFERENCES:
            raise NoteEvidenceError("EPUB note reference limit exceeded")
    return {"schema": SCHEMA, "references": references, "unresolved": unresolved}


def checked_evidence(value, sections):
    def fail():
        raise NoteEvidenceError("Invalid sealed note reference evidence")

    def checked_span(row):
        index = row.get("section_index")
        start, end = row.get("start"), row.get("end")
        if (type(index) is not int or not 0 <= index < len(sections)
                or type(start) is not int or type(end) is not int):
            fail()
        section = sections[index]
        if (section["locator"].get("linear") is not True or section["locator"].get("member") != row.get("member")
                or not 0 <= start < end <= len(section["text"])):
            fail()
        return section["text"][start:end]

    if (not isinstance(value, dict) or set(value) != {"schema", "references", "unresolved"}
            or value["schema"] != SCHEMA or not isinstance(value["references"], list)
            or type(value["unresolved"]) is not int or value["unresolved"] < 0
            or len(value["references"]) + value["unresolved"] > MAX_REFERENCES):
        fail()
    previous = (-1, 0)
    targets = {}
    for row in value["references"]:
        if (not isinstance(row, dict) or set(row) != {"section_index", "member", "start", "end", "text",
                                                     "semantics", "target"}
                or row["semantics"] not in ("epub:noteref", "role:doc-noteref")
                or not isinstance(row["text"], str) or not MARKER.fullmatch(row["text"])
                or checked_span(row) != row["text"]):
            fail()
        if (row["section_index"], row["start"]) < previous:
            fail()
        previous = row["section_index"], row["end"]
        target = row["target"]
        if (not isinstance(target, dict) or set(target) != {"section_index", "member", "id", "start", "end", "kind"}
                or target["kind"] not in ("footnote", "endnote") or not isinstance(target["id"], str)
                or not 1 <= len(target["id"]) <= 256 or not any(c.isalpha() for c in checked_span(target))):
            fail()
        note_text = sections[target["section_index"]]["text"]
        if unique_body_span(note_text, checked_span(target)) != (target["start"], target["end"]):
            fail()
        identity = (target["member"], target["id"])
        if identity in targets and targets[identity] != target:
            fail()
        targets[identity] = target
    spans = sorted((t["section_index"], t["start"], t["end"]) for t in targets.values())
    if any(a[0] == b[0] and a[2] > b[1] for a, b in zip(spans, spans[1:])):
        fail()
    position = 0
    for row in value["references"]:
        while position < len(spans) and (spans[position][0], spans[position][2]) <= (row["section_index"], row["start"]):
            position += 1
        if (position < len(spans) and spans[position][0] == row["section_index"]
                and spans[position][1] < row["end"]):
            fail()
    return value
