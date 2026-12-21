import io
import re
from collections import Counter
from urllib.parse import unquote
import zipfile

from .enrichment.epub_inventory import archive_members, read_xml, resolve_href
from .narrator_source import (
    BLOCK_TAGS, MAX_SECTIONS, XHTML, manifest, prepare_epub, section, visible_xhtml,
)

OPF = "{http://www.idpf.org/2007/opf}"
CONTAINER = "{urn:oasis:names:tc:opendocument:xmlns:container}"
NCX = "{http://www.daisy.org/z3986/2005/ncx/}"
EPUB_TYPE = "{http://www.idpf.org/2007/ops}type"
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"
XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"
MODE = "logical-sections-v2"
BACK = frozenset(("notes", "endnotes", "footnotes", "bibliography", "references", "index",
                  "works cited", "sources and notes", "notes and references"))
BACK_TYPES = frozenset(("endnotes", "footnotes", "rearnotes", "bibliography", "index",
                       "doc-endnotes", "doc-bibliography", "doc-index"))
HEADINGS = frozenset(("h1", "h2", "h3", "h4", "h5", "h6"))
MAX_NAV = 4096


def normalized(value):
    return " ".join(value.split())


def back_title(title):
    return normalized(title).casefold().rstrip(":") in BACK


def link_target(path, href):
    if not isinstance(href, str) or not href or href != href.strip():
        return None
    base, _, fragment = href.partition("#")
    try:
        target = resolve_href(path, base) if base else path
        if re.search(r"%(?![0-9a-fA-F]{2})", fragment):
            return None
        fragment = unquote(fragment, errors="strict")
        if len(fragment) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in fragment):
            return None
        return target, fragment
    except (ValueError, UnicodeError):
        return None


def navigation(archive, members):
    container = read_xml(archive, members, "META-INF/container.xml")
    package = container.find(CONTAINER + "rootfiles/" + CONTAINER + "rootfile").get("full-path")
    root = read_xml(archive, members, package)
    spine = root.find(OPF + "spine")
    sources = []
    for item in root.findall(OPF + "manifest/" + OPF + "item"):
        if "nav" in (item.get("properties") or "").split():
            sources.append((0, item))
        elif item.get("media-type") == "application/x-dtbncx+xml":
            sources.append((1 if item.get("id") == spine.get("toc") else 2, item))
    found = {}
    count = 0
    for priority, item in sorted(sources, key=lambda row: row[0]):
        try:
            path = resolve_href(package, item.get("href"))
            tree = read_xml(archive, members, path, allow_html_doctype=priority == 0)
            if any(XML_BASE in node.attrib for node in tree.iter()):
                continue
            if priority == 0:
                entries = [(a.get("href"), a) for nav in tree.iter(XHTML + "nav")
                           if "toc" in (nav.get(EPUB_TYPE) or "").split()
                           for a in nav.iter(XHTML + "a")]
            else:
                entries = []
                for point in tree.iter(NCX + "navPoint"):
                    label = point.find(NCX + "navLabel")
                    content = point.find(NCX + "content")
                    if label is not None and content is not None:
                        entries.append((content.get("src"), label))
            count += len(entries)
            if count > MAX_NAV:
                return {}
            for href, label in entries:
                target = link_target(path, href)
                title = normalized("".join(label.itertext()))[:300]
                if target and title:
                    found.setdefault(target[0], {}).setdefault(target[1], title)
        except (ValueError, AttributeError, KeyError):
            continue
    return found


def document_positions(body):
    paragraphs, pieces = [], []
    has_text = False
    anchors, headings, semantic, candidates = {}, {}, {}, set()
    ids = Counter(value for node in body.iter()
                  for value in set((node.get("id"), node.get(XML_ID), node.get("name")))
                  if value)
    xml_base = any(XML_BASE in node.attrib for node in body.iter())

    def flush():
        nonlocal has_text
        text = normalized("".join(pieces))
        pieces.clear()
        has_text = False
        if text:
            paragraphs.append(text)

    stack = [("enter", body)]
    while stack:
        action, node = stack.pop()
        local = node.tag.removeprefix(XHTML)
        if action == "tail":
            if node.tail:
                pieces.append(node.tail)
                has_text = has_text or bool(node.tail.strip())
            continue
        if action == "leave":
            if local in BLOCK_TAGS:
                flush()
            continue
        if not visible_xhtml(node):
            continue
        if local in BLOCK_TAGS:
            flush()
        if not has_text:
            position = len(paragraphs)
            if not xml_base:
                for value in set((node.get("id"), node.get(XML_ID), node.get("name"))):
                    if value and ids[value] == 1:
                        anchors[value] = position
            if local in HEADINGS:
                title = normalized("".join(node.itertext()))
                if title and len(title) <= 300:
                    headings.setdefault(position, title)
                    if local in ("h1", "h2") and back_title(title):
                        candidates.add(position)
            if local == "p":
                title = normalized("".join(node.itertext()))
                classes = (node.get("class") or "").casefold()
                if title and len(title) <= 300 and any(key in classes for key in ("heading", "title", "chapter")):
                    headings.setdefault(position, title)
                    if back_title(title):
                        candidates.add(position)
            types = set((node.get(EPUB_TYPE) or "").split()) | set((node.get("role") or "").split())
            if types & BACK_TYPES and local in ("body", "section", "div", "aside"):
                semantic[position] = sorted(types & BACK_TYPES)[0]
        if node.text:
            pieces.append(node.text)
            has_text = has_text or bool(node.text.strip())
        stack.append(("leave", node))
        for child in reversed(node):
            stack.append(("tail", child))
            stack.append(("enter", child))
    flush()
    for index, paragraph in enumerate(paragraphs):
        if back_title(paragraph) and any(re.match(r"^Chapter\s+1\s*[:.]", later, re.I)
                                         for later in paragraphs[index + 1:index + 9]):
            candidates.add(index)
    return paragraphs, anchors, headings, semantic, candidates


