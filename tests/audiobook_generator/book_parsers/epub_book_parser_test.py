import base64
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, Mock, patch

import ebooklib
from ebooklib import epub

from audiobook_generator.book_parsers.base_book_parser import get_book_parser
from audiobook_generator.book_parsers.epub_book_parser import EpubBookParser
from audiobook_generator.core.cover_image import CoverImage
from tests.test_utils import get_azure_config

_FIXTURE_PATH = 'examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub'
PNG_COVER = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


class TestGetBookParser(unittest.TestCase):

    def test_get_epub_book_parser(self):
        # Create a config object with the path to an actual EPUB file
        config = get_azure_config()

        # Call get_book_parser and assert the correct parser is returned
        parser = get_book_parser(config)
        self.assertIsInstance(parser, EpubBookParser)
        self.assertEqual(parser.get_book_author(), "Daniel Defoe")
        self.assertEqual(parser.get_book_title(), "The Life and Adventures of Robinson Crusoe")
        self.assertEqual(len(parser.get_chapters("   ")), 23)

    def test_uppercase_epub_extension(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "book.EPUB"
            shutil.copyfile(_FIXTURE_PATH, path)
            config = get_azure_config()
            config.input_file = str(path)

            parser = get_book_parser(config)

        self.assertIsInstance(parser, EpubBookParser)
        self.assertEqual(parser.get_book_author(), "Daniel Defoe")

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

    def test_cover_id_with_missing_media_type_falls_back_to_opf_cover(self):
        cover_without_type = Mock(media_type=None)
        opf_cover = Mock(media_type="image/png")
        opf_cover.get_content.return_value = b"opf-cover"
        self.parser.book.get_items_of_type.return_value = []
        self.parser.book.get_item_with_id.side_effect = {"cover": cover_without_type, "art": opf_cover}.get
        self.parser.book.get_metadata.side_effect = lambda ns, key: (
            [(None, {"content": "art"})] if key == "cover" else []
        )

        self.assertEqual(self.parser.get_book_cover(), CoverImage(b"opf-cover", "image/png"))
        cover_without_type.get_content.assert_not_called()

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

    def add_chapter(self, chapter_id, markup, file_name=None):
        item = epub.EpubHtml(uid=chapter_id, file_name=file_name or f"{chapter_id}.xhtml")
        item.get_content = Mock(return_value=markup)
        self.book.add_item(item)
        self.book.spine.append((chapter_id, "yes"))

    def test_local_plain_notes_and_ambiguous_markers(self):
        self.add_chapter("one", '<body><p>A[a][2]</p><p class="footnote">[a] First</p></body>')
        self.add_chapter("two", '<body><p>B[a][2][2]</p><p class="footnote">[a] Second</p>'
                         '<p class="footnote">[2] Uncertain</p></body>')
        self.config.language = "zh-CN"
        self.config.footnote_mode = "inline"
        self.assertEqual([t for _, t in self.parser.get_chapters(" ")], [
            "A（注解：First 回到正文）[2]", "B（注解：Second 回到正文）[2][2] [2] Uncertain"])
        self.config.footnote_mode = "remove"
        self.assertEqual([t for _, t in self.parser.get_chapters(" ")], ["A[2]", "B[2][2]"])

    def test_dedication_with_notes(self):
        self.add_chapter("linked", '<body><h1>For Alice<a href="#fn1">[1]</a></h1>'
                         '<aside id="fn1">With love</aside></body>')
        self.add_chapter("plain", '<body><h1>For Alice[1]</h1><p class="footnote">[1] With love</p></body>')
        self.add_chapter("unlinked", '<body><h1>For Alice</h1><p class="footnote">[1] With love</p></body>')
        self.config.language = "en"
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                expected = "For Alice" + (" (Note: With love End of note.)" if mode == "inline" else "")
                last = "For Alice" + (" [1] With love" if mode == "inline" else "")
                self.assertEqual([c.text for c in self.parser.get_parsed_chapters(" ")], [expected, expected, last])

    def test_footnote_class_alone_does_not_identify_a_note(self):
        self.add_chapter("a", '<body><h1>For Alice</h1><p class="footnote">For my sister</p>'
                         '<p class="footnote" role="doc-footnote">Actual note</p></body>')
        self.config.footnote_mode = "remove"
        self.assertEqual(self.parser.get_chapters(" ")[0][1], "For Alice For my sister")

    def test_semantic_notes_section_and_inline_heading(self):
        self.add_chapter("a", '<body><section role="doc-endnotes"><h2>Anmerkungen</h2>'
                         '<p class="footnote">[1] Text</p></section></body>')
        self.add_chapter("b", '<body><section role="doc-endnotes"><h2>Notes[1]</h2>'
                         '<p class="footnote">[1] Text</p></section></body>')
        self.config.footnote_mode = "remove"
        self.assertEqual(self.parser.get_parsed_chapters(" "), [])
        self.config.footnote_mode = "inline"
        self.assertIn("Text", self.parser.get_parsed_chapters(" ")[1].text)

    def test_caption_after_image_and_break(self):
        self.add_chapter("a", '<body><h2><img/><br/><span class="caption">Plate</span>Story</h2></body>')
        self.assertEqual(self.parser.get_chapters(" "), [("Story", "PlateStory")])

    def test_literal_markers(self):
        self.add_chapter("a", '<body><p><code>data[1]</code> equals 7.</p><pre>arr[a]</pre>'
                         '<p><kbd>key[2]</kbd> <samp>val[b]</samp> x[3][4]</p>'
                         + "".join(f'<p class="footnote">[{i}] Explanation</p>' for i in "1a2b34") + '</body>')
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertTrue(self.parser.get_chapters(" ")[0][1].startswith(
                    "data[1] equals 7. arr[a] key[2] val[b] x[3][4]"))

    def test_publisher_content(self):
        self.add_chapter("a", '<body><p id="pg-header">Visible</p><p id="pg-footer">Rest</p>'
                         '<div class="pg-boilerplate">Publisher</div></body>')
        self.assertEqual(self.parser.get_chapters(" ")[0][1], "Visible Rest Publisher")

    def test_css_comment_does_not_join_display_value(self):
        self.add_chapter("a", '<body><p style="display:no/**/ne">Visible</p></body>')
        self.assertEqual(self.parser.get_chapters(" ")[0][1], "Visible")

    def test_inline_css_visibility(self):
        self.add_chapter("a", '<body><p style="/* color:red; display:none; */">Visible</p>'
                         '<p style="display:none; display:block">Shown</p>'
                         '<p style="display:block !important; display:none">Important</p>'
                         '<p style="display:none !important; display:block">Hidden</p>'
                         '<p style="display:block;display: none ! important">Hidden</p>'
                         '<p aria-hidden="false">Here</p></body>')
        self.assertEqual(self.parser.get_chapters(" ")[0][1], "Visible Shown Important Here")

    def test_real_headings_and_illustrations(self):
        self.add_chapter("a", '<body><h2 class="caption">Chapter Nine</h2><p>We began.</p></body>')
        self.add_chapter("b", '<body><figure><h2>Poem</h2></figure><p>Verse</p></body>')
        self.add_chapter("c", '<body><figure><img/><h2>Plate</h2><p>Prose</p></figure></body>')
        self.add_chapter("d", '<body><div class="fig"><svg><rect/></svg><h2>Map</h2></div><h3>Story</h3></body>')
        self.assertEqual(self.parser.get_chapters(" "), [
            ("Chapter Nine", "Chapter Nine We began."), ("Poem", "Poem Verse"),
            ("Prose", "Plate Prose"), ("Story", "Map Story")])

    def test_title_after_epigraph(self):
        self.add_chapter("a", "<html><head><title>Arrival</title></head><body><blockquote>"
                         + "Long introduction " * 30 + "</blockquote><h2>Arrival</h2></body></html>")
        self.assertEqual(self.parser.get_chapters(" ")[0][0], "Arrival")

    def test_title_after_contents_is_a_later_heading(self):
        self.add_chapter("a", '<html><head><title>Arrival</title></head><body><p class="toc">'
                         + "Contents " * 40 + "</p><h2>Arrival</h2></body></html>")
        self.assertTrue(self.parser.get_chapters(" ")[0][0].startswith("Contents"))

    def test_mixed_script_spacing(self):
        self.add_chapter("a", "<p>甲 Latin 乙　丙&#10;ABC&#10;丁 戊</p>")
        self.assertEqual(self.parser.get_chapters(" ")[0][1], "甲 Latin 乙　丙 ABC 丁 戊")

    def test_localized_numbers(self):
        self.config.remove_endnotes = True
        text = "1,000 1,5 3.14 volume in-i8."
        self.add_chapter("a", f"<p>{text}</p>")
        self.assertEqual(self.parser.get_chapters(" ")[0][1], text)

    def test_pg_toc_and_standalone_license(self):
        self.book.add_metadata("DC", "publisher", "Project Gutenberg")
        self.add_chapter("one", '<body><div id="pg-header">Header</div><p id="story">Imprint</p>'
                         '<div class="pg-boilerplate"><h2 id="legal">License</h2></div></body>')
        self.add_chapter("two", '<body><div id="pg-footer">License</div></body>')
        self.book.toc = [epub.Link("one.xhtml#story", "Story"), epub.Link("one.xhtml#legal", "License")]
        chapter, = self.parser.get_parsed_chapters(" ")
        self.assertEqual((chapter.display_title, chapter.text), ("Story", "Imprint"))

    def test_caption_before_prose_is_not_a_title(self):
        self.add_chapter("a", '<body><figure><img/><figcaption>Sketch</figcaption></figure>'
                         '<div class="caption">Copyright</div><p>Story begins.</p></body>')
        self.assertEqual(self.parser.get_chapters(" "), [("Story begins.", "Sketch Copyright Story begins.")])

    def test_cjk_breaks_and_spaces(self):
        self.add_chapter("a", "<body><p>甲\r\n乙 あ\nイ。\n字　文<br/>春\n\n夏</p><p>秋</p></body>")
        self.assertEqual(self.parser.get_chapters("|")[0][1], "甲乙 あイ。字　文|春|夏|秋")
        self.config.newline_mode = "single"
        self.assertEqual(self.parser.get_chapters("|")[0][1], "甲|乙 あ|イ。|字　文|春|夏|秋")

    def test_endnote_tokens(self):
        self.config.remove_endnotes = True
        self.add_chapter("a", "<p>Table A2 B12 R2D2 in-i8. MP3 word2</p>")
        self.assertEqual(self.parser.get_chapters(" ")[0][1], "Table A2 B12 R2D2 in-i8. MP3 word")

    def test_same_file_footnote_modes_and_spoken_markers(self):
        self.add_chapter("chapter", (
            '<body xmlns:epub="http://www.idpf.org/2007/ops">'
            '<p>Before<sup><a id="ref" epub:type="noteref" href="#fn">[1]</a></sup> after.</p>'
            '<aside id="fn"><p>[1] Some <em>note</em> text. <a href="#ref">Return to text</a> ↩</p></aside>'
            '</body>'
        ))
        cases = (
            ("keep", "en-US", "Before[1] after. [1] Some note text. Return to text ↩"),
            ("remove", "en-US", "Before after."),
            ("inline", "en-US", "Before (Note: Some note text. End of note.) after."),
            ("inline", "zh-CN", "Before（注解：Some note text. 回到正文） after."),
            ("inline", "zh-TW", "Before（註解：Some note text. 回到正文） after."),
            ("inline", "zh-HK", "Before（註解：Some note text. 回到正文） after."),
        )
        for mode, language, expected in cases:
            with self.subTest(mode=mode, language=language):
                self.config.footnote_mode = mode
                self.config.language = language
                self.assertEqual(self.parser.get_chapters(" ")[0][1], expected)

    def test_relative_endnotes_and_shared_container(self):
        self.add_chapter("chapter", (
            '<p>First<a id="ref1" role="doc-noteref" href="./notes.xhtml#fn1">read note</a> and '
            'second<a id="ref2" href="notes.xhtml#fn1">¹</a> and '
            'third<a id="ref3" href="notes.xhtml#fn1-alt">†</a>.</p>'
        ), "Text/ch1.xhtml")
        self.add_chapter("notes", (
            '<ol><li><span id="fn1"/><span id="fn1-alt"/>1. Shared explanation '
            '<a href="ch1.xhtml#ref1">Return to first</a> '
            '<a href="./ch1.xhtml#ref2">Return to second</a> <a href="#else">↑</a> '
            '<a href="ch1.xhtml#ref3">Return to third</a></li></ol>'
        ), "Text/notes.xhtml")
        self.config.footnote_mode = "inline"

        chapters = self.parser.get_chapters(" ")
        self.assertEqual(chapters[0][1].count("(Note: Shared explanation End of note.)"), 3)
        self.assertNotIn("Return", chapters[0][1])
        self.assertEqual(chapters[1][1], "")

        self.config.footnote_mode = "remove"
        self.assertEqual([text for _, text in self.parser.get_chapters(" ")], ["First and second and third.", ""])

    def test_resolves_basename_only_when_unambiguous(self):
        self.add_chapter("chapter", '<p>Read<a href="notes.xhtml#n">[1]</a>.</p>', "Text/chapter.xhtml")
        self.add_chapter("notes", '<aside id="n">Unique note.</aside>', "Endnotes/notes.xhtml")
        self.config.footnote_mode = "inline"
        self.assertIn("(Note: Unique note. End of note.)", self.parser.get_chapters(" ")[0][1])

        self.add_chapter("other", '<aside id="n">Other note.</aside>', "Other/notes.xhtml")
        self.assertEqual(
            [text for _, text in self.parser.get_chapters(" ")],
            ["Read[1].", "Unique note.", "Other note."],
        )

    def test_exact_relative_path_wins_over_basename_and_decodes_fragment(self):
        self.add_chapter("chapter", (
            '<p>Read<a href="../Endnotes/my%20notes.xhtml#%E6%B3%A8">注1</a>.</p>'
        ), "Text/chapter.xhtml")
        self.add_chapter("other", '<aside id="注">Other note.</aside>', "Other/my notes.xhtml")
        self.add_chapter("notes", '<aside id="注">Right note.</aside>', "Endnotes/my notes.xhtml")
        self.config.footnote_mode = "inline"

        chapters = self.parser.get_chapters(" ")
        self.assertIn("(Note: Right note. End of note.)", chapters[0][1])
        self.assertEqual([text for _, text in chapters[1:]], ["Other note.", ""])

    def test_preserves_cross_references_and_unresolved_or_unsafe_targets(self):
        original_text = "See Chapter 2 for details. Missing1, remote2, body3, section4 and heading5."
        self.add_chapter("chapter", (
            '<body id="body"><p><a href="ch2.xhtml#sec1">See Chapter 2 for details</a>. '
            'Missing<a href="#missing">1</a>, remote<a href="https://example.org/ch2.xhtml#sec1">2</a>, '
            'body<a href="#body">3</a>, section<a href="ch2.xhtml#section">4</a> and '
            'heading<a href="ch2.xhtml#heading">5</a>.</p></body>'
        ))
        self.add_chapter("ch2", (
            '<section id="section"><h1 id="heading">Chapter 2</h1><p id="sec1">Some details.</p></section>'
        ))
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(
                    [text for _, text in self.parser.get_chapters(" ")],
                    [original_text, "Chapter 2 Some details."],
                )

    def test_numbered_links_to_prose_and_explicit_link_to_section_wrapper(self):
        self.add_chapter("chapter", (
            '<body><p>See paragraph <a href="#para">2</a> and '
            '<a role="doc-noteref" href="#wrapper">[3]</a>.</p>'
            '<p id="para">Ordinary prose.</p>'
            '<div id="wrapper"><section><p>Whole section.</p></section></div>'
            '<nav><a href="#intro">1</a></nav><p id="intro">1. Introduction.</p></body>'
        ))
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(self.parser.get_chapters(" ")[0][1],
                                 "See paragraph 2 and [3]. Ordinary prose. Whole section. 1 1. Introduction.")

    def test_numeric_backlink_to_citation_preserves_prose(self):
        self.add_chapter("chapter", (
            '<body><p id="passage">Read<a id="ref" href="#note">[1]</a> on.</p>'
            '<aside id="note">Explanation <sup><a href="#ref">1</a></sup>'
            '<a href="#passage">Return to passage</a></aside></body>'
        ))
        for mode, expected in (
            ("remove", "Read on."),
            ("inline", "Read (Note: Explanation End of note.) on."),
        ):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(self.parser.get_chapters(" ")[0][1], expected)

    def test_plain_numbered_link_keeps_numbered_paragraph(self):
        self.add_chapter("chapter", (
            '<body><p>See step <a href="#step2">2</a>.</p>'
            '<p id="step2">2. Turn the handle.</p></body>'
        ))
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(self.parser.get_chapters(" ")[0][1], "See step 2. 2. Turn the handle.")

    def test_semantic_endnote_sections(self):
        self.add_chapter("chapter", (
            '<body xmlns:epub="http://www.idpf.org/2007/ops">'
            '<p>First<a role="doc-noteref" href="#f">[1]</a>. '
            'Second<a href="#g">2</a>.</p>'
            '<section id="f" role="doc-endnote"><p>Explanation.</p></section>'
            '<section epub:type="rearnote"><p id="g">More detail.</p></section></body>'
        ))
        for mode, expected in (
            ("remove", "First. Second."),
            ("inline", "First (Note: Explanation. End of note.) . Second (Note: More detail. End of note.) ."),
        ):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(self.parser.get_chapters(" ")[0][1], expected)

    def test_plain_numbered_link_resolves_target_with_class_or_backlink(self):
        self.add_chapter("chapter", (
            '<body><p>Read<a href="#a">1</a> and <a id="citation" href="#b">2</a> next.</p>'
            '<p id="a" class="footnote">First note.</p>'
            '<p id="b">Second note. <a href="#citation">Return</a></p></body>'
        ))
        for mode, expected in (
            ("remove", "Read and next."),
            ("inline", "Read (Note: First note. End of note.) and (Note: Second note. End of note.) next."),
        ):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(self.parser.get_chapters(" ")[0][1], expected)

    def test_superscript_contents_and_empty_notes(self):
        self.add_chapter("chapter", (
            '<body><p>Read<sup id="one"><a href="#n1">citation text</a> and x</sup> '
            'then <a href="#n2"><sup>another label</sup></a> and <a href="#n3"><img src="icon.png"/></a>end.</p>'
            '<dl><dd><a id="n1"/>First explanation.<a href="#one">Return to citation</a></dd></dl>'
            '<p id="n2"><a href="#missing">↩️</a></p><p id="n3">Another explanation.</p></body>'
        ))
        self.config.footnote_mode = "inline"
        self.assertEqual(
            self.parser.get_chapters(" ")[0][1],
            "Read (Note: First explanation. End of note.) and x then and (Note: Another explanation. End of note.) end.",
        )

    def test_inline_notes_keep_numbers_when_legacy_cleanup_is_enabled(self):
        self.add_chapter("chapter", (
            '<body><p>Text[8] before.2<a href="#n">[1]</a> After.3</p>'
            '<p id="n">[1] See Table A2 and sample [3.4].</p></body>'
        ))
        self.config.footnote_mode = "inline"
        self.config.remove_endnotes = True
        self.config.remove_reference_numbers = True
        self.assertEqual(
            self.parser.get_chapters(" ")[0][1],
            "Text before. (Note: See Table A2 and sample [3.4]. End of note.) After.",
        )

    def test_remove_urls_preserves_sentence_punctuation_and_other_text(self):
        raw = (
            'Visit https://example.org/a_(b), then email MAILTO:hi@example.org. '
            'Try FTP://example.org or "ftps://example.org/file". '
            '（https://例子.测试/path），再读。 See (https://example.org/test). '
            'See https://example.org/wiki_(test). Visit example.org. 参见https://example.org。'
        )
        self.add_chapter("chapter", f"<p>{raw}</p>")
        self.assertEqual(self.parser.get_chapters(" ")[0][1], raw)

        self.config.remove_urls = True
        self.assertEqual(
            self.parser.get_chapters(" ")[0][1],
            'Visit, then email. Try or "". （），再读。 See (). See. Visit example.org. 参见。',
        )

    def test_remove_urls_also_applies_inside_inline_notes(self):
        self.add_chapter("chapter", (
            '<body><p>Read<a href="#note">[1]</a>.</p>'
            '<aside id="note">[1] Download https://example.org/file1.</aside></body>'
        ))
        self.config.footnote_mode = "inline"
        self.config.remove_urls = True
        self.config.remove_endnotes = True
        self.assertIn("(Note: Download. End of note.)", self.parser.get_chapters(" ")[0][1])

    def test_remove_urls_preserves_adjacent_chinese_prose(self):
        self.add_chapter("chapter", '<p>详情见<a href="https://example.org">https://example.org</a>了解更多。</p>')
        self.config.remove_urls = True
        self.assertEqual(self.parser.get_chapters(" ")[0][1], "详情见了解更多。")

    def test_chinese_conversion_applies_to_text_and_display_title(self):
        module = ModuleType("opencc")
        module.OpenCC = Mock()
        for mode, source, expected in (("t2s", "繁體", "繁体"), ("s2t", "简体", "簡體")):
            with self.subTest(mode=mode):
                self.book.spine.clear()
                self.add_chapter(mode, f"<body><h1>{source}！</h1><p>正文 {source}。</p></body>")
                self.config.zh_convert = mode
                converter = module.OpenCC.return_value
                converter.reset_mock()
                converter.convert.side_effect = lambda text, source=source, expected=expected: text.replace(source, expected)
                with patch.dict("sys.modules", {"opencc": module}):
                    self.assertEqual(
                        self.parser.get_chapters(" "),
                        [(expected + "！", f"{expected}！ 正文 {expected}。")],
                    )
                module.OpenCC.assert_called_with(mode)
                converter.convert.assert_any_call(f"{source}！")
                self.assertEqual(converter.convert.call_count, 2)

    def test_opencc_is_optional_and_missing_dependency_error_is_actionable(self):
        self.add_chapter("chapter", "<p>繁體</p>")
        with patch.dict("sys.modules", {"opencc": None}):
            self.assertEqual(self.parser.get_chapters(" ")[0][1], "繁體")
            self.config.zh_convert = "t2s"
            with self.assertRaisesRegex(ImportError, r"--zh_convert.*opencc-python-reimplemented") as error:
                self.parser.get_chapters(" ")
            message = str(error.exception)
            self.assertIn("uv sync --locked --extra zh", message)
            self.assertLess(message.index('uv tool install --reinstall "epub-to-audiobook[zh]"'), message.index("uv sync"))
            self.assertIn('uv tool install --reinstall "epub-to-audiobook[zh] @ <wheel-url>"', message)
            self.assertIn("--extra ui", message)
            self.assertIn("[ui,zh]", message)
            self.assertNotIn("pip install", message)
            self.config.zh_convert = "bogus"
            with self.assertRaisesRegex(ValueError, r"Invalid Chinese conversion mode: bogus"):
                self.parser.get_chapters(" ")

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
                .encode()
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
        self.book.add_item(epub.EpubImage("front-art", "images/front.png", "image/png", PNG_COVER))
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

        self.assertEqual(cover, CoverImage(PNG_COVER, "image/png"))

    def test_opf_meta_targeting_xhtml_falls_back_to_cover_image(self):
        self.book.add_item(epub.EpubHtml(uid="front-page", file_name="front.xhtml"))
        self.book.add_metadata("OPF", "meta", "", {"name": "cover", "content": "front-page"})
        self.book.add_item(epub.EpubImage("art", "images/cover.png", "image/png", b"art"))

        self.assertEqual(self.parser.get_book_cover(), CoverImage(b"art", "image/png"))

    def test_body_only_and_raw_title_with_and_without_notes(self):
        self.add_chapter("chapter", (
            "<html><head><title>Rebuilt</title><style>hidden</style></head>outside"
            "<body><p>Read<script>hidden</script><noscript>hidden</noscript> this.</p>"
            "<style>hidden</style></body></html>"
        ))
        self.book.items[0].content = b"<html><head><title>Raw: A Tale!</title></head></html>"
        for mode in ("keep", "remove", "inline"):
            self.config.footnote_mode = mode
            chapter, = self.parser.get_parsed_chapters(" @BRK#")
            self.assertEqual(chapter.text, "Read this.")
            self.assertEqual(chapter.display_title, "Raw: A Tale!")

    def test_generic_and_generated_raw_titles_fall_back_to_clean_body(self):
        self.add_chapter("chapter", "<body><script>Hidden</script><p>Opening words.</p></body>")
        for title in (
            "未知", "无标题", "無標題", "未命名", "正文", "None", "NULL", "n/a", "✗", "***", "---", "...",
            "part0001", "ch01", "chap001", "chapter001", "sec01", "section001", "page001", "text0001",
            "split001", "index_split_001", "item001", "doc001", "body001", "file001", "RL4109-4",
            "Part0001.xhtml", "CH01.HTML", "abcd123_4",
        ):
            with self.subTest(title=title):
                self.book.items[0].content = f"<html><head><title>{title}</title></head></html>"
                chapter, = self.parser.get_parsed_chapters(" ")
                self.assertEqual(chapter.display_title, "Opening words.")

    def test_generated_ids_are_allowed_in_toc_and_headings_but_symbols_are_not(self):
        self.add_chapter("a", "<body><h1>Heading</h1></body>")
        self.add_chapter("b", "<body><h1>RL4109-4</h1></body>")
        self.add_chapter("c", "<body><h1>✗</h1><p>Opening text</p></body>")
        self.book.toc = [epub.Link("a.xhtml", "part0001"), epub.Link("b.xhtml", "***")]
        self.assertEqual([title for title, _ in self.parser.get_chapters(" ")],
                         ["part0001", "RL4109-4", "Opening text"])

    def test_clean_cross_document_notes_preserve_node_identity(self):
        self.config.footnote_mode = "inline"
        self.config.remove_reference_numbers = True
        self.add_chapter("one", '<html><head><title>Hidden</title></head><body>'
                         '<p>Go<a href="two.xhtml#n">[1]</a> now</p></body></html>')
        self.add_chapter("two", '<html><body><aside id="n">See [42]<script>bad</script></aside>'
                         '<noscript>bad</noscript></body></html>')
        chapter, = self.parser.get_parsed_chapters(" @BRK#")
        self.assertEqual(chapter.text, "Go (Note: See [42] End of note.) now")
        from bs4 import BeautifulSoup
        tag = BeautifulSoup('<p class="other footnote">note</p>', "html.parser").p
        self.assertTrue(self.parser._has_note_target_evidence(tag, "abc"))

    def test_auto_title_priority_spine_order_and_nonempty_index(self):
        self.book.set_title("Book")
        self.add_chapter("empty", "<body/>")
        self.add_chapter("first", "<body><h1>12</h1><h2>The Heading!</h2></body>")
        self.add_chapter("second", "<body><p>Clean</p><p>words.</p></body>")
        self.add_chapter("third", "<p>Last</p>")
        for item, title in zip(self.book.items[1:], ("Other", "Book", "Untitled"), strict=True):
            item.content = f"<html><head><title>{title}</title></head></html>"
        self.book.toc = [epub.Link("third.xhtml", "123"), epub.Link("first.xhtml#one", "One"),
                         epub.Link("first.xhtml#two", "Two")]
        chapters = self.parser.get_parsed_chapters(" @BRK#")
        self.assertEqual([c.display_title for c in chapters], ["The Heading!", "Clean words.", "Last"])
        self.assertEqual([(c.idx, c.spine_index, c.source_href) for c in chapters],
                         [(1, 1, "first.xhtml"), (2, 2, "second.xhtml"), (3, 3, "third.xhtml")])

    def test_nested_toc_paths_single_decode_and_document_precedence(self):
        self.add_chapter("a", "<body><h1>Heading A</h1></body>", "Text/a b.xhtml")
        self.add_chapter("b", "<body><h1>Heading B</h1></body>", "Text/b%20c.xhtml")
        self.book.add_item(epub.EpubNcx(file_name="toc/index.ncx"))
        for prefix in ("../", ""):
            if not prefix:
                # EbookLib has already joined NAV to its base directory.
                self.book.add_item(epub.EpubNav(file_name="toc/nav.xhtml"))
            self.book.toc = [(epub.Section("Part: One", href=prefix + "Text/a%20b.xhtml"), [
                epub.Link(prefix + "Text/a%20b.xhtml#x", "Fragment"),
                epub.Link(prefix + "Text/b%2520c.xhtml#y", "B: A Tale"),
            ])]
            chapters = self.parser.get_parsed_chapters(" ")
            self.assertEqual([c.display_title for c in chapters], ["Part: One", "B: A Tale"])
        self.config.title_mode = "tag_text"
        self.assertEqual(self.parser.get_parsed_chapters(" ")[0].display_title, "Heading A")

    def test_nav_base_directory_is_already_decoded(self):
        self.add_chapter("a", "<p>Fallback</p>", "toc%20dir/Text/a%20b.xhtml")
        self.book.add_item(epub.EpubNav(file_name="toc%20dir/nav.xhtml"))
        self.book.toc = [epub.Link("toc%20dir/Text/a%2520b.xhtml#intro", "Introduction")]
        chapter, = self.parser.get_parsed_chapters(" ")
        self.assertEqual(chapter.display_title, "Introduction")

    def test_first_few_counts_clean_display_characters(self):
        self.config.title_mode = "first_few"
        self.config.newline_mode = "single"
        self.add_chapter("a", "<body><p>Start</p><p>" + "a" * 70 + "</p></body>")
        chapter, = self.parser.get_parsed_chapters(" @BRK#")
        self.assertEqual(chapter.display_title, "Start " + "a" * 54)

    def test_converted_metadata_and_toc(self):
        self.book.set_title("書")
        self.book.add_author("作家書")
        self.add_chapter("a", "<p>書</p>")
        self.book.toc = [epub.Link("a.xhtml", "書！")]
        self.config.zh_convert = "t2s"
        with patch("audiobook_generator.book_parsers.epub_book_parser._get_zh_converter") as factory:
            factory.return_value.convert.side_effect = lambda s: s.replace("書", "书")
            chapter, = self.parser.get_parsed_chapters(" ")
            self.assertEqual((chapter.display_title, chapter.text, self.parser.get_book_title(),
                              self.parser.get_book_author()), ("书！", "书", "书", "作家书"))
            factory.assert_called_once_with("t2s")

    def test_structural_pauses_and_cosmetic_wraps(self):
        self.add_chapter("a", "<body><h1>Heading</h1>\n<p><span>W</span>ord\nwrap<br/>Next</p>"
                         "<div>中文</div><blockquote>“Done!”</blockquote><ul><li>End</li></ul></body>")
        for mode in ("single", "double", "none"):
            self.config.newline_mode = mode
            for marker, separator in (("   ", "\n\n"), (". ", "\n\n"), (" @BRK#", " @BRK# ")):
                with self.subTest(mode=mode, marker=marker):
                    chapter, = self.parser.get_parsed_chapters(marker)
                    wrap = separator if mode == "single" else " "
                    self.assertEqual(chapter.text, separator.join([
                        "Heading", "Word" + wrap + "wrap", "Next", "中文", "“Done!”", "End",
                    ]))

    def test_literal_markers_and_heading_breaks_are_distinct(self):
        from audiobook_generator.utils.pauses import synthesis_text
        self.add_chapter("a", "<body><h1>Chapter<br/>One</h1><p>Literal @BRK# here</p></body>")
        chapter, = self.parser.get_parsed_chapters(" @BRK#")
        self.assertEqual(chapter.display_title, "Chapter One")
        self.assertEqual(chapter.text, "Chapter @BRK# One @BRK# Literal @BRK# here")
        text, marker = synthesis_text(chapter.text, "@BRK#")
        self.assertEqual(text.split(marker), ["Chapter", "One", "Literal @BRK# here"])
        self.config.title_mode = "first_few"
        self.assertEqual(self.parser.get_parsed_chapters(" @BRK#")[0].display_title,
                         "Chapter One Literal here")

    def test_first_few_excludes_hidden_text(self):
        self.config.title_mode = "first_few"
        self.add_chapter("a", "<html><head><title>Old</title></head><body><p>Prose</p></body></html>")
        chapter, = self.parser.get_parsed_chapters(" ")
        self.assertEqual((chapter.display_title, chapter.text), ("Prose", "Prose"))

    def test_rules_cannot_swallow_structural_breaks(self):
        self.add_chapter("a", "<body><p>One  word</p><p>Two\n\nMore</p></body>")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rules.txt"
            path.write_text(r"\s+==_" + "\nOne==First\nFirst==Start", encoding="utf-8")
            self.config.search_and_replace_file = path
            self.assertEqual(self.parser.get_chapters("   ")[0][1], "Start_word\n\nTwo\n\nMore")
            path.unlink()
            self.assertEqual(self.parser.get_chapters("   ")[0][1], "Start_word\n\nTwo\n\nMore")

    def test_invalid_rules_fail_at_startup_with_source_location(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rules.txt"
            self.config.search_and_replace_file = path
            for rule in ("[==invalid", r"(x)==\99", r"x==\g<missing>", r"x==\g<" + "9" * 5000 + ">"):
                path.write_text("# comment\n\nignored\nx==y\n" + rule, encoding="utf-8")
                with self.assertRaises(ValueError) as caught:
                    EpubBookParser(self.config)
                self.assertIn(f"{path}:5:", str(caught.exception))

    def test_dangling_spine_is_an_error(self):
        self.book.spine.append(("gone", "yes"))
        with self.assertRaisesRegex(ValueError, "spine.*gone.*Repair"):
            self.parser.get_parsed_chapters(" ")


class TestMissingAssets(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = get_azure_config()
        self.config.input_file = str(Path(directory.name) / "book.epub")

    def archive(self, extra="", spine="", chapter=True, title="Raw title", body="Spoken.", prefixed=False):
        from zipfile import ZipFile
        with ZipFile(self.config.input_file, "w") as archive:
            archive.writestr("META-INF/container.xml", """
                <container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>
                <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
                </rootfiles></container>""")
            archive.writestr("OEBPS/content.opf", f"""
                <package xmlns="http://www.idpf.org/2007/opf" version="3.0">
                <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Book</dc:title></metadata>
                <manifest>{extra}
                <item id="body" href="chapter.xhtml" media-type="application/xhtml+xml"/>
                </manifest><spine><itemref idref="body"/>{spine}</spine></package>""")
            if chapter:
                tag = "x:title" if prefixed else "title"
                namespace = ' xmlns:x="http://www.w3.org/1999/xhtml"' if prefixed else ""
                archive.writestr("OEBPS/chapter.xhtml", f"<html><head><{tag}{namespace}>{title}</{tag}></head>"
                                 f"<body><p>{body}</p></body></html>")

    css = '<item id="css" href="pgepub.css" media-type="text/css"/>'

    def test_named_entities_in_fallback_title_and_body(self):
        encoded = "A&nbsp;B&mdash;&ldquo;Jos&eacute;&rdquo; &amp; C"
        for prefixed in (False, True):
            with self.subTest(prefixed=prefixed):
                self.archive(title=encoded, body="Body " + encoded, prefixed=prefixed)
                chapter, = EpubBookParser(self.config).get_parsed_chapters(" ")
                self.assertEqual(chapter.display_title, "A B—“José” & C")
                self.assertEqual(chapter.text, "Body A B—“José” & C")

    def test_missing_stylesheet_and_font_retry_without_changing_archive(self):
        self.archive(self.css + '<item id="font" href="fonts/a%20b.woff2" media-type="font/woff2"/>')
        path = Path(self.config.input_file)
        before = path.read_bytes()
        with self.assertLogs(level="WARNING") as logs:
            parser = EpubBookParser(self.config)
        self.assertIn("OEBPS/pgepub.css", " ".join(logs.output))
        self.assertIn("OEBPS/fonts/a b.woff2", " ".join(logs.output))
        chapter, = parser.get_parsed_chapters(" ")
        self.assertEqual((chapter.display_title, chapter.text), ("Raw title", "Spoken."))
        self.assertEqual(path.read_bytes(), before)

    def test_missing_content_is_never_replaced(self):
        self.archive(self.css, chapter=False)
        with self.assertRaisesRegex(ValueError, "OEBPS/chapter.xhtml.*application/xhtml.*Repair") as caught:
            EpubBookParser(self.config)
        self.assertIsInstance(caught.exception.__cause__, KeyError)

    def test_encoded_rootfile_cannot_redirect_recovery_to_decoy_manifest(self):
        from zipfile import ZipFile
        self.archive(chapter=False)
        with ZipFile(self.config.input_file) as archive:
            container = archive.read("META-INF/container.xml")
            package = archive.read("OEBPS/content.opf").replace(b"chapter.xhtml", b"body.css")
        with ZipFile(self.config.input_file, "w") as archive:
            archive.writestr("META-INF/container.xml", container.replace(b"content.opf", b"cont%65nt.opf"))
            archive.writestr("OEBPS/cont%65nt.opf", package)
            decoy = package.replace(b"application/xhtml+xml", b"text/css").replace(b'<itemref idref="body"/>', b"")
            archive.writestr("OEBPS/content.opf", decoy)
        with self.assertRaisesRegex(ValueError, "spine document OEBPS/body.css.*Repair"):
            EpubBookParser(self.config)

    def test_external_entities_rejected_during_recovery(self):
        from zipfile import ZipFile
        self.archive(self.css)
        with ZipFile(self.config.input_file) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        for target in ("META-INF/container.xml", "OEBPS/content.opf"):
            with ZipFile(self.config.input_file, "w") as archive:
                for name, data in files.items():
                    if name == target:
                        data = b'<!DOCTYPE package [<!ENTITY x SYSTEM "file:///nonexistent">]>' + data
                    archive.writestr(name, data)
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "Unexpected DTD.*Repair"):
                EpubBookParser(self.config)

    def test_unsafe_ambiguous_and_non_decorative_fail_closed(self):
        for extra, spine in (
            (self.css, '<itemref idref="css"/>'),
            (self.css, '<unexpected idref="css"/>'),
            (self.css + '<item id="b" href="./pgepub.css" media-type="text/css"/>', ""),
            ('<item id="x" href="%2e%2e/bad.css" media-type="text/css"/>', ""),
            ('<item id="x" href="/bad.css" media-type="text/css"/>', ""),
            ('<item id="x" href="bad.xhtml" media-type="text/css"/>', ""),
            ('<item id="x" href="bad.css" media-type="application/xhtml+xml"/>', ""),
            ('<item id="x" href="photo.jpg" media-type="image/jpeg"/>', ""),
        ):
            with self.subTest(extra=extra, spine=spine):
                self.archive(extra, spine)
                with self.assertRaisesRegex(ValueError, "Repair"):
                    EpubBookParser(self.config)

    def test_unrelated_key_error_does_not_trigger_retry(self):
        self.archive(self.css)
        with patch.object(epub, "read_epub", side_effect=KeyError("unrelated")), \
                self.assertRaisesRegex(ValueError, "unrelated"):
            EpubBookParser(self.config)

if __name__ == '__main__':
    unittest.main()
