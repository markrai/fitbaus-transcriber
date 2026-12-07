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
    SourcePreparationError, prepare_epub, prepare_pdf, prepare_source, sha,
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
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("META-INF/container.xml", CONTAINER)
        archive.writestr("OEBPS/book.opf", opf)
        for index, (body, _) in enumerate(documents):
            archive.writestr(f"OEBPS/s{index}.xhtml", '<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml"><body>' + body + '</body></html>')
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


if __name__ == "__main__":
    unittest.main()
