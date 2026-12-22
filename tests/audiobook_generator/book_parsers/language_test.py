import unittest

from audiobook_generator.book_parsers import language
from audiobook_generator.book_parsers.base_book_parser import ParsedChapter

ZH = "这是一个会讲故事的钟，我们每天都来这里听它讲海边的事。" * 12
HANT = "書中記載風雲變幻，東邊傳來長長的鐘聲，樹上的鳥兒飛過廣場。" * 12
EN = "The clock was on the wall and it told us a story about the sea. " * 16


def chapters(*texts):
    return [ParsedChapter(i, "", text) for i, text in enumerate(texts, 1)]


class BookLanguageTest(unittest.TestCase):
    def test_classical_chinese_without_full_width_punctuation_is_mixed(self):
        classical = "道可道\n非常道\n名可名\n非常名\n" * 12
        translation = "The way that can be spoken is not the constant way. The name that can be named is not the eternal name. " * 5
        for metadata in ("en", ("en", "zh")):
            with self.subTest(metadata=metadata):
                self.assertTrue(language.detect_book_language(metadata, chapters(classical, translation)).mixed)

    def test_classical_chinese_with_ascii_punctuation_is_mixed(self):
        classical = "道可道, 非常道. 名可名, 非常名. " * 12
        translation = "The way that can be spoken is not the constant way. The name that can be named is not the eternal name. " * 5
        self.assertTrue(language.detect_book_language("en", chapters(classical, translation)).mixed)

    def test_classical_chinese_short_runs_are_mixed_with_english(self):
        classical = "道可道，非常道。名可名，非常名。無名天地之始，有名萬物之母。" * 4
        translation = "The way that can be spoken is not the constant way. The name that can be named is not the eternal name. " * 5
        hint = language.detect_book_language("en", chapters(classical, translation))
        self.assertTrue(hint.mixed)

    def test_spaced_classical_verse_with_english_translation_is_mixed(self):
        verse = "谷 神不 死  是 謂玄 牝  玄 牝之 門  是 謂天 地 (之) 根 •  绵 绵若 存  用 之不 勤"
        book = chapters(*([verse, EN] * 5))
        hint = language.detect_book_language("en", book)
        self.assertEqual((hint.language, hint.mixed), ("en", True))

    def test_spaced_verse_token_lengths_and_separators(self):
        for line in ("五色 令 人 目盲", "五·色令·人·目盲", "五　色令　人　目盲"):
            with self.subTest(line=line):
                book = chapters(EN, (line + "\n") * 8)
                self.assertTrue(language.detect_book_language("en", book).mixed)

    def test_spaced_han_requires_repeated_verse_and_english_prose(self):
        verse = "五 色令 人 目盲 • 五 音令 人 耳聾\n"
        for tag, book in (
            ("en", chapters(EN, "Li Bai (李 白) wrote about the moon (明 月). " * 16)),
            ("en", chapters(EN, "山 川 草 木 花 鳥 水 火\n" * 8)),
            ("en", chapters(EN, EN, EN, EN, verse * 4)),
            ("en", chapters(EN, "北京 上海 南京 杭州 • 東京 大阪 京都 神戸 " * 8)),
            ("en", chapters(EN, "山 川 草 木 花 鳥 は美しいです。" * 10)),
            ("zh", chapters(verse * 10)),
            ("en", chapters(EN)),
        ):
            with self.subTest(tag=tag, text=book[-1].text[:20]):
                hint = language.detect_book_language(tag, book)
                self.assertEqual((hint.language, hint.mixed), (tag, False))

    def test_multiple_language_tags_are_preserved_and_detect_mixed_text(self):
        body = "道可道，非常道。名可名，非常名。" * 8 + " The way that can be spoken is not the constant way, and the name is eternal. " * 7
        hint = language.detect_book_language(("en", "zh"), chapters(body))
        self.assertTrue(hint.mixed)
        self.assertEqual((hint.language, hint.metadata), ("en", "en"))

    def test_script_incidental_text_does_not_trigger_mixed(self):
        for body in ("English prose with one 字 and a short quote." * 8,
                     "这是一个安静的小村庄，我们一直住在这里。" * 8 + " quoted English " * 2,
                     "これは物語です。" * 30):
            self.assertFalse(language.detect_book_language("en", chapters(body)).mixed)

    def test_clear_chinese_body_corrects_english_tag_even_after_credits(self):
        book = chapters("Credits " * 250 + ZH * 40 + "https://example.org/the/story?of=the&in=a " * 50)
        self.assertEqual(language.book_language("en", book), ("zh", "text"))
        hint = language.detect_book_language(" EN_us ", book)
        self.assertEqual((hint.language, hint.source, hint.metadata, hint.mixed), ("zh", "text", "en-US", False))

    def test_sparse_kana_or_hangul_preserves_chinese_and_bilingual_hints(self):
        for quote in ("の", "한", "かな한"):
            with self.subTest(quote=quote):
                body = ZH * 3 + quote
                self.assertEqual(language.book_language("en-US", chapters(body)), ("zh", "text"))
                hint = language.detect_book_language("en", chapters(body, EN))
                self.assertEqual((hint.language, hint.source, hint.mixed), ("en", "metadata", True))

    def test_kana_and_hangul_must_be_rare_in_count_and_proportion(self):
        for body in (ZH[:120] + "の한", ZH * 6 + "かなかな한국"):
            self.assertEqual(language.book_language("en", chapters(body)), ("en", "metadata"))

    def test_generic_chinese_can_be_refined_even_without_modern_phrases(self):
        self.assertEqual(language.book_language("zh", chapters(HANT)), ("zh-Hant", "text"))
        book = chapters("這是一個安靜的小村莊，我們在這裡生活了很多年。" * 12)
        self.assertEqual(language.book_language("zh", book), ("zh-Hant", "text"))
        for tag in ("zh-CN", "zh-TW", "zh-HK", "zh-Hans", "zh-Hant", "ja", "ko"):
            with self.subTest(tag=tag):
                self.assertEqual(language.book_language(tag, chapters(HANT, ZH)), (tag, "metadata"))

    def test_bilingual_books_keep_the_tag_but_signal_a_choice(self):
        for tag in ("en", "zh-CN", "zh", None):
            for book in (chapters(EN, ZH), chapters((EN + ZH) * 12)):
                with self.subTest(tag=tag, chapters=len(book)):
                    hint = language.detect_book_language(tag, book)
                    self.assertTrue(hint.mixed)
                    self.assertEqual((hint.language, hint.source), (tag, "metadata" if tag else None))

    def test_alternating_translations_with_or_without_a_title_page(self):
        for pairs in (8, 9, 16, 17, 24, 32):
            for title, order in ((["Title"], [EN, ZH]), ([], [ZH, EN])):
                with self.subTest(pairs=pairs, title=bool(title)):
                    book = chapters(*(title + order * pairs))
                    hint = language.detect_book_language("en", book)
                    self.assertEqual((hint.language, hint.source, hint.mixed), ("en", "metadata", True))

    def test_incidental_foreign_text_is_not_bilingual(self):
        for book in (
            chapters(ZH * 10, EN[:70]),
            chapters(ZH, "Mary Bell, John White, Edward West. " * 7, ZH),
            chapters(ZH, "https://example.org/the/story?of=the&in=a " * 70),
            chapters(ZH, "*** END OF THE PROJECT GUTENBERG EBOOK *** " + EN * 30),
            chapters(ZH + " The Full Project Gutenberg License " + EN * 10),
            chapters("Released under the Project Gutenberg License. " + ZH),
        ):
            hint = language.detect_book_language("en", book)
            self.assertFalse(hint.mixed)
            self.assertEqual(hint.language, "zh")

    def test_inserted_note_labels_do_not_count_as_a_translation(self):
        for label in (" (Note: 夜 End of note.) ", "（注解：夜 回到正文）", "（註解：夜 回到正文）"):
            text = ("这是一个安静的小村庄，我们一直住在这里。" + label) * 50
            hint = language.detect_book_language("en", chapters(text))
            self.assertEqual((hint.language, hint.mixed), ("zh", False))

    def test_foreign_prose_and_kanji_are_not_chinese(self):
        for text in ("東京大学 山田太郎 北京 上海 " * 100, "これは一個の作品です。" * 20, "오늘은 좋은 날입니다." * 30):
            self.assertNotIn(language.book_language(None, chapters(text))[0], ("zh", "zh-Hant"))
            self.assertEqual(language.book_language("en", chapters(text)), ("en", "metadata"))
            self.assertFalse(language.detect_book_language("en", chapters(text, EN)).mixed)
        book = chapters(*([EN] * 25), "中譯名與致謝。" + ZH[:100])
        hint = language.detect_book_language("en", book)
        self.assertEqual((hint.language, hint.mixed), ("en", False))

    def test_samples_a_bounded_number_of_chapters_and_characters(self):
        reads = []
        slices = []

        class LongText(str):
            def __getitem__(self, key):
                piece = super().__getitem__(key)
                slices.append(len(piece))
                return piece

        text = LongText(ZH * 500)

        class LongBook:
            def __len__(self):
                return 10**6

            def __getitem__(self, index):
                reads.append(index)
                return ParsedChapter(index, "", text)

        self.assertEqual(language.book_language("en", LongBook()), ("zh", "text"))
        self.assertLessEqual(len(reads), 12)
        self.assertGreater(max(reads), 900_000)
        self.assertLessEqual(sum(slices), 30_000)
