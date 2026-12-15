import argparse
from collections import Counter
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import selectors
import signal
import subprocess
import sys
import tempfile
import threading
import time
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
OCR_TIMEOUT = 3600
MAX_OCR_BYTES = 256 * 1024 * 1024
MAX_OCR_LOG_BYTES = 1024 * 1024
OCR_JOBS = 2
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


def visible_xhtml(node):
    local = node.tag.removeprefix(XHTML)
    return ("hidden" not in node.attrib and node.get("aria-hidden") != "true"
            and node.tag.startswith(XHTML) and local not in VISUAL and local not in EXCLUDED)


def xhtml_paragraphs(body, *, replacements=None):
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
            pieces.append(replacements.get(node, node.text) if replacements is not None else node.text)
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


def prepare_epub(raw, *, note_references=False):
    from . import narrator_notes

    stream = io.BytesIO(raw)
    note_documents = []
    note_candidates = note_targets = 0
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
                if note_references:
                    candidates, targets = narrator_notes.document_evidence(
                        root, body, text, path, xhtml_paragraphs, visible_xhtml, BLOCK_TAGS)
                    note_candidates += len(candidates)
                    note_targets += len(targets)
                    if max(note_candidates, note_targets) > narrator_notes.MAX_REFERENCES:
                        raise narrator_notes.NoteEvidenceError("EPUB note reference or target limit exceeded")
                    note_documents.append((index, path, candidates, targets))
    except (EpubError, narrator_notes.NoteEvidenceError) as error:
        raise SourcePreparationError(str(error)) from None
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, NotImplementedError):
        raise SourcePreparationError("Invalid or unsupported EPUB archive") from None
    extraction = {"engine": "fitbaus-epub", "reading_order": "spine",
                  "limitations": ["CSS visibility and complex layout not evaluated",
                                  "visual and excluded elements require review"]}
    if note_references:
        try:
            extraction["note_references"] = narrator_notes.checked_evidence(
                narrator_notes.resolve_evidence(note_documents), sections)
        except narrator_notes.NoteEvidenceError as error:
            raise SourcePreparationError(str(error)) from None
    return manifest(raw, "epub", inventory["title"], inventory["creator"], sections, extraction=extraction)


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


def pdf_sections(raw):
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
    return sections, first[0]


def prepare_pdf(raw):
    sections, engine = pdf_sections(raw)
    return manifest(raw, "pdf", None, None, sections,
                    extraction={"engine": engine, "reading_order": "page",
                                "limitations": ["Selectable text only; OCR not performed",
                                                "Reading order, page headers, equations and figures require review"]})


def run_ocr_tool(executable, arguments, directory, *, timeout=OCR_TIMEOUT, output=None):
    if sys.platform != "linux":
        raise SourcePreparationError("OCR preparation requires Linux or WSL2")
    command = shutil.which(executable)
    if command is None:
        raise SourcePreparationError("OCR preparation requires OCRmyPDF 17.x and Tesseract on PATH")
    deadline = time.monotonic() + timeout
    log = bytearray()
    try:
        process = subprocess.Popen([command, *arguments], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   cwd=directory, start_new_session=True,
                                   env={**os.environ, "LC_ALL": "C", "LANG": "C",
                                        "TMPDIR": str(directory), "OMP_THREAD_LIMIT": "1"})
    except OSError:
        raise SourcePreparationError("Cannot start OCR tool") from None
    success = False
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SourcePreparationError("OCR preparation timed out")
                if output is not None and output.exists() and output.stat().st_size > MAX_OCR_BYTES:
                    raise SourcePreparationError("OCR derivative exceeds size limit")
                if not selector.select(min(remaining, 0.5)):
                    continue
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                if len(log) + len(chunk) > MAX_OCR_LOG_BYTES:
                    raise SourcePreparationError("OCR diagnostics exceed size limit")
                log.extend(chunk)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SourcePreparationError("OCR preparation timed out")
        try:
            status = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            raise SourcePreparationError("OCR preparation timed out") from None
        if status:
            raise SourcePreparationError(f"OCR tool failed (exit {status})")
        success = True
        return bytes(log)
    finally:
        if not success:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.stdout.close()
        process.wait()


