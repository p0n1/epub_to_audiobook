"""Handwritten chapter snapshots for the EPUB reader, independent of TTS."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from audiobook_generator.book_parsers.base_book_parser import get_book_parser
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.conversion_service import ConversionService
from tests.quality.books import write_anchored_book, write_book


class BookSnapshots(unittest.TestCase):
    def check_book(self, language, expected, *, notes="keep"):
        path = Path(self.enterContext(TemporaryDirectory())) / f"{language}.epub"
        write_book(path, language)
        config = GeneralConfig(input_file=str(path), title_mode="auto", newline_mode="double",
                               language="zh-CN" if language == "zh" else language, footnote_mode=notes)
        chapters = get_book_parser(config).get_parsed_chapters("\n\n")
        self.assertEqual(len(chapters), len(expected))
        for index, (chapter, (title, text)) in enumerate(zip(chapters, expected, strict=True), 1):
            with self.subTest(language=language, notes=notes, chapter=index):
                self.assertEqual((chapter.idx, chapter.display_title), (index, title))
                self.assertMultiLineEqual(chapter.text, text)

    def test_single_file_navigation(self):
        for nav in ("nav", "ncx"):
            with self.subTest(nav=nav):
                path = Path(self.enterContext(TemporaryDirectory())) / "book.epub"
                write_anchored_book(path, nav)
                parser = get_book_parser(GeneralConfig(input_file=str(path), title_mode="auto", newline_mode="double"))
                self.assertEqual(parser.get_chapters(" "), [("Morning", "Dawn Low."), ("Evening", "High.")])

    def test_english_spine_and_navigation(self):
        self.check_book("en", [
            ("Fog", "At dawn\n\nFog hid the red buoy."),
            ("Bell", "One ring.\n\nThen two.\n\nWe turned east."),
            ("Harbor", "The harbor lights came into view.\n\nHome at last!"),
        ])

    def test_chinese_cross_document_note(self):
        self.check_book("zh", [
            ("渡口", "小船泊在汀洲（注解：水边的小洲。 回到正文）旁。\n\n月亮升起来了。"),
        ], notes="inline")
        self.check_book("zh", [
            ("渡口", "小船泊在汀洲旁。\n\n月亮升起来了。"),
        ], notes="remove")

    def test_japanese_heading_and_list(self):
        self.check_book("ja", [
            ("朝の市場", "朝の市場\n\n「何を買う？」\n\n赤いりんご。\n\n青い梅。"),
        ])

    def test_spanish_entities_and_title_fallback(self):
        # Issue #177 inspired this sample. No original EPUB was provided.
        self.check_book("es", [
            ("Café & limón", "¡Qué día! —dijo Inés.\n\n¿Otro café, señor?"),
        ])

    def test_epub3_markup(self):
        self.check_book("markup", [("旅", "Sketch旅\n\n東京D旅へ。")])

    def test_dense_links_use_first_id(self):
        from unittest.mock import patch

        from bs4 import Tag

        find = Tag.find

        def counted_find(tag, *args, **kwargs):
            self.assertNotIn("id", kwargs, "Repeated fragment search instead of indexed lookup")
            return find(tag, *args, **kwargs)

        with patch.object(Tag, "find", counted_find):
            self.check_book("links", [("Story", "X" * 300 + "\n\nDuplicate ID")], notes="remove")


# Public-domain texts from Project Gutenberg (US): Laozi #7337 and Akutagawa
# #1982 in full, excerpts from Cervantes #2000 and Voltaire #4650.
# Mary Shelley's Frankenstein, chapter 5 and its note, from Standard Ebooks
# (standardebooks.org/ebooks/mary-shelley/frankenstein). Excerpts repack
# original XHTML without artwork or stylesheets.
class CorpusSnapshots(unittest.TestCase):
    def test_book_language_and_voice_suggestions(self):
        for name, language, source, suggestion in (
            ("zh_daodejing_pg7337", "zh-Hant", "text", "zh-TW"),
            ("ja_rashomon_pg1982", "ja", "metadata", "ja-JP"),
            ("es_quijote_excerpt", "es", "metadata", "es-ES"),
            ("fr_candide_excerpt", "fr", "metadata", "fr-FR"),
            ("se_frankenstein_excerpt", "en", "metadata", None),
        ):
            with self.subTest(book=name):
                path = Path(__file__).with_name("corpus") / (name + ".epub")
                config = GeneralConfig(input_file=str(path), title_mode="auto", newline_mode="double",
                                       tts="edge", language="en-US", preview=True)
                info = ConversionService().inspect_book(config)
                self.assertEqual((info.book_language, info.language_source, info.suggested_language),
                                 (language, source, suggestion))
                self.assertIsNone(info.book_language_warning)
                self.assertEqual((config.language, config.voice_name), ("en-US", None))

    def read(self, name, mode="keep", **options):
        path = Path(__file__).with_name("corpus") / (name + ".epub")
        config = GeneralConfig(input_file=str(path), title_mode="auto", newline_mode="double",
                               footnote_mode=mode, **options)
        return get_book_parser(config).get_parsed_chapters("\n\n")

    def test_daodejing(self):
        chapter, = self.read("zh_daodejing_pg7337")
        self.assertEqual(chapter.display_title, "道德經")
        self.assertNotIn("PROJECT GUTENBERG", chapter.text.upper())
        self.assertIn("同謂之玄。", chapter.text)
        self.assertIn("第二章\n\n天下皆知", chapter.text)
        self.assertIn("難易相成", chapter.text)

    def test_rashomon(self):
        credit, chapter = self.read("ja_rashomon_pg1982")
        self.assertEqual(credit.text, "Produced by Rick Davis")
        self.assertEqual(chapter.display_title, "RASHOMON")
        self.assertIn("右の頬に出来た、大きな面皰（にきび）", chapter.text)
        self.assertIn("勿論　下人は　", chapter.text)
        self.assertIn("問題を", chapter.text)

    def test_quijote(self):
        chapter, = self.read("es_quijote_excerpt")
        self.assertIn("Capítulo V.", chapter.text)
        self.assertTrue(chapter.display_title.startswith("— ¿Irme yo con él? —dijo el muchacho—. Mas, ¡mal año!"))

    def test_candide(self):
        for mode in ("keep", "inline", "remove"):
            with self.subTest(mode=mode):
                chapter, = self.read("fr_candide_excerpt", mode, remove_endnotes=True)
                self.assertIn("volume in-i8.", chapter.text)
                self.assertEqual("[1]" in chapter.text, mode == "keep")
                self.assertEqual("Homélie" in chapter.text, mode != "remove")
                if mode == "inline":
                    self.assertIn("Discours sur l’homme. End of note.), n’est", chapter.text)
                    self.assertIn("ailleurs (Note: Homélie sur l’athéisme. Voyez les Mélanges", chapter.text)

    def test_frankenstein(self):
        story, notes = self.read("se_frankenstein_excerpt")
        self.assertIn("Coleridge", notes.text)
        self.assertIn("Beautiful!—Great God!", story.text)
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                chapter, = self.read("se_frankenstein_excerpt", mode)
                self.assertIn("Doth close behind him tread.", chapter.text)
                self.assertEqual("Coleridge" in chapter.text, mode == "inline")
                self.assertEqual(chapter.display_title, story.display_title)
