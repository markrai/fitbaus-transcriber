import argparse
from collections import Counter
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile

from .enrichment.epub_inventory import EpubError, archive_members, inspect_epub, read_xml
from .enrichment.epub_alignment import XHTML, BLOCKS


SCHEMA = "fitbaus.narrator-source/v1"
POLICY = "source-preparation-v1"
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_TEXT_BYTES = 32 * 1024 * 1024
MAX_DOCUMENT_BYTES = 32 * 1024 * 1024
MAX_SECTIONS = 4096
PDF_TIMEOUT = 120
BLOCK_TAGS = BLOCKS | frozenset("h2 h3 h4 h5 h6 header footer main figure figcaption aside pre caption th".split())
EXCLUDED = frozenset("script style nav noscript audio video canvas iframe object embed template".split())
VISUAL = frozenset(("img", "picture", "svg", "math"))
REVIEW_LAYOUT = frozenset(("table", "pre", "ruby", "rt", "rp"))


class SourcePreparationError(ValueError):
    pass


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def source_bytes(path):
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(MAX_SOURCE_BYTES + 1)
    except OSError:
        raise SourcePreparationError("Cannot read source document") from None
    if not raw or len(raw) > MAX_SOURCE_BYTES:
        raise SourcePreparationError("Source document is empty or exceeds size limit")
    return raw


def xhtml_paragraphs(body):
    paragraphs, pieces = [], []
    findings = Counter()

    def flush():
        text = " ".join("".join(pieces).split())
        pieces.clear()
        if text:
            paragraphs.append(text)

    stack = [("enter", body)]
    while stack:
        action, node = stack.pop()
        if action == "tail":
            if node.tail:
                pieces.append(node.tail)
            continue
        local = node.tag.removeprefix(XHTML)
        if action == "leave":
            if local in BLOCK_TAGS:
                flush()
            continue
        if "hidden" in node.attrib or node.get("aria-hidden") == "true":
            findings["hidden_element"] += 1
            continue
        if not node.tag.startswith(XHTML) or local in VISUAL:
            findings["visual_or_foreign_element"] += 1
            continue
        if local in EXCLUDED:
            findings["excluded_element_" + local] += 1
            continue
        if local in REVIEW_LAYOUT:
            findings["layout_review_" + local] += 1
        if local in BLOCK_TAGS:
            flush()
        if node.text:
            pieces.append(node.text)
        stack.append(("leave", node))
        for child in reversed(node):
            stack.append(("tail", child))
            stack.append(("enter", child))
    flush()
    return "\n\n".join(paragraphs), dict(sorted(findings.items()))


def section(index, locator, text, findings):
    return {
        "index": index,
        "locator": locator,
        "text": text,
        "text_sha256": sha(text.encode("utf-8")),
        "word_count": len(text.split()),
        "findings": findings,
    }


def manifest(raw, kind, title, author, sections, *, extraction):
    if not sections or len(sections) > MAX_SECTIONS:
        raise SourcePreparationError("Missing or oversized source reading order")
    total = sum(len(row["text"].encode("utf-8")) for row in sections)
    if not total or total > MAX_TEXT_BYTES:
        raise SourcePreparationError("Source text is empty or exceeds text limit")
    value = {
        "schema": SCHEMA,
        "policy": POLICY,
        "source_format": kind,
        "source_sha256": sha(raw),
        "source_bytes": len(raw),
        "title": title,
        "author": author,
        "extraction": extraction,
        "section_count": len(sections),
        "word_count": sum(row["word_count"] for row in sections),
        "text_bytes": total,
        "review_required": True,
        "synthesis_qualified": False,
        "sections": sections,
    }
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    return {**value, "manifest_sha256": sha(encoded)}


def prepare_epub(raw):
    stream = io.BytesIO(raw)
    try:
        inventory = inspect_epub(stream)
        sections = []
        document_bytes = 0
        with zipfile.ZipFile(stream) as archive:
            members = archive_members(archive)
            for index, row in enumerate(inventory["spine"]):
                path = row["path"]
                locator = {"spine_index": index, "member": path, "linear": row["linear"]}
                if not row["linear"]:
                    sections.append(section(index, locator, "", {"nonlinear_spine_entry": 1}))
                    continue
                document_bytes += members[path].file_size
                if document_bytes > MAX_DOCUMENT_BYTES:
                    raise SourcePreparationError("EPUB reading-order documents exceed limit")
                if row["media_type"] != "application/xhtml+xml":
                    sections.append(section(index, locator, "", {"unsupported_spine_media": 1}))
                    continue
                root = read_xml(archive, members, path, allow_html_doctype=True)
                body = root.find(XHTML + "body")
                if root.tag != XHTML + "html" or body is None:
                    raise SourcePreparationError("Unsupported XHTML reading-order document")
                text, findings = xhtml_paragraphs(body)
                if not text:
                    findings["no_extractable_text"] = 1
                sections.append(section(index, locator, text, findings))
    except EpubError as error:
        raise SourcePreparationError(str(error)) from None
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, NotImplementedError):
        raise SourcePreparationError("Invalid or unsupported EPUB archive") from None
    return manifest(raw, "epub", inventory["title"], inventory["creator"], sections,
                    extraction={"engine": "fitbaus-epub", "reading_order": "spine",
                                "limitations": ["CSS visibility and complex layout not evaluated",
                                                "visual and excluded elements require review"]})


