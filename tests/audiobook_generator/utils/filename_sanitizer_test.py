import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from audiobook_generator.utils.filename_sanitizer import (
    make_safe_filename,
    plan_chapter_paths,
    render_filename_template,
)


class TestFilenameSanitizer(unittest.TestCase):
    def test_normalizes_title_and_replaces_unsafe_characters(self):
        with TemporaryDirectory() as output_dir:
            filename = make_safe_filename('  Ｃhapter  one: "你好"/intro. ', 7, output_dir, "mp3")
        self.assertEqual(filename, "0007_Chapter_one___你好__intro.mp3")

    def test_punctuation_only_title_falls_back_without_index(self):
        with TemporaryDirectory() as output_dir:
            self.assertEqual(make_safe_filename(" ... ", None, output_dir, ".txt"), "untitled.txt")

    def test_long_unicode_title_fits_filesystem_limit(self):
        with TemporaryDirectory() as output_dir:
            with patch("audiobook_generator.utils.filename_sanitizer._detect_name_max", return_value=64):
                first = make_safe_filename("章节" * 40, 1, output_dir, "mp3")
                second = make_safe_filename("章节" * 40 + "末", 1, output_dir, "mp3")

        self.assertLessEqual(len(first.encode("utf-8")), 64)
        self.assertRegex(first, r"^0001_[章节]+_[0-9a-f]{8}\.mp3$")
        self.assertNotEqual(first, second)

    def test_empty_extension_is_rejected(self):
        with TemporaryDirectory() as output_dir, self.assertRaisesRegex(ValueError, "Extension"):
            make_safe_filename("Chapter", 1, output_dir, "")


class TestFilenameTemplates(unittest.TestCase):
    def render(self, template, title="Beginning"):
        return render_filename_template(template, idx=3, title=title, book_title="Book", author="Author")

    def test_allowed_fields_width_and_normalization(self):
        self.assertEqual(self.render("{idx:03d} - {title}"), "003 - Beginning")
        self.assertEqual(self.render("{book_title}_{idx:04d}"), "Book_0003")
        self.assertEqual(self.render("{author} {idx} {title}", "Ｈi\0!"), "Author 3 Hi_!")
        self.assertEqual(self.render("{idx:012d}"), "000000000003")

    def test_invalid_templates(self):
        for template in ("{title.__class__}", "{title[0]}", "{title!r}", "{idx:{idx}d}", "{bad}",
                         "{}", "{", "{idx:013d}", "{idx:999999999d}", "{title:4}", "{idx:x}",
                         "../escape", "a/b", r"a\b", "a／b", "．．", "CON", "cOm¹", "LPT9.txt",
                         "PRN", "aux", "NUL", "CONIN$", "conout$.txt", "   "):
            with self.subTest(template=template), self.assertRaises(ValueError):
                self.render(template)
        for title in ("a/b", "a＼b", "a..b", "con.txt"):
            with self.subTest(title=title), self.assertRaises(ValueError):
                self.render("{title}", title)

    def test_template_truncates_on_utf8_boundary_for_both_paths(self):
        from pathlib import Path

        from audiobook_generator.book_parsers.base_book_parser import ParsedChapter
        chapter = ParsedChapter(1, "章" * 100, "old", "Text")
        with patch("audiobook_generator.utils.filename_sanitizer._detect_name_max", return_value=64):
            paths = plan_chapter_paths([chapter], ".", "flac", "{title}", "Book", "Author")[1]
        self.assertEqual(Path(paths.audio).stem, Path(paths.text).stem)
        self.assertEqual(Path(paths.audio).stem, "章" * 19)
