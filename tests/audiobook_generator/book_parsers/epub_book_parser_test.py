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
from audiobook_generator.utils.pauses import MarkedText, synthesis_text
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
        chapters = parser.get_chapters("   ")
        self.assertEqual(len(chapters), 24)
        self.assertEqual(chapters[2][0], "Contents")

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

    def test_max_chapter_chars_preserves_paragraphs_and_keys(self):
        paragraphs = ["A" * 59, "@BRK#" + "B" * 54, "C" * 121, "Last."]
        self.add_chapter("a", "<body>" + "".join(f"<p>{p}</p>" for p in paragraphs) + "</body>")
        original, = self.parser.get_parsed_chapters(" @BRK#")
        self.config.max_chapter_chars = 120
        parts = self.parser.get_parsed_chapters(" @BRK#")
        self.assertEqual([c.idx for c in parts], [1, 2, 3])
        self.assertEqual([c.display_title for c in parts],
                         [f"{original.display_title} (part {k})" for k in range(1, 4)])
        self.assertTrue(all(isinstance(c.text, MarkedText) for c in parts))
        self.assertEqual(parts[0].text.paragraphs, tuple(paragraphs[:2]))
        self.assertEqual("\n\n".join(c.text for c in parts), original.text)
        keys = [c.boundary_key for c in parts]
        self.assertEqual(len(set(keys)), 3)
        again = self.parser.get_parsed_chapters("|")
        self.assertEqual(keys, [c.boundary_key for c in again])
        self.assertEqual([c.text for c in again], ["|".join(paragraphs[:2]), *paragraphs[2:]])

    def test_max_chapter_chars_leaves_single_and_small_chapters_intact(self):
        self.add_chapter("a", "<p>" + "A" * 150 + "</p>")
        self.add_chapter("b", "<body><p>Short.</p><p>Story.</p></body>")
        original = self.parser.get_parsed_chapters("|")
        self.assertEqual(len(original), 2)
        self.config.max_chapter_chars = 100
        self.assertEqual(self.parser.get_parsed_chapters("|"), original)

    def test_max_chapter_chars_after_caption_and_drop_cap_cleanup(self):
        self.add_chapter("a", '<body><p><img class="drop-cap" alt="A"/> new day.</p>'
                         '<figure><figcaption>Caption</figcaption></figure><p>Next.</p>'
                         '<p>' + "Z" * 100 + '</p></body>')
        self.config.caption_mode = "remove"
        self.config.max_chapter_chars = 100
        self.assertEqual([c.text for c in self.parser.get_parsed_chapters("|")],
                         ["A new day.|Next.", "Z" * 100])

    def test_numeric_backlink_with_wrong_directory_preserves_prose(self):
        self.add_chapter("a", '<p id="r">See <a href="b.xhtml#p4">[2]</a>.</p>')
        self.add_chapter("b", '<p id="p4">Story <a href="wrong/a.xhtml#r">2</a></p>')
        self.config.footnote_mode = "remove"
        self.assertEqual([text for _, text in self.parser.get_chapters("|")], ["See [2].", "Story 2"])

    def test_invisible_text_in_emptied_notes_wrapper(self):
        self.add_chapter("a", '<body><p>See<a href="#fn1">1</a>.</p><section id="notes">\ufeff'
                         '<aside id="fn1">Note</aside></section><h2>Other</h2><p>Text</p></body>')
        self.book.toc = [epub.Link("a.xhtml#notes", "Notes")]
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                chapters = self.parser.get_chapters("|")
                self.assertEqual(len(chapters), 1)
                self.assertTrue(chapters[0][1].endswith("|Other|Text"))

    def test_repeated_spine_heading_after_cross_document_note_removal(self):
        self.add_chapter("a", '<body><p>Intro</p><aside id="fn1">Note</aside>'
                         '<h2>Arrival</h2><p>Body</p></body>')
        self.book.spine *= 2
        self.add_chapter("b", '<p>See<a href="a.xhtml#fn1">1</a>.</p>')
        self.book.toc = [epub.Link("a.xhtml#missing", "Arrival")]
        self.config.footnote_mode = "remove"
        self.assertEqual([text for _, text in self.parser.get_chapters("|")],
                         ["Intro|Note", "Arrival|Body", "Intro", "Arrival|Body", "See."])

    def test_wave4_wrong_backlink_path_preserves_prose(self):
        self.add_chapter("a", '<p id="r">See <a href="b.xhtml#p4">[2]</a>.</p>')
        self.add_chapter("b", '<p id="p4">Story <a href="wrong/a.xhtml#r">↩</a></p>')
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertTrue(self.parser.get_chapters(" ")[-1][1].startswith("Story"))

    def test_wave4_nested_and_reciprocal_notes(self):
        self.config.footnote_mode = "inline"
        for back in ("", '<a href="#a1">see first</a>'):
            with self.subTest(back=back):
                self.book.spine.clear()
                self.add_chapter(str(len(back)), '<body><p>See<a href="#a1">1</a>.</p>'
                                 '<ol role="doc-endnotes"><li id="a1">First. See <a href="#a2">also</a></li>'
                                 f'<li id="a2">Second.{back}</li></ol></body>')
                text = self.parser.get_chapters(" ")[0][1]
                for note in ("First.", "Second."):
                    self.assertEqual(text.count(note), 1)

    def test_wave4_pull_quote(self):
        self.add_chapter("a", '<body><p id="ref">As <a href="#quote">shown here</a></p>'
                         '<aside id="quote">Pull quote. <a href="#ref">see paragraph</a></aside></body>')
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(self.parser.get_chapters("|")[0][1], "As shown here|Pull quote. see paragraph")

    def test_wave4_single_root_same_document(self):
        self.add_chapter("a", '<body><p>Intro</p><p id="part">Start</p><p id="one">A</p><p id="two">B</p></body>')
        self.book.toc = [(epub.Section("Part", href="a.xhtml#part"),
                          [epub.Link("a.xhtml#one", "One"), epub.Link("a.xhtml#two", "Two")])]
        self.assertEqual(self.parser.get_chapters("|"), [("Intro", "Intro"), ("Part", "Start|A|B")])

    def test_wave4_single_root_across_documents(self):
        self.add_chapter("part", "<body><p>Intro</p></body>")
        self.add_chapter("ch1", '<body><p id="one">A</p><p id="two">B</p></body>')
        self.add_chapter("ch2", '<body><p id="two">C</p></body>')
        for extra, expected in [
            ([], [("One", "A|B"), ("C", "C")]),
            ([epub.Link("ch1.xhtml#two", "Two")], [("One", "A"), ("Two", "B"), ("C", "C")]),
            ([epub.Link("ch2.xhtml#two", "Two")], [("One", "A|B"), ("Two", "C")]),
        ]:
            with self.subTest(expected=expected):
                self.book.toc = [(epub.Section("Part", href="part.xhtml"),
                                  [epub.Link("ch1.xhtml#one", "One"), *extra])]
                self.assertEqual(self.parser.get_chapters("|"), [("Part", "Intro"), *expected])

    def test_wave4_part_boundary_and_other_document_children(self):
        self.add_chapter("part", '<body><p>Intro</p><p id="part">Start</p></body>')
        self.add_chapter("ch1", '<body><p>Opening</p><p id="one">A</p><p id="two">B</p></body>')
        children = [epub.Link("ch1.xhtml#one", "One"), epub.Link("ch1.xhtml#two", "Two")]
        root = epub.Section("Part", href="part.xhtml#part")
        self.book.toc = [(root, children)]
        expected = [("Intro", "Intro"), ("Part", "Start"), ("Opening", "Opening"), ("One", "A"), ("Two", "B")]
        self.assertEqual(self.parser.get_chapters("|"), expected)

    def test_wave4_other_document_children_with_sibling_root(self):
        self.add_chapter("a", "<body>Intro</body>")
        self.add_chapter("part", "<body>Start</body>")
        self.add_chapter("ch1", '<body><p>Opening</p><p id="one">A</p><p id="two">B</p></body>')
        children = [epub.Link("ch1.xhtml#one", "One"), epub.Link("ch1.xhtml#two", "Two")]
        for count in (1, 2):
            with self.subTest(count=count):
                self.book.toc = [epub.Link("a.xhtml", "Intro"),
                                 (epub.Section("Part", href="part.xhtml"), children[:count])]
                self.assertEqual(len(self.parser.get_chapters("|")), 3 + count)

    def test_wave4_emptied_notes_wrapper(self):
        self.add_chapter("a", '<body><p>See<a href="#fn1">1</a>.</p><section id="notes">'
                         '<aside id="fn1">Note</aside></section><h2>Other</h2><p>Text</p>'
                         '<div id="next"/><p>End</p></body>')
        self.book.toc = [epub.Link("a.xhtml#notes", "Notes"), epub.Link("a.xhtml#next", "Next")]
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                first, last = self.parser.get_chapters("|")
                self.assertTrue(first[1].endswith("|Other|Text"))
                self.assertEqual(last, ("Next", "End"))

    def test_wave4_multiline_heading(self):
        self.add_chapter("a", '<body><p>Intro</p><h2>Chapter<br/><span id="b">Two</span></h2><p>Body</p></body>')
        self.book.toc = [epub.Link("a.xhtml#b", "Chapter Two")]
        self.assertEqual(self.parser.get_chapters("\n\n"),
                         [("Intro", "Intro"), ("Chapter Two", "Chapter\n\nTwo\n\nBody")])

    def test_wave4_empty_label(self):
        self.add_chapter("a", '<body><p>Intro</p><h2>Earlier</h2><p id="b">New</p>'
                         '<h2>Later</h2><a id="c"/><p>End</p></body>')
        self.book.toc = [epub.Link("a.xhtml#b", ""), epub.Link("a.xhtml#c", "")]
        self.assertEqual([text for _, text in self.parser.get_chapters("|")], ["Intro|Earlier", "New", "Later|End"])

    def test_wave4_repeated_spine(self):
        self.add_chapter("a", "<body><p>Intro</p><h2>Arrival</h2><p>Body</p></body>")
        self.book.spine *= 2
        self.book.toc = [epub.Link("a.xhtml#missing", "Arrival")]
        self.assertEqual(self.parser.get_chapters("|"), [("Intro", "Intro"), ("Arrival", "Arrival|Body")] * 2)

    def test_wave4_navigation_before_split(self):
        self.add_chapter("a", '<body><nav>Contents</nav><h2 id="b">Arrival</h2><p>Body</p></body>')
        self.book.toc = [epub.Link("a.xhtml#b", "")]
        self.assertEqual(self.parser.get_chapters("|")[-1], ("Arrival", "Arrival|Body"))

    def test_wave4_numeric_title(self):
        self.add_chapter("a", "<body>Story</body>")
        self.book.toc = [epub.Link("a.xhtml", "1984")]
        self.assertEqual(self.parser.get_chapters("|"), [("1984", "Story")])

    def test_wave4_invisible_markers(self):
        self.add_chapter("a", '<body><p>See<a href="#detail">\ufeff[1]</a>.</p><aside id="detail">Linked</aside>'
                         '<p>More[2].</p><p class="footnote">\ufeff[2] Plain</p></body>')
        self.config.footnote_mode = "remove"
        self.assertEqual(self.parser.get_chapters("|")[0][1], "See.|More.")

    def test_unconfirmed_references_keep_both_sides(self):
        self.add_chapter("one", '<body><p>See <a href="two.xhtml#p4">[2]</a>.</p>'
                         '<p>See <a href="#p4">[2]</a>.</p><p id="p4">Ordinary prose.</p>'
                         '<p id="ref"><a href="#box">see box</a> <a href="#tip">tip</a> '
                         '<a href="#other">see also</a> <a href="#arrow"><sup>2</sup></a></p>'
                         '<aside id="box">Quote.</aside><p class="note" id="tip">Advice.</p>'
                         '<p id="other"><a href="#ref">related</a></p>'
                         '<p id="arrow">More <a href="#other">↩</a></p></body>')
        self.add_chapter("two", '<p id="p4">Under the bench...</p>')
        for mode in ("remove", "inline"):
            self.config.footnote_mode = mode
            self.assertEqual([c.text for c in self.parser.get_parsed_chapters(" ")], [
                "See [2]. See [2]. Ordinary prose. see box tip see also 2 Quote. Advice. related More ↩",
                "Under the bench..."])

    def test_prose_link_to_note_like_id_preserves_both_chapters(self):
        self.add_chapter("one", '<p>See <a href="two.xhtml#n1">the next chapter</a> for the answer.</p>')
        self.add_chapter("two", '<p id="n1">The answer was blue.</p>')
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual([c.text for c in self.parser.get_parsed_chapters(" ")], [
                    "See the next chapter for the answer.", "The answer was blue."])

    def test_weak_note_identifiers_need_citation_evidence(self):
        self.add_chapter("one", '<body><p>Read <a href="#passage">the story</a> and '
                         '<a href="#box">the quote</a>.<a href="#n2">2</a></p>'
                         '<p id="note-2026"><span id="passage"/>Story.</p>'
                         '<p class="n1" id="box">Quote.</p><p id="n2">Explanation.</p></body>')
        for mode, expected in (("remove", "Read the story and the quote. Story. Quote."),
                               ("inline", "Read the story and the quote. (Note: Explanation. End of note.) Story. Quote.")):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(self.parser.get_chapters(" ")[0][1], expected)

    def test_letter_citation_needs_a_note_like_target(self):
        self.add_chapter("one", '<p>Read<a href="two.xhtml#footnote-1">[a]</a> and '
                         '<a href="two.xhtml#box">[B]</a>.</p>')
        self.add_chapter("two", '<body><aside id="footnote-1">Text.</aside>'
                         '<aside id="box">Quote.</aside></body>')
        for mode, expected in (("remove", "Read and [B]."),
                               ("inline", "Read (Note: Text. End of note.) and [B].")):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual([c.text for c in self.parser.get_parsed_chapters(" ")], [expected, "Quote."])

    def test_backlink_must_resolve_to_actual_citation(self):
        self.add_chapter("a", '<body><p id="ref">Original</p><p id="ref">See <a href="#p4">[2]</a>.</p>'
                         '<p id="p4">Ordinary prose. <a href="#ref">↩</a></p></body>')
        for mode in ("remove", "inline"):
            self.config.footnote_mode = mode
            self.assertEqual(self.parser.get_chapters(" ")[0][1], "Original See [2]. Ordinary prose. ↩")

    def test_marker_with_real_return_link_and_explicit_reference(self):
        self.add_chapter("a", '<body><p id="ref">A<a href="#p4">[2]</a> and '
                         'B<a role="doc-noteref" href="#p5">here</a>.</p>'
                         '<p id="p4">First. <a href="#ref">↩</a></p><p id="p5">Second.</p></body>')
        self.config.footnote_mode = "remove"
        self.assertEqual(self.parser.get_chapters(" ")[0][1], "A and B.")

    def test_notes_ancestor_and_protected_url(self):
        self.add_chapter("a", '<body><p>See<a href="#filepos1">1</a>.</p>'
                         '<ol role="doc-endnotes"><li id="filepos1">https://example.org</li></ol></body>')
        self.config.remove_urls = True
        self.config.footnote_mode = "inline"
        self.assertEqual(self.parser.get_chapters(" ")[0][1], "See (Note: https://example.org End of note.) .")

    def test_split_modes_and_hygiene(self):
        from itertools import product

        self.add_chapter("a", '<body><p>Opening</p><section id="a"><h2>\ufeffTitle<br/>One</h2>'
                         '<p>co\u00adoperate\nnow ht\u2060tps://example.org</p></section>'
                         '<a name="b"/><h2>Second</h2><p>beautiful!\u2060—Great\u200b\u200c\u200d'
                         '<a href="#fn1">[1]</a></p><aside id="fn1">Detail</aside></body>')
        self.book.toc = [epub.Link("a.xhtml#a", "\ufeffFirst"), epub.Link("a.xhtml#b", "2")]
        rules = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rules"
        rules.write_text("cooperate==help\n")
        self.config.remove_urls = True
        for title, newline, notes, replace in product(
            ("auto", "tag_text", "first_few"), ("single", "double", "none"),
            ("keep", "inline", "remove"), (None, str(rules)),
        ):
            with self.subTest(title=title, newline=newline, notes=notes, replace=replace):
                self.config.title_mode = title
                self.config.newline_mode = newline
                self.config.footnote_mode = notes
                self.config.search_and_replace_file = replace
                chapters = self.parser.get_parsed_chapters("|")
                self.assertEqual([c.idx for c in chapters], [1, 2, 3])
                self.assertEqual([c.boundary_key for c in chapters],
                                 [("a.xhtml", 0, 0, 1), ("a.xhtml", 0, 1, 4),
                                  ("a.xhtml", 0, 4, 7 if notes == "keep" else 6)])
                word = "help" if replace else "cooperate"
                suffix = {"keep": "[1]|Detail", "inline": " (Note: Detail End of note.)", "remove": ""}[notes]
                self.assertEqual([c.text for c in chapters], [
                    "Opening", "Title|One|" + word + ("|" if newline == "single" else " ") + "now",
                    "Second|beautiful!—Great\u200b\u200c\u200d" + suffix])
                self.assertEqual([c.display_title for c in chapters][1:], {
                    "auto": ["First", "Second"], "tag_text": ["Title One", "Second"],
                    "first_few": [c.text.replace("|", " ")[:60] for c in chapters[1:]],
                }[title])

    def test_captions_and_deleted_targets_never_recover_as_boundaries(self):
        self.add_chapter("a", '<body><p>Start<a href="#fn1">[1]</a></p><aside id="fn1">Note</aside>'
                         '<figure><img/><h2>Picture</h2></figure><h2>Later</h2><p>End</p></body>')
        self.book.toc = [epub.Link("a.xhtml#missing", "Picture"), epub.Link("a.xhtml#fn1", "Later")]
        self.config.footnote_mode = "remove"
        for mode in ("auto", "first_few", "tag_text"):
            self.config.title_mode = mode
            chapter, = self.parser.get_parsed_chapters(" ")
            self.assertEqual(chapter.text, "Start Picture Later End")
            self.assertIsNone(chapter.boundary_key)

    def test_exact_anchor_precedes_recovery_and_first_duplicate_wins(self):
        self.add_chapter("a", '<body><p>Start</p><h2 id="x">Later</h2><p id="x">End</p></body>')
        self.book.toc = [epub.Link("a.xhtml#missing", "Later"), epub.Link("a.xhtml#x", "Finale")]
        self.assertEqual(self.parser.get_chapters(" "), [("Start", "Start"), ("Finale", "Later End")])

    def test_split_tag_text_uses_first_heading_in_slice(self):
        self.add_chapter("a", '<body><h1>Start</h1><h3 id="b">Second</h3><h1>Later</h1></body>')
        self.book.toc = [epub.Link("a.xhtml#b", "2000")]
        self.config.title_mode = "tag_text"
        self.assertEqual(self.parser.get_chapters(" "), [("Start", "Start"), ("Second", "Second Later")])

    def test_heading_recovery_and_pullback(self):
        self.add_chapter("a", '<body><h1>One</h1><p>Start</p><h2>Two</h2><a id="two"/>'
                         '<p>Middle</p><h3>Other</h3><p id="three">End</p>'
                         '<h2>Again</h2><h2>Again</h2><h2>Four</h2></body>')
        self.book.toc = [epub.Link("a.xhtml#" + key, label) for key, label in [
            ("one", "One"), ("two", "Two"), ("three", "Three"), ("bad", "Again"),
            ("lost", "Missing"), ("four", "Four")]]
        self.assertEqual(self.parser.get_chapters(" "), [
            ("One", "One Start"), ("Two", "Two Middle Other"), ("Three", "End Again Again"), ("Four", "Four")])

    def test_branch_selection_and_empty_slice(self):
        self.add_chapter("a", '<body><p>Intro</p><p id="one">One</p><p id="sub">Sub</p>'
                         '<p id="two">Two</p></body>')
        self.add_chapter("b", '<p>Three</p>')
        self.add_chapter("c", '<p>Unlisted</p>')
        self.book.toc = [(epub.Section("Book"), [
            (epub.Section("Part", href="a.xhtml"), [
                (epub.Section("First", href="a.xhtml#one"), [epub.Link("a.xhtml#sub", "Sub")]),
                epub.Link("a.xhtml#two", "Second"), epub.Link("b.xhtml", "Third")]),
            epub.Link("b.xhtml", "Third")])]
        self.assertEqual(self.parser.get_chapters(" "), [
            ("Part", "Intro"), ("First", "One Sub"), ("Second", "Two"), ("Third", "Three"),
            ("Unlisted", "Unlisted")])
        rules = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rules"
        rules.write_text("Two==\n")
        self.config.search_and_replace_file = str(rules)
        self.assertEqual([(c.idx, c.text) for c in self.parser.get_parsed_chapters(" ")],
                         [(1, "Intro"), (2, "One Sub"), (3, "Three"), (4, "Unlisted")])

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

    def test_image_drop_caps_restore_the_written_initial(self):
        self.add_chapter(
            "cap",
            '<body><h1>Chapter One</h1>'
            '<p><span class="letra">\n<img src="m.png" alt="M"/>\n</span>R. BENNET.</p>'
            '<p><img class="drop-cap" alt="&quot;I" src="i.png"/>T happened."</p>'
            '<p><span class="dropcap"><img alt="e\u0301" src="e.png"/></span><em>lan</em> arrived.</p>'
            '<p><span class="letra"><img alt="𠮷" src="y.png"/></span>野出發。</p>'
            '<p><img class="drop-cap" alt="A" src="a.png"/> new day.</p>'
            '<p><span class="letra">\n“<img alt="I" src="i.png"/>\n</span> HAVE been thinking.”</p>'
            '<p><span class="letra">“<img alt="“M" src="m.png"/></span>Y dear.”</p>'
            '<p><span class="letra">« <img alt="E" src="e.png"/></span>lle arrive. »</p>'
            '<p>«\u202fElle arrive aussi. »</p>'
            '</body>',
        )
        self.assertEqual(self.parser.get_chapters(" "), [
            ("Chapter One", 'Chapter One MR. BENNET. "IT happened." e\u0301lan arrived. 𠮷野出發。 A new day. '
             '“I HAVE been thinking.” “MY dear.” « Elle arrive. » « Elle arrive aussi. »'),
        ])

    def test_other_image_alts_are_not_read_as_drop_caps(self):
        self.add_chapter(
            "ordinary",
            '<body><h1>Pictures</h1>'
            '<p><img alt="M" src="icon.png"/>akes no sense.</p>'
            '<p><span class="uncletra"><img alt="M" src="icon.png"/></span>Not marked.</p>'
            '<p>See <span class="letra"><img alt="M" src="icon.png"/></span>the icon.</p>'
            '<p><span class="letra"><img alt="Portrait" src="photo.png"/></span>Long alt.</p>'
            '<p><img class="drop-cap" alt=" " src="space.png"/>Blank alt.</p>'
            '<p><img class="drop-cap" alt="7" src="digit.png"/>Digit alt.</p>'
            '<p><img class="drop-cap" alt="A" role="presentation" src="icon.png"/>Decorative.</p>'
            '<p><span class="drop-cap"><img alt="H" hidden="" src="h.png"/></span>Hidden image.</p>'
            '<p><span class="drop-cap" aria-hidden="true"><img alt="H" src="h.png"/></span>Hidden ancestor.</p>'
            '<p><span class="letra" style="visibility: hidden"><img alt="H" src="h.png"/></span>Hidden style.</p>'
            '<figure><p><span class="letra"><img alt="P" src="p.png"/></span>Portrait.</p></figure>'
            '<p><span class="letra"><img alt="D" src="d.png"/>D</span>uplicate.</p>'
            '<p><span class="letra"><img alt="M" src="m.png"/><img alt="R" src="r.png"/></span>ultiple.</p>'
            '<p><span class="letra">“<img alt="«M" src="m.png"/></span>ixed cue.</p>'
            '<p><img class="drop-cap" alt="X" src="x.png"/><br/>After break.</p>'
            '<p><img class="drop-cap" alt="X" src="x.png"/></p>'
            '</body>',
        )
        self.assertEqual(self.parser.get_chapters(" "), [
            ("Pictures", "Pictures akes no sense. Not marked. See the icon. Long alt. Blank alt. "
             "Digit alt. Decorative. Hidden image. Hidden ancestor. Hidden style. "
             "Portrait. Duplicate. ultiple. “ixed cue. After break."),
        ])

    def test_drop_cap_skips_styles_and_dimensions_it_cannot_render(self):
        for label, markup in [
            ("calc alongside display", '<p><img class="drop-cap" alt="X" '
             'style="display:none; width:calc(1em + 2px)"/>Prose.</p>'),
            ("rgb alongside visibility", '<p><img class="drop-cap" alt="X" '
             'style="visibility:hidden; color:rgb(12,34,56)"/>Prose.</p>'),
            ("ancestor visibility", '<div style="visibility:hidden; scale:calc(1 + 1)">'
             '<p><img class="drop-cap" alt="X"/>Prose.</p></div>'),
            ("off-screen position", '<p><img class="drop-cap" alt="X" '
             'style="position:absolute; top:-9999px"/>Prose.</p>'),
            ("invalid override", '<p><img class="drop-cap" alt="X" '
             'style="display:none; display:bogus"/>Prose.</p>'),
            ("no opacity", '<p><img class="drop-cap" alt="X" style="opacity:0%"/>Prose.</p>'),
            ("important no opacity", '<p><img class="drop-cap" alt="X" style="opacity: 0 ! important"/>Prose.</p>'),
            ("replaced display contents", '<p><img class="drop-cap" alt="X" '
             'style="display:contents"/>Prose.</p>'),
            ("collapsed sizing", '<p><img class="drop-cap" alt="X" '
             'style="width:0; height:0"/>Prose.</p>'),
            ("collapsed HTML dimensions", '<p><img class="drop-cap" alt="X" '
             'width="0" height="0"/>Prose.</p>'),
            ("invalid HTML dimension unit", '<p><img class="drop-cap" alt="X" width="64garbage"/>Prose.</p>'),
            ("wrapper content visibility", '<p><span class="letra" '
             'style="display:inline-block; content-visibility:hidden"><img alt="X"/></span>Prose.</p>'),
            ("document ancestor", '<body style="transform:scale(0)"><p><img class="drop-cap" alt="X"/>'
             'Prose.</p></body>'),
        ]:
            self.add_chapter(label, markup)
        self.add_chapter("visible", '<p><img class="drop-cap" alt="P" '
                         'style="display:inline; width:1em"/>rose.</p>')
        self.add_chapter("transparent style attribute",
                         '<p><img class="drop-cap" alt="P" style="  "/>rose.</p>')
        self.add_chapter("positive dimensions", '<p><img class="drop-cap" alt="P" width="64" height="64"/>rose.</p>')
        self.add_chapter("paragraph layout style", '<p style="text-indent:0"><span class="letra"><img alt="P"/></span>rose.</p>')
        self.add_chapter("ordinary text", '<p>Prose <span style="display:none; width:calc(1em + 2px)">'
                         'unaffected</span> by image rules.</p>')
        self.assertEqual([text for _, text in self.parser.get_chapters(" ")],
                         ["Prose."] * 17 + ["Prose unaffected by image rules."])

    def test_pg1342_image_drop_caps(self):
        self.add_chapter(
            "pg1342-2",
            '<p class="nind"><span class="letra"><img src="images/i_m.jpg" '
            'width="64" height="64" alt="M"/></span>R. BENNET was so odd a mixture...</p>',
        )
        self.add_chapter(
            "pg1342-3",
            '<p class="nind"><span class="letra"><img src="images/i_n.jpg" alt="N"/></span>'
            'OT all that Mrs. Bennet...</p>',
        )
        text = " ".join(text for _, text in self.parser.get_chapters(" "))
        self.assertIn("MR. BENNET", text)
        self.assertNotRegex(text, r"(?<!M)R\. BENNET")
        self.assertIn("NOT all", text)

    def test_drop_cap_does_not_repeat_an_adjacent_text_initial(self):
        self.add_chapter(
            "fallback",
            '<body><h1>Letters</h1>'
            '<p><span class="letra"><img alt="M" src="m.png"/></span>'
            '<span style="position:absolute; left:-9999px">M</span>arina arrived.</p>'
            '<p><span class="letra"><img alt="e\u0301" src="e.png"/></span><span>é</span>lan.</p>'
            '<p><span class="letra"><img alt="M" src="m.png"/></span><em>mm</em> said Marina.</p>'
            '<p><span class="letra"><img alt="M" src="m.png"/></span>'
            '<span><span style="position:absolute; left:-9999px">M</span>arina</span> left.</p>'
            '<p><span class="letra"><img alt="e\u0301" src="e.png"/></span>'
            '<span><em>é</em>lan</span> remained.</p>'
            '<p><img class="drop-cap" alt="M" src="m.png"/>M<em>arina</em> returned.</p>'
            '</body>',
        )
        self.assertEqual(self.parser.get_chapters(" "), [
            ("Letters", "Letters Marina arrived. élan. Mmm said Marina. Marina left. "
             "élan remained. Marina returned."),
        ])

    def test_rev_w2a_removed_credit_lines(self):
        for key, attrs in (("hidden", 'hidden="hidden"'), ("pg", 'id="pg-footer" class="pg-boilerplate"')):
            self.add_chapter(key, f'<body><img/><p {attrs}>Copyright 1894 by Allen.<br/>A</p>'
                             '<p>Story begins.</p></body>')
        for mode in ("keep", "remove"):
            with self.subTest(mode=mode):
                self.config.caption_mode = mode
                self.assertEqual(self.parser.get_chapters("|"), [("Story begins.", "Story begins.")] * 2)

    def test_rev_w2a_figure_prose(self):
        self.add_chapter("a", '<body><div class="figcenter"><img/><p>The copyright was discussed.</p></div>'
                         '<p>Story begins.</p></body>')
        self.config.caption_mode = "remove"
        self.assertEqual(self.parser.get_chapters("|")[0][1], "The copyright was discussed.|Story begins.")

    def test_rev_w2a_illustrated_heading(self):
        self.add_chapter("a", '<body><div class="figcenter"><h2><img/><span>序章</span><br/>'
                         '<span class="caption">Plate</span></h2></div><p>Story begins.</p></body>')
        self.config.caption_mode = "remove"
        self.assertEqual(self.parser.get_chapters("|"), [("序章", "序章|Story begins.")])

    def test_rev_w2a_nested_picture_boundary(self):
        self.add_chapter("a", '<body><p>Start</p><figure><img/><div><h2>Picture</h2></div></figure>'
                         '<p>Story begins.</p></body>')
        self.book.toc = [epub.Link("a.xhtml#missing", "Picture")]
        self.assertEqual(self.parser.get_chapters("|"), [("Picture", "Start|Picture|Story begins.")])

    def test_rev_w2a_article_prefix(self):
        self.add_chapter("a", '<body><figure><img/><figcaption>A</figcaption></figure><p>Story begins.</p></body>')
        self.book.toc = [epub.Link("a.xhtml", "A New Day")]
        self.assertEqual(self.parser.get_chapters("|")[0][0], "A New Day")

    def test_rev_w2a_joined_prefix(self):
        self.add_chapter("a", '<body><h2><img/><span class="caption">Plate</span>Dawn</h2></body>')
        self.book.toc = [epub.Link("a.xhtml", "PlateDawn")]
        self.assertEqual(self.parser.get_chapters("|")[0][0], "Dawn")

    def test_rev_w2a_license_heading(self):
        self.add_chapter("a", '<body><h2>THE FULL PROJECT GUTENBERG™ LICENSE</h2><p>Story begins.</p></body>')
        for mode in ("auto", "tag_text"):
            with self.subTest(mode=mode):
                self.config.title_mode = mode
                self.assertEqual(self.parser.get_chapters("|")[0][0], "Story begins.")

    def test_pg1342_illustrations(self):
        caption = "I hope Mr. Bingley will like it"
        credit = "[Copyright 1894 by George Allen.]"
        story = "The copyright was discussed."
        self.add_chapter("ii", f'<body><h2><img/><br/><span class="caption">{caption}</span>'
                         f'<br/>CHAPTER II.</h2><p><img class="dropcap" alt="T"/>he copyright was discussed.</p></body>')
        self.add_chapter("iii", '<body><div class="figcenter"><img/><p>He rode a black horse.</p></div>'
                         f'<p>{credit}</p><h2>CHAPTER III.</h2><p>{story}</p></body>')
        self.book.toc = [epub.Link("ii.xhtml", caption + " CHAPTER II."),
                         epub.Link("iii.xhtml", "He rode a black horse. CHAPTER III.")]
        for mode in ("keep", "remove"):
            with self.subTest(mode=mode):
                self.config.caption_mode = mode
                self.assertEqual(self.parser.get_chapters("|"), [
                    ("CHAPTER II.", (caption + "|" if mode == "keep" else "") + "CHAPTER II.|" + story),
                    ("CHAPTER III.", (f"He rode a black horse.|{credit}|" if mode == "keep" else "")
                     + "CHAPTER III.|" + story),
                ])

    def test_illustration_credit_does_not_consume_following_text(self):
        self.add_chapter("a", '<body><div class="figleft"><img/><span class="figcaption">View</span></div>'
                         '<h2>Copyright 1894 by George Allen.<br/>CHAPTER IV.</h2>'
                         '<div class="figright"><img/></div><p>Copyright 1894 by Allen. We read on.</p></body>')
        self.config.caption_mode = "remove"
        self.assertEqual(self.parser.get_chapters("|"), [
            ("CHAPTER IV.", "CHAPTER IV.|Copyright 1894 by Allen. We read on."),
        ])

    def test_caption_only_label_and_credit_context(self):
        self.add_chapter("a", '<body><figure><img/><figcaption>Plate</figcaption></figure>'
                         '<p>Illustration by Jane Doe.</p><p>Story begins.</p><p>Copyright 1894 by Author.</p></body>')
        self.book.toc = [epub.Link("a.xhtml", "Plate")]
        for mode in ("auto", "tag_text", "first_few"):
            self.config.title_mode = mode
            self.assertEqual(self.parser.get_chapters(" ")[0][0], "Story begins. Copyright 1894 by Author.")
        self.config.caption_mode = "remove"
        self.assertEqual(self.parser.get_chapters(" ")[0][1], "Story begins. Copyright 1894 by Author.")

    def test_epub2_license_title_after_boilerplate_removal(self):
        license_title = "THE FULL PROJECT GUTENBERG™ LICENSE"
        self.add_chapter("a", f'<html><head><title>{license_title}</title></head><body>'
                         f'<div class="pg-boilerplate">{license_title}</div><p>Story begins.</p></body></html>')
        for mode in ("auto", "tag_text"):
            self.config.title_mode = mode
            self.assertEqual(self.parser.get_chapters(" "), [("Story begins.", "Story begins.")])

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

    def test_inline_note_detection_follows_actual_insertions_on_each_parse(self):
        self.add_chapter("a", "<p>Before.</p>")
        self.config.footnote_mode = "inline"
        self.parser.get_chapters(" ")
        self.assertFalse(self.parser.has_inline_notes)
        self.add_chapter("b", '<body><p>After[1]</p><p class="footnote">[1] Explanation</p></body>')
        self.parser.get_chapters(" ")
        self.assertTrue(self.parser.has_inline_notes)
        self.config.footnote_mode = "keep"
        self.parser.get_chapters(" ")
        self.assertFalse(self.parser.has_inline_notes)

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

    def test_inline_notes_protect_urls_from_legacy_cleanup(self):
        self.add_chapter("chapter", (
            '<body><p>Read<a href="#note">[1]</a>.</p>'
            '<aside id="note">[1] Download https://example.org/file1.</aside></body>'
        ))
        self.config.footnote_mode = "inline"
        self.config.remove_urls = True
        self.config.remove_endnotes = True
        self.assertIn("(Note: Download https://example.org/file1. End of note.)", self.parser.get_chapters(" ")[0][1])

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
            wrap = "\n\n" if mode == "single" else " "
            expected = "\n\n".join(["Heading", "Word" + wrap + "wrap", "Next", "中文", "“Done!”", "End"])
            for marker in ("   ", ". ", " @BRK#"):
                with self.subTest(mode=mode, marker=marker):
                    chapter, = self.parser.get_parsed_chapters(marker)
                    self.assertEqual(chapter.text, expected)
                    if marker == " @BRK#":
                        self.assertEqual(synthesis_text(chapter.text, "@BRK#"),
                                         (expected.replace("\n\n", " @BRK# "), "@BRK#"))

    def test_literal_markers_and_heading_breaks_are_distinct(self):
        self.add_chapter("a", "<body><h1>Chapter<br/>One</h1><p>Literal @BRK# here</p></body>")
        chapter, = self.parser.get_parsed_chapters(" @BRK#")
        self.assertEqual(chapter.display_title, "Chapter One")
        self.assertEqual(chapter.text, "Chapter\n\nOne\n\nLiteral @BRK# here")
        text, marker = synthesis_text(chapter.text, "@BRK#")
        self.assertNotIn(marker, chapter.text)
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

    def archive(self, extra="", spine="", chapter=True, title="Raw title", body="Spoken.", prefixed=False,
                metadata="<dc:title>Book</dc:title>"):
        from zipfile import ZipFile
        with ZipFile(self.config.input_file, "w") as archive:
            archive.writestr("META-INF/container.xml", """
                <container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>
                <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
                </rootfiles></container>""")
            archive.writestr("OEBPS/content.opf", f"""
                <package xmlns="http://www.idpf.org/2007/opf" version="3.0">
                <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">{metadata}</metadata>
                <manifest>{extra}
                <item id="body" href="chapter.xhtml" media-type="application/xhtml+xml"/>
                </manifest><spine><itemref idref="body"/>{spine}</spine></package>""")
            if chapter:
                tag = "x:title" if prefixed else "title"
                namespace = ' xmlns:x="http://www.w3.org/1999/xhtml"' if prefixed else ""
                archive.writestr("OEBPS/chapter.xhtml", f"<html><head><{tag}{namespace}>{title}</{tag}></head>"
                                 f"<body><p>{body}</p></body></html>")

    css = '<item id="css" href="pgepub.css" media-type="text/css"/>'

    def test_wave4_empty_metadata(self):
        self.archive(metadata="<dc:title/><dc:creator/>")
        parser = EpubBookParser(self.config)
        self.assertEqual(parser.get_book_title(), "Untitled")
        self.assertEqual(parser.get_book_author(), "Unknown")

    def test_wrapped_title_and_author_are_one_line(self):
        self.archive(metadata="<dc:title>\n      Pride and\n      Prejudice\n    </dc:title>"
                              "<dc:creator>\n   Jane\tAusten </dc:creator>")
        parser = EpubBookParser(self.config)
        self.assertEqual(parser.get_book_title(), "Pride and Prejudice")
        self.assertEqual(parser.get_book_author(), "Jane Austen")
        # An ideographic space inside a name is part of the name.
        self.archive(metadata="<dc:title>\n  吾輩は猫である\n</dc:title><dc:creator>\n  夏目\u3000漱石\n</dc:creator>")
        parser = EpubBookParser(self.config)
        self.assertEqual(parser.get_book_title(), "吾輩は猫である")
        self.assertEqual(parser.get_book_author(), "夏目\u3000漱石")

    def test_author_is_the_creator_marked_as_author(self):
        opf = ' xmlns:opf="http://www.idpf.org/2007/opf"'
        cases = {
            "EPUB 2 roles": f'<dc:creator{opf} opf:role="ill">Ill Ustrator</dc:creator>'
                            f'<dc:creator{opf} opf:role="aut">Real Author</dc:creator>',
            "EPUB 3 roles": '<dc:creator id="c1">Ill Ustrator</dc:creator>'
                            '<meta refines="#c1" property="role" scheme="marc:relators">ill</meta>'
                            '<dc:creator id="c2">Real Author</dc:creator>'
                            '<meta refines="#c2" property="role" scheme="marc:relators">aut</meta>',
            "no role after another role": f'<dc:creator{opf} opf:role="trl">Trans Lator</dc:creator>'
                                          '<dc:creator>Real Author</dc:creator>',
            "empty first creator": "<dc:creator/><dc:creator>Real Author</dc:creator>",
        }
        for name, creators in cases.items():
            with self.subTest(name):
                self.archive(metadata="<dc:title>Book</dc:title>" + creators)
                self.assertEqual(EpubBookParser(self.config).get_book_author(), "Real Author")

    def test_author_falls_back_to_the_first_creator(self):
        self.archive(metadata='<dc:title>Book</dc:title>'
                              '<dc:creator id="c1">First Editor</dc:creator>'
                              '<meta refines="#c1" property="role" scheme="marc:relators">edt</meta>'
                              '<dc:creator id="c2">Second Editor</dc:creator>'
                              '<meta refines="#c2" property="role" scheme="marc:relators">edt</meta>')
        self.assertEqual(EpubBookParser(self.config).get_book_author(), "First Editor")

    def test_title_is_the_one_marked_main(self):
        self.archive(metadata='<dc:title id="t1">A Subtitle</dc:title>'
                              '<meta refines="#t1" property="title-type">subtitle</meta>'
                              '<dc:title id="t2">The Main Title</dc:title>'
                              '<meta refines="#t2" property="title-type">main</meta>')
        self.assertEqual(EpubBookParser(self.config).get_book_title(), "The Main Title")

    def test_wave4_invisible_author(self):
        self.archive(metadata="<dc:title>Book</dc:title><dc:creator>A\ufeffB</dc:creator>")
        self.assertEqual(EpubBookParser(self.config).get_book_author(), "AB")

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