def run_pdf_tool(executable, arguments, limit, *, version=False):
    command = shutil.which(executable)
    if command is None:
        raise SourcePreparationError("PDF preparation requires Poppler pdfinfo and pdftotext on PATH")
    import os

    try:
        process = subprocess.Popen([command, *arguments], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env={**os.environ, "LC_ALL": "C", "LANG": "C"})
    except OSError:
        raise SourcePreparationError("Cannot start PDF extraction tool") from None
    outputs = [bytearray(), bytearray()]
    errors = []

    def drain(pipe, output, maximum):
        try:
            while chunk := pipe.read(65536):
                if len(output) + len(chunk) > maximum:
                    errors.append("PDF extraction output exceeds limit")
                    process.kill()
                    return
                output.extend(chunk)
        except OSError:
            errors.append("PDF extraction pipe failed")
            try:
                process.kill()
            except OSError:
                pass

    with process:
        threads = [threading.Thread(target=drain, args=(process.stdout, outputs[0], limit)),
                   threading.Thread(target=drain, args=(process.stderr, outputs[1], 65536))]
        for thread in threads:
            thread.start()
        try:
            status = process.wait(timeout=PDF_TIMEOUT)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            errors.append("PDF extraction timed out")
            status = -1
        finally:
            for thread in threads:
                thread.join()
    if errors:
        raise SourcePreparationError(errors[0])
    if status or (outputs[1] and not version):
        raise SourcePreparationError("PDF extraction rejected document or reported parser warnings")
    return bytes(outputs[1] if version and outputs[1] else outputs[0])


def pdf_field(info, field):
    matches = re.findall(r"^" + re.escape(field) + r":[ \t]*(.*)$", info, re.MULTILINE)
    if len(matches) != 1:
        raise SourcePreparationError("Invalid PDF metadata response")
    return matches[0].strip()


def prepare_pdf(raw):
    if not raw.startswith(b"%PDF-"):
        raise SourcePreparationError("Invalid PDF signature")
    with tempfile.TemporaryDirectory(prefix="fitbaus-narrator-") as directory:
        source = Path(directory) / "source.pdf"
        source.write_bytes(raw)
        info = run_pdf_tool("pdfinfo", [str(source)], 65536).decode("utf-8", errors="replace")
        page_field = pdf_field(info, "Pages")
        if not page_field.isascii() or not page_field.isdecimal() or len(page_field) > 5:
            raise SourcePreparationError("Invalid PDF page count")
        pages = int(page_field)
        if not 1 <= pages <= MAX_SECTIONS:
            raise SourcePreparationError("PDF page count exceeds limit")
        if pdf_field(info, "Encrypted") != "no":
            raise SourcePreparationError("Encrypted PDFs are unsupported")
        version = run_pdf_tool("pdftotext", ["-v"], 4096, version=True)
        first = version.decode("ascii", errors="replace").splitlines()
        if not first or not re.fullmatch(r"pdftotext version [0-9][0-9A-Za-z.\-]*", first[0]):
            raise SourcePreparationError("Unrecognized PDF extraction tool version")
        extracted = run_pdf_tool("pdftotext", ["-enc", "UTF-8", "-eol", "unix", str(source), "-"],
                                 MAX_TEXT_BYTES + MAX_SECTIONS)
    try:
        text = extracted.decode("utf-8")
    except UnicodeError:
        raise SourcePreparationError("PDF extraction returned invalid UTF-8") from None
    if "\x00" in text:
        raise SourcePreparationError("PDF extraction returned invalid text")
    rows = text.split("\f")
    if len(rows) != pages + 1 or rows[-1] != "":
        raise SourcePreparationError("PDF extraction page boundaries do not match metadata")
    sections = []
    for index, page in enumerate(rows[:-1]):
        page = page.strip()
        findings = {"reading_order_review": 1}
        if not page:
            findings["no_extractable_text"] = 1
        sections.append(section(index, {"page": index + 1}, page, findings))
    return manifest(raw, "pdf", None, None, sections,
                    extraction={"engine": first[0], "reading_order": "page",
                                "limitations": ["Selectable text only; OCR not performed",
                                                "Reading order, page headers, equations and figures require review"]})


def prepare_source(path):
    path = Path(path)
    kind = path.suffix.lower()
    if kind not in (".epub", ".pdf"):
        raise SourcePreparationError("Only EPUB and PDF inputs are supported")
    raw = source_bytes(path)
    return prepare_epub(raw) if kind == ".epub" else prepare_pdf(raw)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Prepare a local ebook reading-order manifest; no synthesis")
    parser.add_argument("source", type=Path)
    args = parser.parse_args(argv)
    try:
        result = prepare_source(args.source)
    except (SourcePreparationError, OSError) as error:
        print(str(error) if isinstance(error, SourcePreparationError) else "Local source preparation failed",
              file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