def prepare_pdf_ocr(raw, language="eng"):
    if (not isinstance(language, str) or len(language) > 63
            or not re.fullmatch(r"[a-zA-Z0-9_]+(?:\+[a-zA-Z0-9_]+)*", language)):
        raise SourcePreparationError("Invalid OCR language selection")
    original, engine = pdf_sections(raw)
    with tempfile.TemporaryDirectory(prefix="fitbaus-narrator-ocr-") as temporary:
        directory = Path(temporary).resolve()
        source = directory / "source.pdf"
        output = directory / "searchable.pdf"
        source.write_bytes(raw)
        version = run_ocr_tool("ocrmypdf", ["--version"], directory, timeout=30).decode("ascii", errors="replace").strip()
        if not re.fullmatch(r"17\.\d+\.\d+", version):
            raise SourcePreparationError("OCR preparation requires OCRmyPDF 17.x")
        tesseract = run_ocr_tool("tesseract", ["--version"], directory, timeout=30).decode("ascii", errors="replace").splitlines()
        if not tesseract or not re.fullmatch(r"tesseract [0-9][0-9A-Za-z.+~\-]*", tesseract[0]):
            raise SourcePreparationError("Unrecognized Tesseract version")
        run_ocr_tool("ocrmypdf", ["--mode", "skip", "--ocr-engine", "tesseract",
                     "--output-type", "pdf", "--optimize", "0", "--rotate-pages", "--deskew",
                     "--jobs", str(OCR_JOBS), "--language", language,
                     str(source), str(output)], directory, output=output)
        try:
            with output.open("rb") as stream:
                derivative = stream.read(MAX_OCR_BYTES + 1)
        except OSError:
            raise SourcePreparationError("OCR derivative is unavailable") from None
        if not derivative or len(derivative) > MAX_OCR_BYTES:
            raise SourcePreparationError("OCR derivative is empty or exceeds size limit")
        recovered, derivative_engine = pdf_sections(derivative)
    if len(recovered) != len(original) or engine != derivative_engine:
        raise SourcePreparationError("OCR derivative page count or extraction engine changed")
    sections = []
    native_pages = recovered_pages = unresolved_pages = 0
    for before, after in zip(original, recovered):
        findings = dict(after["findings"])
        if before["text"]:
            if before["text"] != after["text"]:
                raise SourcePreparationError("OCR derivative changed existing native page text")
            findings["native_text_preserved"] = 1
            native_pages += 1
        elif after["text"]:
            findings["ocr_text_review"] = 1
            recovered_pages += 1
        else:
            findings["ocr_no_extractable_text"] = 1
            unresolved_pages += 1
        sections.append(section(after["index"], after["locator"], after["text"], findings))
    return manifest(raw, "pdf", None, None, sections,
                    extraction={"engine": engine, "reading_order": "page",
                                "ocr": {"engine": "ocrmypdf", "version": version,
                                        "recognizer": tesseract[0], "language": language,
                                        "mode": "skip", "rotate_pages": True, "deskew": True,
                                        "optimize": 0, "jobs": OCR_JOBS,
                                        "derivative_sha256": sha(derivative),
                                        "derivative_bytes": len(derivative),
                                        "native_pages": native_pages, "recovered_pages": recovered_pages,
                                        "unresolved_pages": unresolved_pages},
                                "limitations": ["OCR accuracy and reading order require human review",
                                                "Pages containing existing text may still contain unrecognized images",
                                                "Reading order, page headers, equations and figures require review"]})


def prepare_source(path, *, ocr=False, ocr_language="eng", note_references=False):
    path = Path(path)
    kind = path.suffix.lower()
    if kind not in (".epub", ".pdf"):
        raise SourcePreparationError("Only EPUB and PDF inputs are supported")
    if note_references and kind != ".epub":
        raise SourcePreparationError("Note reference evidence is supported only for EPUB inputs")
    if ocr and kind != ".pdf":
        raise SourcePreparationError("OCR is supported only for PDF inputs")
    if not ocr and ocr_language != "eng":
        raise SourcePreparationError("OCR language requires --ocr")
    raw = source_bytes(path)
    if kind == ".epub":
        return prepare_epub(raw, note_references=True) if note_references else prepare_epub(raw)
    return prepare_pdf_ocr(raw, ocr_language) if ocr else prepare_pdf(raw)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Prepare a local ebook reading-order manifest; no synthesis")
    parser.add_argument("source", type=Path)
    parser.add_argument("--ocr", action="store_true", help="Use local OCRmyPDF for PDF pages without text (Linux/WSL2)")
    parser.add_argument("--ocr-language", default="eng", help="Installed Tesseract language pack(s), e.g. eng+ara")
    parser.add_argument("--note-references", action="store_true", help="Collect explicit EPUB note-reference spans without removing text")
    args = parser.parse_args(argv)
    try:
        result = prepare_source(args.source, ocr=args.ocr, ocr_language=args.ocr_language,
                                note_references=args.note_references)
    except (SourcePreparationError, OSError) as error:
        print(str(error) if isinstance(error, SourcePreparationError) else "Local source preparation failed",
              file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
