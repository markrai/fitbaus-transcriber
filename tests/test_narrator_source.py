import hashlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from transcriber.narrator_source import (
    SourcePreparationError, prepare_epub, prepare_pdf, prepare_pdf_ocr, prepare_source, section, sha,
)


CONTAINER = '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'


def epub(documents):
    stream = io.BytesIO()
    entries = "".join(f'<item id="s{i}" href="s{i}.xhtml" media-type="application/xhtml+xml"/>' for i in range(len(documents)))
    spine = "".join(f'<itemref idref="s{i}" linear="{linear}"/>' for i, (_, linear) in enumerate(documents))
    opf = ('<package xmlns="http://www.idpf.org/2007/opf" version="3.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
           '<dc:title>Test Book</dc:title><dc:creator>Test Author</dc:creator></metadata><manifest>' + entries +
           '</manifest><spine>' + spine + '</spine></package>')
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(zipfile.ZipInfo("mimetype", date_time=(2000, 1, 1, 0, 0, 0)), "application/epub+zip")
        archive.writestr(zipfile.ZipInfo("META-INF/container.xml", date_time=(2000, 1, 1, 0, 0, 0)), CONTAINER)
        archive.writestr(zipfile.ZipInfo("OEBPS/book.opf", date_time=(2000, 1, 1, 0, 0, 0)), opf)
        for index, (body, _) in enumerate(documents):
            archive.writestr(zipfile.ZipInfo(f"OEBPS/s{index}.xhtml", date_time=(2000, 1, 1, 0, 0, 0)), '<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml"><body>' + body + '</body></html>')
    return stream.getvalue()


