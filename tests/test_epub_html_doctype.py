import io
import unittest
import zipfile

from transcriber.enrichment.epub_alignment import read_sections
from transcriber.enrichment.epub_assets import extract_assets
from transcriber.enrichment.epub_inventory import EpubError, archive_members, read_xml, inspect_epub


XHTML = '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>One &amp; two.</p></body></html>'
MEMBER = "OEBPS/xhtml/01_cover.xhtml"
CONTAINER = '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
OPF = '<package xmlns="http://www.idpf.org/2007/opf" version="3.0"><manifest><item id="cover" href="xhtml/01_cover.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="cover"/></spine></package>'


def epub(document, *, container=CONTAINER, opf=OPF):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("OEBPS/book.opf", opf)
        archive.writestr(MEMBER, document)
    stream.seek(0)
    return stream


def parse(document, *, allow_html_doctype=False):
    with zipfile.ZipFile(epub(document)) as archive:
        return read_xml(archive, archive_members(archive), MEMBER, allow_html_doctype=allow_html_doctype)


class EpubDoctypeTests(unittest.TestCase):
    def test_bare_html5_doctype_through_both_enrichment_paths(self):
        for declaration in ("<!DOCTYPE html>", "<!DOCTYPE\t html \n>", "<!DOCTYPE\r\nhtml>"):
            with self.subTest(declaration=declaration):
                document = '<?xml version="1.0" encoding="UTF-8"?>\n' + declaration + XHTML
                inventory, sections = read_sections(epub(document))
                self.assertEqual(inventory["spine_count"], 1)
                self.assertEqual(sections[0].words, ("one", "two"))
                assets = extract_assets(epub(document))
                self.assertEqual(assets["unique_asset_count"], 0)

    def test_no_doctype_and_builtin_entities_remain_supported(self):
        root = parse(XHTML)
        self.assertEqual("".join(root.itertext()), "One & two.")
        self.assertEqual(parse(b"\xef\xbb\xbf" + XHTML.encode()).tag, root.tag)

    def test_comments_and_cdata_are_not_declarations(self):
        document = '<!-- <!DOCTYPE html SYSTEM "file:///forbidden"> <!ENTITY x "x"> -->' + XHTML.replace(
            "One &amp; two.", '<![CDATA[<!DOCTYPE html> <!ENTITY x "x">]]>')
        root = parse(document)
        self.assertEqual("".join(root.itertext()), '<!DOCTYPE html> <!ENTITY x "x">')

    def test_metadata_keeps_strict_policy(self):
        with self.assertRaisesRegex(EpubError, "DTD and entities are unsupported.*META-INF/container.xml"):
            inspect_epub(epub(XHTML, container="<!DOCTYPE html>" + CONTAINER))
        with self.assertRaisesRegex(EpubError, "DTD and entities are unsupported.*OEBPS/book.opf"):
            inspect_epub(epub(XHTML, opf="<!DOCTYPE html>" + OPF))
        with self.assertRaisesRegex(EpubError, "DTD and entities are unsupported"):
            parse("<!DOCTYPE html>" + XHTML)
        with self.assertRaisesRegex(EpubError, "HTML DOCTYPE requires an XHTML document"):
            parse('<!DOCTYPE html><svg xmlns="http://www.w3.org/2000/svg"/>', allow_html_doctype=True)

    def test_reject_non_bare_doctypes_and_entity_definitions(self):
        for declaration in (
            '<!DOCTYPE html SYSTEM "file:///never-read">',
            '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" "https://example.invalid/xhtml.dtd">',
            '<!DOCTYPE html SYSTEM "">',
            '<!DOCTYPE html PUBLIC "" "">',
            '<!DOCTYPE html []>',
            '<!DOCTYPE html [<!-- empty -->]>',
            '<!DOCTYPE html [<!ENTITY x "text">]>',
            '<!DOCTYPE html [<!ENTITY x SYSTEM "file:///never-read">]>',
            '<!DOCTYPE html [<!ENTITY % x SYSTEM "https://example.invalid/dtd">%x;]>',
            '<!DOCTYPE html [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>',
            '<!DOCTYPE html [<!ENTITY x "&x;">]>',
            '<!DOCTYPE svg>',
        ):
            with self.subTest(declaration=declaration):
                with self.assertRaisesRegex(EpubError, "DTD and entities are unsupported.*01_cover.xhtml"):
                    parse(declaration + XHTML, allow_html_doctype=True)

    def test_malformed_xml_and_unknown_entities_fail(self):
        for document in (
            "<!doctype html>" + XHTML,
            "<!DOCTYPE html" + XHTML,
            "<!DOCTYPE html><!DOCTYPE html>" + XHTML,
            "<!ENTITY x 'text'>" + XHTML,
            "<!DOCTYPE html>" + XHTML.replace("One &amp; two.", "&nbsp;"),
            "<!DOCTYPE html>" + XHTML.replace("One &amp; two.", "\x00"),
            "<!DOCTYPE html>" + XHTML.replace("</body>", ""),
            b"\xff",
        ):
            with self.subTest(document=document):
                with self.assertRaisesRegex(EpubError, "01_cover.xhtml"):
                    parse(document, allow_html_doctype=True)

    def test_node_and_byte_limits_remain(self):
        document = '<html xmlns="http://www.w3.org/1999/xhtml">' + "<p/>" * 50000 + "</html>"
        with self.assertRaisesRegex(EpubError, "node count exceeds limit.*01_cover.xhtml"):
            parse("<!DOCTYPE html>" + document, allow_html_doctype=True)
        with self.assertRaisesRegex(EpubError, "oversized EPUB metadata.*01_cover.xhtml"):
            parse(b" " * (2 * 1024 * 1024 + 1), allow_html_doctype=True)


if __name__ == "__main__":
    unittest.main()
