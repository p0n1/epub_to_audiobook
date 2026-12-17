import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from audiobook_generator.book_parsers import epub_reader


class TestLeadingSlashAssets(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "book.epub")

    def archive(self, href, files, *, mime="image/*", properties="", spine="", extra="", toc=""):
        with ZipFile(self.path, "w") as archive:
            archive.writestr("META-INF/container.xml", """
                <container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>
                <rootfile full-path="OPS/content.opf" media-type="application/oebps-package+xml"/>
                </rootfiles></container>""")
            archive.writestr("OPS/content.opf", f"""
                <package xmlns="http://www.idpf.org/2007/opf" version="3.0">
                <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Book</dc:title></metadata>
                <manifest>
                <item id="asset" href="{href}" media-type="{mime}" properties="{properties}"/>
                <item id="body" href="chapter.xhtml" media-type="application/xhtml+xml"/>
                {extra}</manifest><spine {toc}><itemref idref="body"/>{spine}</spine></package>""")
            archive.writestr("OPS/chapter.xhtml", "<html><body><p>Chapter text.</p></body></html>")
            for name, data in files.items():
                archive.writestr(name, data)

    def test_prefers_package_directory_and_reads_real_bytes(self):
        self.archive("/images/cover.xhtml", {"OPS/images/cover.xhtml": b"cover", "images/cover.xhtml": b"root"})
        with self.assertLogs(epub_reader.logger, level="WARNING") as logs:
            book = epub_reader.read_book(self.path)
        self.assertIn("Remapping leading-slash non-spine EPUB asset /images/cover.xhtml to OPS/images/cover.xhtml",
                      " ".join(logs.output))
        self.assertEqual(book.get_item_with_id("asset").get_content(), b"cover")
        self.assertIn(b"Chapter text.", book.get_item_with_id("body").get_body_content())

    def test_root_fallback_with_encoded_name_and_missing_stylesheet(self):
        self.archive("/images/my%20cover.jpg", {"images/my cover.jpg": b"root"},
                     extra='<item id="css" href="missing.css" media-type="text/css"/>')
        book = epub_reader.read_book(self.path)
        self.assertEqual(book.get_item_with_id("asset").get_content(), b"root")
        self.assertEqual(book.get_item_with_id("css").get_content(), b"")

    def test_spine_and_navigation_documents_are_never_remapped(self):
        for options in (dict(spine='<itemref idref="asset"/>'), dict(properties="nav")):
            self.archive("/doc.xhtml", {"OPS/doc.xhtml": b"<html/>"}, mime="application/xhtml+xml", **options)
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, "Repair"):
                epub_reader.read_book(self.path)

    def test_epub2_navigation_is_never_remapped(self):
        for options in ({"toc": 'toc="asset"'}, {"mime": "application/x-dtbncx+xml"}):
            self.archive("/toc.ncx", {"OPS/toc.ncx": b"<ncx/>"}, **options)
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, "Repair"):
                epub_reader.read_book(self.path)

    def test_unsafe_paths_and_missing_stylesheet_fail_closed(self):
        for href in ("/../bad.css", "/%2e%2e/bad.css", "//bad.css", "/bad.css"):
            files = {} if href == "/bad.css" else {"bad.css": b"root", "OPS/bad.css": b"local"}
            self.archive(href, files, mime="text/css")
            with self.subTest(href=href), self.assertRaisesRegex(ValueError, "Repair"):
                epub_reader.read_book(self.path)

    def test_collision_with_chapter_fails_closed(self):
        self.archive("/chapter.xhtml", {})
        with self.assertRaisesRegex(ValueError, "Repair"):
            epub_reader.read_book(self.path)

    def test_unrelated_key_error_cannot_trigger_remapping(self):
        self.archive("/cover.jpg", {"OPS/cover.jpg": b"cover"})
        with patch.object(epub_reader.epub, "read_epub", side_effect=KeyError("unrelated")):
            with self.assertRaisesRegex(ValueError, "unrelated.*Repair"):
                epub_reader.read_book(self.path)
