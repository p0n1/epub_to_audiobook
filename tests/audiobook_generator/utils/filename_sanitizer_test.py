import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from audiobook_generator.utils.filename_sanitizer import make_safe_filename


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