def pdf_fixture():
    stream = b"BT /F1 12 Tf 30 150 Td (A real PDF page.) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Resources << >> >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    raw = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(raw))
        raw.extend(str(index).encode() + b" 0 obj\n" + obj + b"\nendobj\n")
    xref = len(raw)
    raw.extend(b"xref\n0 7\n0000000000 65535 f \n")
    for offset in offsets[1:]:
        raw.extend(f"{offset:010d} 00000 n \n".encode())
    raw.extend(f"trailer\n<< /Size 7 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(raw)


class NarratorSourceTests(unittest.TestCase):
    def test_epub_order_punctuation_inline_and_provenance(self):
        raw = epub([("<h1>Chapter One</h1><p>Hello, <em>world</em>! &amp; 42.</p><aside><p>Aside text.</p></aside>", "yes"),
                    ("<p>Nonlinear material</p>", "no"),
                    ("<p>Second chapter.</p><figure><img src='cover.png'/><figcaption>A caption.</figcaption></figure>", "yes")])
        result = prepare_epub(raw)
        self.assertEqual(result["title"], "Test Book")
        self.assertEqual(result["author"], "Test Author")
        self.assertEqual(result["source_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(result["sections"][0]["text"], "Chapter One\n\nHello, world! & 42.\n\nAside text.")
        self.assertEqual(result["sections"][1]["findings"], {"nonlinear_spine_entry": 1})
        self.assertEqual(result["sections"][2]["text"], "Second chapter.\n\nA caption.")
        self.assertEqual(result["sections"][2]["findings"], {"visual_or_foreign_element": 1})
        for row in result["sections"]:
            self.assertEqual(row["text_sha256"], sha(row["text"].encode("utf-8")))
        self.assertTrue(result["review_required"])
        self.assertFalse(result["synthesis_qualified"])
        value = {k: v for k, v in result.items() if k != "manifest_sha256"}
        self.assertEqual(result["manifest_sha256"], sha(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")))
        self.assertEqual(result, prepare_epub(raw))

    def test_hidden_script_math_and_layout_are_explicit(self):
        result = prepare_epub(epub([("<p>A<span hidden='hidden'>secret</span> B<script>bad()</script> C.</p>"
                                    "<math xmlns='http://www.w3.org/1998/Math/MathML'><mi>x</mi></math>"
                                    "<table><tr><td>Cell</td></tr></table>", "yes")]))
        row = result["sections"][0]
        self.assertEqual(row["text"], "A B C.\n\nCell")
        self.assertEqual(row["findings"], {"excluded_element_script": 1, "hidden_element": 1,
                                         "layout_review_table": 1, "visual_or_foreign_element": 1})

    def test_empty_or_invalid_epub_rejected(self):
        for raw in (b"not a zip", epub([("<img src='x'/>", "yes")]), epub([("<p>Unclosed", "yes")])):
            with self.subTest(raw=raw[:12]):
                with self.assertRaises(SourcePreparationError):
                    prepare_epub(raw)

    def test_pdf_page_manifest_and_blank_page_review(self):
        raw = b"%PDF-1.4\nsynthetic input"
        with patch("transcriber.narrator_source.run_pdf_tool", side_effect=[
            b"Pages: 3\nEncrypted: no\n", b"pdftotext version 25.01.0\n",
            b"First page.\n\f\fThird page.\n\f",
        ]) as tool:
            result = prepare_pdf(raw)
        self.assertEqual([row["locator"]["page"] for row in result["sections"]], [1, 2, 3])
        self.assertEqual([row["text"] for row in result["sections"]], ["First page.", "", "Third page."])
        self.assertEqual(result["sections"][1]["findings"]["no_extractable_text"], 1)
        self.assertTrue(result["review_required"])
        self.assertFalse(result["synthesis_qualified"])
        self.assertEqual(tool.call_count, 3)

    def test_pdf_encryption_missing_pages_and_invalid_text_rejected(self):
        for responses in (
            [b"Pages: 1\nEncrypted: yes\n"],
            [b"Pages: 99999\nEncrypted: no\n"],
            [b"Pages: 2\nEncrypted: no\n", b"pdftotext version 25.01.0\n", b"One\f"],
            [b"Pages: 1\nEncrypted: no\n", b"pdftotext version 25.01.0\n", b"\f"],
            [b"Pages: 1\nEncrypted: no\n", b"pdftotext version 25.01.0\n", b"\xff\f"],
        ):
            with self.subTest(responses=responses), patch("transcriber.narrator_source.run_pdf_tool", side_effect=responses):
                with self.assertRaises(SourcePreparationError):
                    prepare_pdf(b"%PDF-1.4\nsynthetic input")

    @unittest.skipUnless(shutil.which("pdfinfo") and shutil.which("pdftotext"), "Optional Poppler tools unavailable")
    def test_real_pdf_extracts_text_and_retains_blank_page(self):
        result = prepare_pdf(pdf_fixture())
        self.assertEqual(result["sections"][0]["text"], "A real PDF page.")
        self.assertEqual(result["sections"][1]["text"], "")
        self.assertEqual(result["sections"][1]["findings"]["no_extractable_text"], 1)

    def test_file_dispatch_and_unsupported_extension(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "book.EPUB"
            raw = epub([("<p>Text.</p>", "yes")])
            path.write_bytes(raw)
            self.assertEqual(prepare_source(path)["source_sha256"], sha(raw))
            self.assertEqual(path.read_bytes(), raw)
            with self.assertRaises(SourcePreparationError):
                prepare_source(path.with_suffix(".txt"))

    def test_missing_optional_pdf_tools_fail_closed(self):
        with patch("transcriber.narrator_source.shutil.which", return_value=None):
            with self.assertRaisesRegex(SourcePreparationError, "Poppler"):
                prepare_pdf(b"%PDF-1.4\nsynthetic input")


class NarratorOcrTests(unittest.TestCase):
    def prepare(self, before, after, *, version=b"17.15.1", language="eng", derivative=b"%PDF-1.4\nOCR derivative"):
        raw = b"%PDF-1.4\noriginal"
        def rows(texts):
            return [section(i, {"page": i + 1}, text, {"reading_order_review": 1, **({"no_extractable_text": 1} if not text else {})})
                    for i, text in enumerate(texts)]
        calls = []

        def tool(executable, arguments, directory, **kwargs):
            calls.append((executable, arguments))
            if arguments == ["--version"]:
                return version if executable == "ocrmypdf" else b"tesseract 5.5.0\n"
            self.assertEqual(Path(arguments[-2]).read_bytes(), raw)
            self.assertNotEqual(arguments[-2], arguments[-1])
            Path(arguments[-1]).write_bytes(derivative)
            return b"ordinary OCR diagnostics"

        with patch("transcriber.narrator_source.pdf_sections", side_effect=[
            (rows(before), "pdftotext version 25.01.0"),
            (rows(after), "pdftotext version 25.01.0"),
        ]), patch("transcriber.narrator_source.run_ocr_tool", side_effect=tool):
            result = prepare_pdf_ocr(raw, language)
        self.assertFalse(Path(calls[-1][1][-1]).exists())
        self.assertEqual(result["source_sha256"], sha(raw))
        self.assertEqual(result["extraction"]["ocr"]["derivative_sha256"], sha(derivative))
        self.assertIn("--mode", calls[-1][1])
        self.assertIn("skip", calls[-1][1])
        self.assertIn(language, calls[-1][1])
        self.assertNotIn("force", calls[-1][1])
        return result

    def test_mixed_pdf_preserves_native_text_and_marks_ocr_recovery(self):
        result = self.prepare(["Native text.", "", ""], ["Native text.", "Recovered words.", ""])
        self.assertEqual(result["extraction"]["ocr"]["native_pages"], 1)
        self.assertEqual(result["extraction"]["ocr"]["recovered_pages"], 1)
        self.assertEqual(result["extraction"]["ocr"]["unresolved_pages"], 1)
        self.assertEqual(result["sections"][0]["findings"]["native_text_preserved"], 1)
        self.assertEqual(result["sections"][1]["findings"]["ocr_text_review"], 1)
        self.assertEqual(result["sections"][2]["findings"]["ocr_no_extractable_text"], 1)
        self.assertTrue(result["review_required"])
        self.assertFalse(result["synthesis_qualified"])

    def test_scanned_only_pdf_is_admitted_after_recognition(self):
        result = self.prepare(["", ""], ["First page.", "Second page."], language="eng+ara")
        self.assertEqual(result["word_count"], 4)
        self.assertEqual(result["extraction"]["ocr"]["recovered_pages"], 2)
        self.assertEqual(result["extraction"]["ocr"]["language"], "eng+ara")

    def test_changed_native_text_and_page_count_fail_closed(self):
        for before, after in ((["Native."], ["Changed."]), (["", ""], ["Recovered."]),
                              ([""], [""])):
            with self.subTest(before=before, after=after), self.assertRaises(SourcePreparationError):
                self.prepare(before, after)

    def test_version_and_language_are_admitted_explicitly(self):
        with self.assertRaisesRegex(SourcePreparationError, "17.x"):
            self.prepare([""], ["Text."], version=b"16.0.0")
        for language in ("", "--force-ocr", "eng;command", "eng++ara"):
            with self.subTest(language=language), self.assertRaisesRegex(SourcePreparationError, "language"):
                prepare_pdf_ocr(b"%PDF-1.4", language)

    def test_ocr_is_opt_in_and_pdf_only(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf = Path(directory) / "book.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            with patch("transcriber.narrator_source.prepare_pdf", return_value={"native": True}) as native, \
                 patch("transcriber.narrator_source.prepare_pdf_ocr", return_value={"ocr": True}) as ocr:
                self.assertEqual(prepare_source(pdf), {"native": True})
                self.assertEqual(prepare_source(pdf, ocr=True, ocr_language="eng+ara"), {"ocr": True})
                native.assert_called_once_with(b"%PDF-1.4")
                ocr.assert_called_once_with(b"%PDF-1.4", "eng+ara")
            with self.assertRaises(SourcePreparationError):
                prepare_source(pdf.with_suffix(".epub"), ocr=True)
            with self.assertRaises(SourcePreparationError):
                prepare_source(pdf, ocr_language="ara")
            self.assertEqual(pdf.read_bytes(), b"%PDF-1.4")


if __name__ == "__main__":
    unittest.main()
