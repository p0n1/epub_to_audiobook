import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import ebooklib

from ebooklib import epub
from PIL import Image

from audiobook_generator.book_parsers.base_book_parser import get_book_parser
from audiobook_generator.book_parsers.epub_book_parser import EpubBookParser
from audiobook_generator.core.cover_image import CoverImage
from tests.test_utils import get_azure_config

_FIXTURE_PATH = 'examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub'


class TestGetBookParser(unittest.TestCase):

    def test_get_epub_book_parser(self):
        # Create a config object with the path to an actual EPUB file
        config = get_azure_config()

        # Call get_book_parser and assert the correct parser is returned
        parser = get_book_parser(config)
        self.assertIsInstance(parser, EpubBookParser)
        self.assertEqual(parser.get_book_author(), "Daniel Defoe")
        self.assertEqual(parser.get_book_title(), "The Life and Adventures of Robinson Crusoe")
        self.assertEqual(parser._sanitize_title(parser.get_book_title(), " @BRK#"), "The_Life_and_Adventures_of_Robinson_Crusoe")
        self.assertEqual(len(parser.get_chapters("   ")), 23)

    def test_chapters_follow_spine_order(self):
        book = epub.EpubBook()
        book.set_identifier("spine-order")
        book.set_title("Order")
        chapter_2 = epub.EpubHtml(uid="b", file_name="b.xhtml", content="<h1>Second</h1><p>Two.</p>")
        chapter_1 = epub.EpubHtml(uid="a", file_name="z.xhtml", content="<h1>First</h1><p>One.</p>")
        # manifest order: second, first; reading order: first, second
        book.add_item(chapter_2)
        book.add_item(chapter_1)
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        book.spine = [chapter_1, chapter_2]

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "order.epub")
            epub.write_epub(path, book)
            config = get_azure_config()
            config.input_file = path
            config.search_and_replace_file = None
            chapters = EpubBookParser(config).get_chapters(" ")

        self.assertEqual([title for title, _ in chapters], ["First", "Second"])

    def test_separate_glued_blocks(self):
        from bs4 import BeautifulSoup
        html = ('<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                '<h1>INTRODUÇÃO</h1><p>Eu, sim.</p><p><span>V</span>ocê já <b>esteve</b>?</p>'
                '</body></html>')
        soup = BeautifulSoup(html, "lxml-xml")
        EpubBookParser._separate_glued_blocks(soup)
        self.assertEqual(soup.get_text(), "INTRODUÇÃO\nEu, sim.\nVocê já esteve?")

        formatted = '<html><body>\n<p>Um.</p>\n<p>Dois.</p>\n</body></html>'
        soup = BeautifulSoup(formatted, "lxml-xml")
        EpubBookParser._separate_glued_blocks(soup)
        self.assertEqual(soup.get_text(), BeautifulSoup(formatted, "lxml-xml").get_text())

    def test_unsupported_file_format(self):
        # Set up a config mock with an unsupported file extension
        config = MagicMock(input_file='book.unsupported')

        # Assert that NotImplementedError is raised for unsupported formats
        with self.assertRaises(NotImplementedError):
            get_book_parser(config)


class TestGetBookCoverUnit(unittest.TestCase):
    """Unit tests for get_book_cover() — no real EPUB loaded."""

    def setUp(self):
        config = get_azure_config()
        with patch('audiobook_generator.book_parsers.epub_book_parser.epub.read_epub'):
            self.parser = EpubBookParser(config)
        self.parser.book = MagicMock()

    def test_cover_strategy_item_cover_type(self):
        """Strategy 1: item typed as ITEM_COVER."""
        mock_item = MagicMock()
        mock_item.get_content.return_value = b'cover-bytes'
        mock_item.media_type = 'image/jpeg'
        self.parser.book.get_items_of_type.side_effect = lambda t: [mock_item] if t == ebooklib.ITEM_COVER else []

        cover = self.parser.get_book_cover()
        self.assertEqual(cover, CoverImage(data=b'cover-bytes', mime='image/jpeg'))

    def test_cover_strategy_item_by_id(self):
        """Strategy 2: item with id 'cover' that is an image."""
        self.parser.book.get_items_of_type.return_value = []
        mock_item = MagicMock()
        mock_item.media_type = 'image/jpeg'
        mock_item.get_content.return_value = b'id-cover-bytes'
        self.parser.book.get_item_with_id.return_value = mock_item

        cover = self.parser.get_book_cover()
        self.assertEqual(cover, CoverImage(data=b'id-cover-bytes', mime='image/jpeg'))

    def test_cover_strategy_opf_metadata(self):
        """Strategy 3: OPF <meta name='cover' content='<id>'>."""
        self.parser.book.get_items_of_type.return_value = []

        non_image_item = MagicMock()
        non_image_item.media_type = 'application/xhtml+xml'
        real_cover = MagicMock()
        real_cover.get_content.return_value = b'opf-cover-bytes'
        real_cover.media_type = 'image/png'
        self.parser.book.get_item_with_id.side_effect = (
            lambda item_id: non_image_item if item_id == 'cover' else real_cover
        )
        self.parser.book.get_metadata.side_effect = lambda _, key: (
            [(None, {'content': 'cover-image-id'})] if key == 'cover' else []
        )

        cover = self.parser.get_book_cover()
        self.assertEqual(cover, CoverImage(data=b'opf-cover-bytes', mime='image/png'))

    def test_cover_strategy_filename_contains_cover(self):
        """Strategy 4: first image whose filename contains 'cover'."""
        def get_items_of_type(t):
            if t == ebooklib.ITEM_IMAGE:
                item = MagicMock()
                item.file_name = 'images/cover_art.jpg'
                item.get_content.return_value = b'filename-cover-bytes'
                item.media_type = 'image/jpeg'
                return [item]
            return []

        self.parser.book.get_items_of_type.side_effect = get_items_of_type
        self.parser.book.get_item_with_id.return_value = None
        self.parser.book.get_metadata.return_value = []

        cover = self.parser.get_book_cover()
        self.assertEqual(cover, CoverImage(data=b'filename-cover-bytes', mime='image/jpeg'))

    def test_cover_returns_none_when_not_found(self):
        """All strategies fail → None."""
        self.parser.book.get_items_of_type.return_value = []
        self.parser.book.get_item_with_id.return_value = None
        self.parser.book.get_metadata.return_value = []

        self.assertIsNone(self.parser.get_book_cover())