def full_title(title, position, headings, paragraphs):
    if re.fullmatch(r"(?:chapter\s+)?\d+[.:]?", title, re.I):
        subtitle = headings.get(position + 1)
        if subtitle and not back_title(subtitle) and not re.fullmatch(r"\d+[.:]?", subtitle):
            return title.rstrip(".:") + ". " + subtitle
    return title or headings.get(position) or (paragraphs[position][:300] if position < len(paragraphs)
                                               and back_title(paragraphs[position]) else "")


def split_document(body, text, navigation_titles):
    paragraphs, anchors, headings, semantic, candidates = document_positions(body)
    if "\n\n".join(paragraphs) != text:
        return [(0, len(text), "", False)]
    if not paragraphs:
        return [(0, len(text), "", False)]
    offsets = []
    offset = 0
    for paragraph in paragraphs:
        offsets.append(offset)
        offset += len(paragraph) + 2
    starts = {0: ("", False, False)}
    for fragment, title in navigation_titles.items():
        position = anchors.get(fragment) if fragment else 0
        if position is not None and position < len(paragraphs):
            old = starts.get(position)
            if old is None or not old[2] or (back_title(title) and not old[1]):
                starts[position] = (title, back_title(title), True)
    for position in sorted(semantic):
        if position < len(paragraphs):
            title = headings.get(position, "")
            if not title and back_title(paragraphs[position]):
                title = paragraphs[position]
            starts[position] = (starts.get(position, ("", False, False))[0] or title or "Notes", True, True)
    for position in sorted(candidates):
        if position >= len(paragraphs) or position in starts and starts[position][2]:
            continue
        if any(start > position and not flags[1] for start, flags in starts.items()):
            continue
        if any(start < position and flags[1] for start, flags in starts.items()):
            continue
        starts[position] = (headings.get(position, paragraphs[position]), True, False)
    for position, title in sorted(headings.items()):
        if (position not in starts and position < len(paragraphs)
                and re.fullmatch(r"Chapter\s+\d+(?:[.:]\s*.*|\s+.*)?", title, re.I)
                and not any(start <= position and flags[1] for start, flags in starts.items())
                and not any(flags[2] for flags in starts.values())):
            starts[position] = (title, False, False)
    if 0 in candidates and not starts[0][2]:
        starts[0] = (headings.get(0, paragraphs[0]), True, False)
    ordered = sorted(starts)
    result = []
    for position, next_position in zip(ordered, ordered[1:] + [len(paragraphs)]):
        title, back, _ = starts[position]
        title = full_title(title or headings.get(position, ""), position, headings, paragraphs)
        start = offsets[position]
        end = offsets[next_position] if next_position < len(offsets) else len(text)
        result.append((start, end, title[:300], back))
    if "".join(text[start:end] for start, end, _, _ in result) != text:
        return [(0, len(text), "", False)]
    return result


def logical_epub(raw, legacy=None):
    if legacy is None:
        legacy = prepare_epub(raw)
    if "note_references" in legacy["extraction"]:
        raise ValueError("Logical EPUB sections cannot reinterpret sealed note offsets")
    sections, labels = [], []
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = archive_members(archive)
            toc = navigation(archive, members)
            for row in legacy["sections"]:
                locator = row["locator"]
                member = locator["member"]
                text = row["text"]
                spans = [(0, len(text), "", False)]
                if locator["linear"] and text:
                    tree = read_xml(archive, members, member, allow_html_doctype=True)
                    body = tree.find(XHTML + "body")
                    if body is not None:
                        spans = split_document(body, text, toc.get(member, {}))
                for start, end, title, back in spans:
                    index = len(sections)
                    sections.append(section(index, {**locator, "start_char": start, "end_char": end},
                                            text[start:end], dict(row["findings"])))
                    labels.append({"title": title, "back_matter": back})
                    if len(sections) > MAX_SECTIONS:
                        return legacy
    except (zipfile.BadZipFile, ValueError, OSError, AttributeError, KeyError, RecursionError):
        return legacy
    extraction = {**legacy["extraction"], "reading_order": MODE, "logical_sections": labels}
    return manifest(raw, "epub", legacy["title"], legacy["author"], sections, extraction=extraction)


def section_labels(source):
    if source["extraction"].get("reading_order") == MODE:
        return source["extraction"]["logical_sections"]
    return None
