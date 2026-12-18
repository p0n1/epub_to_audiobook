import unittest
from random import Random

from audiobook_generator.utils.utils import split_text


class TestSplitText(unittest.TestCase):
    def test_missing_language_defaults_to_english(self):
        text = "Hello world. Second sentence."
        self.assertEqual(split_text(text, 50, None), [text])

    def test_input_file(self):
        with open("tests/long_text.txt", encoding="utf-8") as f:
            text = f.read()

        max_chars = 400
        chunks = split_text(text, max_chars, "zh-CN")
        self.assertTrue(all(len(chunk) <= max_chars for chunk in chunks))
        self.assertEqual("".join("".join(chunks).split()), "".join(text.split()))

    def test_marker_integrity_and_paragraph_boundaries(self):
        text = "Opening\n\nSecond paragraph\n\n中文。abc@BRK#def@BRK#@BRK#fin"
        self.assertEqual(split_text(text, 100, None), [text])
        self.assertEqual(split_text(text, 12, None)[0], "Opening")
        for limit in range(5, len(text)):
            chunks = split_text(text, limit, "zh-CN")
            self.assertTrue(all(0 < len(chunk) <= limit for chunk in chunks))
            self.assertEqual(sum(chunk.count("@BRK#") for chunk in chunks), 3)
            self.assertEqual("".join("".join(chunks).split()), "".join(text.split()))
        with self.assertRaises(ValueError):
            split_text(text, 4, None)

    def test_tiny_limits_keep_non_whitespace_in_order(self):
        for limit in range(1, 10):
            text = "abc.\n\nXYZ 中文！“Done.” /test"
            chunks = split_text(text, limit, None)
            self.assertTrue(all(0 < len(chunk) <= limit for chunk in chunks))
            self.assertEqual("".join("".join(chunks).split()), "".join(text.split()))

    def test_seeded_multilingual_splits(self):
        rng = Random(1218)
        tokens = ["甲", "a", " ", "。", "\t", "\n", "\n\n", "@BRK#", "a\u0301", "\u200d", "’", "🍩", "العربية", "!", "：", "…"]
        for case in range(5000):
            text = "".join(rng.choices(tokens, k=rng.randrange(1, 50)))
            limit = rng.randrange(5, 100)
            language = rng.choice(["en-US", "zh-CN", "ja", "ar", "fr", None])
            context = (case, limit, language, text)
            chunks = split_text(text, limit, language)
            self.assertTrue(all(0 < len(c) <= limit for c in chunks), context)
            self.assertEqual(sum(c.count("@BRK#") for c in chunks), text.count("@BRK#"), context)
            self.assertEqual("".join("".join(chunks).split()), "".join(text.split()), context)


if __name__ == "__main__":
    unittest.main()
