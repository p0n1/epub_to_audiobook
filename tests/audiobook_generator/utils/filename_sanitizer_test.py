import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from audiobook_generator.utils.filename_sanitizer import (
    make_safe_filename,
    plan_chapter_paths,
    render_filename_template,
)


class TestFilenameSanitizer(unittest.TestCase):
    def test_m4b_prefixes_only_windows_device_names(self):
        for title, expected in (
            ("CON", "_CON.m4b"), ("nul", "_nul.m4b"), ("AUX.1", "_AUX.1.m4b"),
            ("COM¹", "_COM1.m4b"), ("Console", "Console.m4b"), ("Book.1", "Book.1.m4b"),
        ):
            with self.subTest(title=title):
                self.assertEqual(make_safe_filename(title, None, ".", ".m4b"), expected)

    def test_normalizes_title_and_replaces_unsafe_characters(self):
        with TemporaryDirectory() as output_dir:
            filename = make_safe_filename('  Ｃhapter  one: "你好"/intro. ', 7, output_dir, "mp3")
        self.assertEqual(filename, "0007_Chapter_one_你好_intro.mp3")

    def test_default_chapter_names(self):
        for idx, title, expected in (
            (5, "Chapter 1: Adventurers", "0005_Chapter_1_Adventurers.mp3"),
            (10, "估值实际上是“功夫” 68", "0010_估值实际上是功夫_68.mp3"),
            (12, "第二章  __商业模式和企业文化", "0012_第二章_商业模式和企业文化.mp3"),
        ):
            with self.subTest(title=title):
                self.assertEqual(make_safe_filename(title, idx, ".", "mp3"), expected)
        self.assertRegex(make_safe_filename("a" * 80, 1, ".", "mp3"), r"^0001_a{60}_[0-9a-f]{8}\.mp3$")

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

    def test_book_values_are_sanitized_before_substitution(self):
        for title, expected in (
            ("Into orbit…", "Into orbit"), ("Into...orbit", "Into orbit"),
            (r"2016年接受浙江大学校友采访\*", "2016年接受浙江大学校友采访"),
            ("a/b", "a_b"), ("a＼b", "a_b"), ("a..b", "a b"),
        ):
            with self.subTest(title=title):
                self.assertEqual(self.render("{idx:04d}_{title}", title), "0003_" + expected)
        self.assertEqual(render_filename_template(
            "{book_title} - {author}", idx=1, title="", book_title="A／B…", author="C\\D\x80E",
        ), "A_B - C_D_E")

    def test_sanitizing_punctuation_only_values_keeps_a_safe_stem(self):
        for value in ("…", "...", "/", "\\", "…／＼"):
            with self.subTest(value=value):
                fields = dict(idx=3, title=value, book_title=value, author=value)
                for template in ("{title}", "{book_title}", "{author}"):
                    self.assertEqual(render_filename_template(template, **fields), "untitled")
                self.assertEqual(self.render("{idx:04d}.{title}.end", value), "0003.untitled.end")

    def test_invalid_templates(self):
        for template in ("{title.__class__}", "{title[0]}", "{title!r}", "{idx:{idx}d}", "{bad}",
                         "{}", "{", "{idx:013d}", "{idx:999999999d}", "{title:4}", "{idx:x}",
                         "../{title}", "dir/{title}", "{title}/x", "..{title}", r"{title}\x",
                         "…{title}", "{title}\0", "\t{title}", "{idx}\x85", "／{title}", "＼{title}",
                         "../escape", "a/b", r"a\b", "a／b", "．．", "CON", "cOm¹", "LPT9.txt",
                         "PRN", "aux", "NUL", "CONIN$", "conout$.txt", "   "):
            with self.subTest(template=template), self.assertRaises(ValueError):
                self.render(template)
        for title in ("con.txt", "NUL", "CONIN$", ".", ".."):
            with self.subTest(title=title), self.assertRaises(ValueError):
                self.render("{title}", title)

    def test_rendered_stem_is_checked_after_truncation(self):
        self.assertEqual(self.render("{title}", "章" * 100), "章" * 85)
        with self.assertRaisesRegex(ValueError, "reserved"):
            render_filename_template("{title}", idx=1, title="CON X",
                                     book_title="", author="", max_bytes=4)

    def test_template_truncates_on_utf8_boundary_for_both_paths(self):
        from pathlib import Path

        from audiobook_generator.book_parsers.base_book_parser import ParsedChapter
        chapter = ParsedChapter(1, "章" * 100, "Text")
        with patch("audiobook_generator.utils.filename_sanitizer._detect_name_max", return_value=64):
            paths = plan_chapter_paths([chapter], ".", "flac", "{title}", "Book", "Author")[1]
        self.assertEqual(Path(paths.audio).stem, Path(paths.text).stem)
        self.assertEqual(Path(paths.audio).stem, "章" * 19)
