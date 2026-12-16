"""Handwritten chapter snapshots for the EPUB reader, independent of TTS."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from audiobook_generator.book_parsers.base_book_parser import get_book_parser
from audiobook_generator.config.general_config import GeneralConfig
from tests.quality.books import write_book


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
