import copy
import io
import unittest
import zipfile

from transcriber.enrichment.epub_inventory import EpubError, archive_members
from transcriber.narrator_epub_sections import MODE, MODE_V3, logical_epub, read_ncx
from transcriber.narrator_source import prepare_epub
from transcriber.narrator_synthesis import SynthesisError, checked_source, seal
from transcriber.workbench.audiobook import epub_presentation
from transcriber.workbench.narrator import (
    MAX_SECTION_CHARS, NarratorUIError, audiobook_plan, selected_section, source_summary,
)


def fixture(body, *, nav=None, ncx=None, second=None, ncx_doctype=""):
    raw = io.BytesIO()
    entries = '<item id="main" href="main.xhtml" media-type="application/xhtml+xml"/>'
    order = '<itemref idref="main"/>'
    if second is not None:
        entries += '<item id="second" href="second.xhtml" media-type="application/xhtml+xml"/>'
        order += '<itemref idref="second"/>'
    if nav is not None:
        entries += '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
    if ncx is not None:
        entries += '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
    version = "3.0" if nav is not None or ncx is None else "2.0"
    toc = ' toc="ncx"' if ncx is not None else ""
    opf = (f'<package xmlns="http://www.idpf.org/2007/opf" version="{version}">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Fixture</dc:title></metadata>'
           f'<manifest>{entries}</manifest><spine{toc}>{order}</spine></package>')
    container = ('<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                 '<rootfile full-path="OEBPS/book.opf" media-type="application/oebps-package+xml"/>'
                 '</rootfiles></container>')
    def html(value):
        return ('<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
                f'<body>{value}</body></html>')
    with zipfile.ZipFile(raw, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("OEBPS/book.opf", opf)
        archive.writestr("OEBPS/main.xhtml", html(body))
        if second is not None:
            archive.writestr("OEBPS/second.xhtml", html(second))
        if nav is not None:
            archive.writestr("OEBPS/nav.xhtml", html('<nav epub:type="toc"><ol>' + nav + '</ol></nav>'))
        if ncx is not None:
            archive.writestr("OEBPS/toc.ncx", ncx_doctype + '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/">'
                             '<navMap>' + ncx + '</navMap></ncx>')
    return raw.getvalue()


class LogicalEpubTests(unittest.TestCase):
    def assert_lossless(self, raw, logical):
        legacy = prepare_epub(raw)
        checked_source(logical)
        self.assertEqual(logical["word_count"], legacy["word_count"])
        self.assertEqual(logical["text_bytes"], legacy["text_bytes"])
        for row in legacy["sections"]:
            parts = [r["text"] for r in logical["sections"]
                     if r["locator"]["spine_index"] == row["index"]]
            self.assertEqual("".join(parts), row["text"])
        self.assertEqual(logical_epub(raw), logical)

    def test_chapter_followed_by_large_notes_same_document(self):
        raw = fixture('<h1 id="c27">27</h1><h2>A deficit of deliberation</h2><p>Actual chapter.</p>'
                      '<h1>Notes</h1><p>Editorial explanation.</p><h2>Chapter 1: Background</h2>'
                      '<p>' + "Reference words. " * 9000 + '</p>',
                      nav='<li><a href="main.xhtml#c27">27</a></li>')
        legacy = prepare_epub(raw)
        logical = logical_epub(raw)
        self.assertEqual(len(legacy["sections"]), 1)
        self.assertEqual(logical["extraction"]["reading_order"], MODE)
        self.assertEqual(len(logical["sections"]), 2)
        self.assert_lossless(raw, logical)
        titles, _ = epub_presentation(raw, logical)
        self.assertEqual(titles, {0: "27. A deficit of deliberation", 1: "Notes"})
        summary = source_summary(logical, titles)["sections"]
        self.assertEqual([r["back_matter"] for r in summary], [False, True])
        self.assertTrue(summary[0]["preview_eligible"])
        self.assertTrue(summary[1]["eligible"])
        self.assertFalse(summary[1]["preview_eligible"])
        self.assertGreater(len(logical["sections"][1]["text"]), MAX_SECTION_CHARS)
        self.assertNotIn("Reference words.", logical["sections"][0]["text"])
        self.assertEqual(prepare_epub(raw), legacy)
        review, plan = audiobook_plan(logical, {"manifest_sha256": logical["manifest_sha256"],
                                               "sections": [0], "reviewed": True, "license": True})
        self.assertEqual(plan["omitted_sections"], [1])
        self.assertEqual(review["sections"][1]["decision"], "omit")
        with self.assertRaises(NarratorUIError):
            selected_section(logical, logical["manifest_sha256"], 1)

    def test_epub2_fragment_boundaries_and_reading_order(self):
        ncx = ('<navPoint id="b"><navLabel><text>Second</text></navLabel><content src="main.xhtml#b"/></navPoint>'
               '<navPoint id="a"><navLabel><text>First</text></navLabel><content src="main.xhtml#a"/></navPoint>')
        raw = fixture('<h1 id="a">First</h1><p>First text.</p><h1 id="b">Second</h1><p>Second text.</p>',
                      ncx=ncx, second="<p>Continuation file.</p>")
        logical = logical_epub(raw)
        self.assert_lossless(raw, logical)
        self.assertEqual(len(logical["sections"]), 3)
        self.assertEqual([r["locator"]["spine_index"] for r in logical["sections"]], [0, 0, 1])
        self.assertEqual(epub_presentation(raw, logical)[0], {0: "First", 1: "Second"})

    def test_unsafe_and_duplicate_anchors_do_not_cut_prose(self):
        raw = fixture('<p>Before <span id="mid">middle</span> after.</p>'
                      '<h1 id="dup">Duplicate</h1><p id="dup">Other.</p>',
                      nav='<li><a href="main.xhtml#mid">Unsafe</a></li>'
                          '<li><a href="main.xhtml#dup">Ambiguous</a></li>'
                          '<li><a href="https://invalid.test/#dup">External</a></li>')
        logical = logical_epub(raw)
        self.assert_lossless(raw, logical)
        self.assertEqual(len(logical["sections"]), 1)

    def test_notes_heading_inside_chapter_not_silently_excluded_when_navigation_continues(self):
        raw = fixture('<h1 id="a">First</h1><p>First text.</p><h2>Notes</h2><p>More text.</p>'
                      '<h1 id="b">Second</h1><p>Second text.</p>',
                      nav='<li><a href="main.xhtml#a">First</a></li><li><a href="main.xhtml#b">Second</a></li>')
        logical = logical_epub(raw)
        self.assert_lossless(raw, logical)
        self.assertEqual(len(logical["sections"]), 2)
        self.assertFalse(any(row["back_matter"] for row in logical["extraction"]["logical_sections"]))
        self.assertIn("More text.", logical["sections"][0]["text"])

    def test_standard_ncx_doctype_and_format_characters_preserve_v2_identity(self):
        entries = "".join(f'<navPoint id="{key}"><navLabel><text>{title}</text></navLabel>'
                          f'<content src="main.xhtml#{key}"/></navPoint>'
                          for key, title in (("c", "27. Last chapter"), ("e", "Epilogue"),
                                             ("n", "Notes"), ("a", "Acknowledgements")))
        doctype = ('<!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" '
                   '"http://www.daisy.org/z3986/2005/ncx-2005-1.dtd">\n')
        raw = fixture('<h2 id="c"><a id="c2">\u200c</a>27</h2><p>Chapter text.</p>'
                      '<div>\u200c</div><h2 id="e">\u200cEpilogue</h2><p>Closing text.</p>'
                      '<div>\u200c</div><h2 id="n">\u200cNotes</h2><p>Note body.</p>'
                      '<h2 id="a">\u200cAcknowledgements</h2><p>Thanks.</p>',
                      ncx=entries, ncx_doctype=doctype)
        legacy = prepare_epub(raw)
        old = logical_epub(raw)
        self.assertEqual(len(old["sections"]), 1)
        new = logical_epub(raw, mode=MODE_V3)
        checked_source(new)
        self.assertEqual(new["extraction"]["reading_order"], MODE_V3)
        self.assertEqual([r["title"] for r in new["extraction"]["logical_sections"]],
                         ["27. Last chapter", "Epilogue", "Notes", "Acknowledgements"])
        self.assertEqual([r["back_matter"] for r in new["extraction"]["logical_sections"]],
                         [False, False, True, True])
        self.assertEqual("".join(r["text"] for r in new["sections"]), legacy["sections"][0]["text"])
        self.assertIn("\u200cNotes", new["sections"][2]["text"])
        self.assertEqual(new["word_count"], legacy["word_count"])
        self.assertEqual(new, logical_epub(raw, mode=MODE_V3))
        self.assertEqual(old, logical_epub(raw, mode=MODE))
        self.assertNotEqual(old["manifest_sha256"], new["manifest_sha256"])

    def test_v3_heading_fallback_normalizes_only_metadata(self):
        raw = fixture('<h1>Last chapter</h1><p>Text.</p><h2>\u200cNotes</h2><p>Reference.</p>')
        legacy = prepare_epub(raw)
        new = logical_epub(raw, mode=MODE_V3)
        self.assertEqual(len(new["sections"]), 2)
        self.assertEqual(new["extraction"]["logical_sections"][1],
                         {"title": "Notes", "back_matter": True})
        self.assertEqual("".join(r["text"] for r in new["sections"]), legacy["sections"][0]["text"])

    def test_ncx_rejects_arbitrary_external_and_internal_dtds(self):
        for declaration, contents in (
            ('<!DOCTYPE ncx SYSTEM "https://invalid.test/arbitrary.dtd">', ""),
            ('<!DOCTYPE ncx SYSTEM "file:///private/local.dtd">', ""),
            ('<!DOCTYPE ncx [<!ENTITY e SYSTEM "file:///private/local.txt">]>', "&e;"),
            ('<!DOCTYPE ncx SYSTEM "http://www.daisy.org/z3986/2005/ncx-2005-1.dtd" '
             '[<!ENTITY e "replacement">]>', "&e;"),
            ('<!DOCTYPE ncx SYSTEM "http://www.daisy.org/z3986/2005/ncx-2005-1.dtd">', "&unknown;"),
        ):
            with self.subTest(declaration=declaration), zipfile.ZipFile(io.BytesIO(
                    fixture("<p>Text.</p>", ncx=contents, ncx_doctype=declaration))) as archive:
                with self.assertRaises(EpubError):
                    read_ncx(archive, archive_members(archive), "OEBPS/toc.ncx")

    def test_resealed_invalid_ranges_refused(self):
        raw = fixture('<h1 id="a">First</h1><p>Text.</p><h1>Notes</h1><p>References.</p>',
                      nav='<li><a href="main.xhtml#a">First</a></li>')
        logical = logical_epub(raw)
        self.assertEqual(len(logical["sections"]), 2)
        invalid = copy.deepcopy(logical)
        invalid["sections"][1]["locator"]["start_char"] += 1
        invalid = seal({k: v for k, v in invalid.items() if k != "manifest_sha256"}, "manifest_sha256")
        with self.assertRaises(SynthesisError):
            checked_source(invalid)


if __name__ == "__main__":
    unittest.main()