@unittest.skipUnless(
    os.path.exists(_FIXTURE_PATH),
    f"integration fixture not found: {_FIXTURE_PATH}",
)
class TestGetBookCoverIntegration(unittest.TestCase):
    """Integration test — requires the Robinson Crusoe fixture EPUB."""

    def setUp(self):
        self.parser = get_book_parser(get_azure_config())

    def test_cover_extracted_from_real_epub(self):
        cover = self.parser.get_book_cover()
        self.assertIsInstance(cover, CoverImage)
        self.assertGreater(len(cover.data), 0)
        self.assertEqual(cover.mime, 'image/png')


class TestEpubParserRegressions(unittest.TestCase):
    def setUp(self):
        self.config = get_azure_config()
        self.book = epub.EpubBook()
        with patch.object(epub, "read_epub", return_value=self.book):
            self.parser = EpubBookParser(self.config)

    def add_chapter(self, chapter_id, markup):
        item = epub.EpubHtml(uid=chapter_id, file_name=f"{chapter_id}.xhtml")
        item.get_content = Mock(return_value=markup)
        self.book.add_item(item)
        self.book.spine.append((chapter_id, "yes"))

    def test_remove_endnotes_preserves_decimals(self):
        self.config.remove_endnotes = True
        self.add_chapter("chapter", (
            '<p>6.9公里 3.14 v2.5 12.34% sentence.1 word2 "hello."3 '
            'end.12 word1 “quote.”3 sentence!4 word.12</p>'
        ))

        _, text = self.parser.get_chapters(" ")[0]
        self.assertEqual(
            text, '6.9公里 3.14 v2.5 12.34% sentence. word "hello." end. word “quote.” sentence! word.',
        )

    def test_search_and_replace_no_trailing_newline(self):
        self.add_chapter("chapter", "<p>Olá remove fim</p>")
        with tempfile.TemporaryDirectory() as directory:
            replacements = Path(directory) / "replacements.txt"
            replacements.write_bytes(
                "# comentário==ignored\r\n==ignored\r\nOlá==你好==世界\r\nremove ==\r\nfim==terminou"
                .encode("utf-8")
            )
            self.config.search_and_replace_file = replacements
            _, text = self.parser.get_chapters(" ")[0]
        self.assertEqual(text, "你好==世界 terminou")

    def test_cover_fallback_without_opf_namespace(self):
        self.book.metadata.clear()
        self.assertIsNone(self.parser.get_book_cover())
        self.book.add_item(epub.EpubImage("art", "images/cover.png", "image/png", b"art"))
        self.assertEqual(self.parser.get_book_cover(), CoverImage(b"art", "image/png"))

    def test_cover_from_opf_meta_survives_epub_round_trip(self):
        self.book.set_identifier("opf-cover-test")
        self.book.set_title("Test Book")
        with BytesIO() as image_file:
            Image.new("RGB", (1, 1)).save(image_file, format="PNG")
            png = image_file.getvalue()
        self.book.add_item(epub.EpubImage("front-art", "images/front.png", "image/png", png))
        self.book.add_metadata(None, "meta", "", {"name": "cover", "content": "front-art"})
        chapter = epub.EpubHtml(uid="chapter", file_name="chapter.xhtml", content="<p>Text.</p>")
        self.book.add_item(chapter)
        self.book.add_item(epub.EpubNcx())
        self.book.add_item(epub.EpubNav())
        self.book.spine = [chapter]

        with tempfile.TemporaryDirectory() as directory:
            self.config.input_file = str(Path(directory) / "book.epub")
            epub.write_epub(self.config.input_file, self.book)
            cover = EpubBookParser(self.config).get_book_cover()

        self.assertEqual(cover, CoverImage(png, "image/png"))

    def test_opf_meta_targeting_xhtml_falls_back_to_cover_image(self):
        self.book.add_item(epub.EpubHtml(uid="front-page", file_name="front.xhtml"))
        self.book.add_metadata("OPF", "meta", "", {"name": "cover", "content": "front-page"})
        self.book.add_item(epub.EpubImage("art", "images/cover.png", "image/png", b"art"))

        self.assertEqual(self.parser.get_book_cover(), CoverImage(b"art", "image/png"))

if __name__ == '__main__':
    unittest.main()
