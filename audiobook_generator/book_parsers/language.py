"""Conservative book language hints. Never alter the text or synthesis settings."""

import re
from collections.abc import Sequence
from typing import NamedTuple

from audiobook_generator.utils.pauses import BREAK_MARKER

# Allow common language, script and region tags only. Never display arbitrary OPF strings.
_LANGUAGES = frozenset("""
aa ab ae af ak am an ar as av ay az ba be bg bh bi bm bn bo br bs ca ce ch co cr cs cu cv cy da de dv dz
ee el en eo es et eu fa ff fi fil fj fo fr fy ga gd gl gn gu gv ha he hi ho hr ht hu hy hz ia id ie ig
ii ik io is it iu ja jv ka kg ki kj kk kl km kn ko kr ks ku kv kw ky la lb lg li ln lo lt lu lv mg mh
mi mk ml mn mr ms mt my na nb nd ne ng nl nn no nr nv ny oc oj om or os pa pi pl ps pt qu rm rn ro ru
rw sa sc sd se sg si sk sl sm sn so sq sr ss st su sv sw ta te tg th ti tk tl tn to tr ts tt tw ty ug uk
ur uz ve vi vo wa wo wuu xh yi yo yue za zh zu
""".split())
_TAG = re.compile(r"([a-z]{2,3})(?:-(hans|hant|latn|cyrl|arab|cans))?(?:-([a-z]{2}|[0-9]{3}))?", re.ASCII)


class LanguageHint(NamedTuple):
    language: str | None
    source: str | None
    metadata: str | None
    mixed: bool = False


def _normalize(metadata) -> str | None:
    if isinstance(metadata, str) and len(metadata) <= 32:
        tag = _TAG.fullmatch(metadata.strip().lower().replace("_", "-"))
        if tag and tag[1] in _LANGUAGES:
            language, script, region = tag.groups()
            parts = [language, (script or "").title(), (region or "").upper()]
            return "-".join(filter(None, parts))
    return None


_LICENSE = re.compile(r"end of (?:the |this )?project gutenberg ebook|(?:^|full )project gutenberg license", re.I)
# Exclude generated inline note labels as well as links from the language sample.
_NON_PROSE = re.compile(
    r"(?:https?://|www\.)[!-~]+|\(Note: | End of note\.\)|（[注註]解：| 回到正文）", re.I,
)
_ENGLISH = frozenset("a an the this that these those is was are were have had as of in from for to and on with "
                     "you he she his her they their we my it by at but not".split())


def _sample(chapters):
    # Five adjacent pairs avoid always sampling the same side of an
    # alternating translation. Sample at most 3,000 characters per chapter.
    count = len(chapters)
    if count <= 10:
        indices = range(count)
    else:
        starts = (i * (count - 2) // 4 for i in range(5))
        indices = (index for start in starts for index in (start, start + 1))
    for i in indices:
        text = chapters[i].text
        end = len(text)
        if i == count - 1:
            license_start = _LICENSE.search(text, max(0, end - 32000))
            if license_start:
                end = license_start.start()
        if end <= 3000:
            yield text[:end]
        else:
            for j in range(5):
                start = j * (end - 600) // 4
                yield text[start:start + 600]


def _modern_chinese(text):
    # Kanji and lists of names alone are insufficient evidence of Chinese.
    simplified = ("这是", "这个", "一个", "我们", "他们", "什么", "没有", "这里", "的时候", "已经", "起来")
    traditional = ("這是", "這個", "一個", "我們", "他們", "什麼", "沒有", "這裡", "的時候", "已經", "起來")
    for phrases, language in ((simplified, "zh"), (traditional, "zh-Hant")):
        if sum(phrase in text for phrase in phrases) >= 2:
            return language
    return None


def detect_book_language(metadata, chapters) -> LanguageHint:
    metadata_values = metadata if isinstance(metadata, Sequence) and not isinstance(metadata, str) else (metadata,)
    tags = tuple(dict.fromkeys(tag for tag in (_normalize(value) for value in metadata_values) if tag))
    tag = tags[0] if tags else None
    original = LanguageHint(tag, "metadata" if tag else None, tag)
    declared_languages = {item.split("-")[0] for item in tags}
    if tag and not declared_languages.intersection(("zh", "en")):
        return original

    text = _NON_PROSE.sub(" ", "\n".join(_sample(chapters)).replace(BREAK_MARKER, " "))
    letters = kana = hangul = han = 0
    for char in text:
        if char.isalpha():
            letters += 1
            kana += "\u3041" <= char <= "\u30ff" or "\uff66" <= char <= "\uff9f"
            hangul += "\uac00" <= char <= "\ud7a3" or "\u1100" <= char <= "\u11ff"
            han += "\u3400" <= char <= "\u9fff"

    if not tag and kana >= 30 and kana >= letters * 0.2 and kana + han >= letters * 0.8:
        return LanguageHint("ja", "text", None)
    if not tag and hangul >= 30 and hangul >= letters * 0.8:
        return LanguageHint("ko", "text", None)
    foreign = kana + hangul
    # A bilingual metadata declaration is useful even when one script is short,
    # provided the sample contains real prose in both scripts.
    words = re.findall("[a-z]+", text.lower())
    common = [word for word in words if word in _ENGLISH]
    english_substantial = len(words) >= 40 and len(common) >= len(words) * 0.15 and len(set(common)) >= 4
    han_runs = re.findall(r"[\u3400-\u9fff]+", text)
    modern_chinese = _modern_chinese(text)
    substantial_runs = [run for run in han_runs if len(run) >= 3]
    max_run = max((len(run) for run in han_runs), default=0)
    has_clear_separator = bool(re.search(
        r"(?:[\u3400-\u9fff][，。！？；：,.]|[，。！？；：,.][\u3400-\u9fff]|[\u3400-\u9fff]\n[\u3400-\u9fff])",
        text,
    ))
    # Four tokens with 5–7 Han characters mix both lengths, excluding
    # single-character tables and lists of two-character names.
    spaced_verse = re.findall(
        r"(?<![\u3400-\u9fff])[\u3400-\u9fff]{1,2}(?:[ \t\u3000•·]+[\u3400-\u9fff]{1,2}){3}(?![\u3400-\u9fff])",
        text,
    )
    verse_groups = sum(5 <= sum(map(str.isalpha, group)) <= 7 for group in spaced_verse)
    chinese_substantial = han >= 40 and (
        (han >= letters * 0.02 and verse_groups >= 6)
        or (modern_chinese and han >= letters * 0.05)
        or (
            han >= letters * 0.05
            and (len(substantial_runs) >= 4 or max_run >= 6)
            and (has_clear_separator or max_run >= 6 or (len(substantial_runs) >= 6 and max_run <= 3))
        )
        or (not modern_chinese and len(substantial_runs) >= 6 and (has_clear_separator or max_run <= 3))
    )
    foreign_substantial = (kana >= 30 and kana >= letters * 0.2) or (hangul >= 30 and hangul >= letters * 0.8)
    if not foreign_substantial and len({item.split("-")[0] for item in tags}) >= 2 and english_substantial and chinese_substantial and foreign <= 5:
        return LanguageHint(tag, original.source, tag, mixed=True)
    if not foreign_substantial and (not tag or tag.startswith(("en", "zh"))) and foreign <= 5 and english_substantial and chinese_substantial:
        return LanguageHint(tag, original.source, tag, mixed=True)
    if han < 80 or han < letters * 0.15:
        return original

    # Allow brief quotations when checking an English tag against Chinese prose.
    incidental = tag and tag.startswith("en") and foreign <= 5 and foreign <= han * 0.01
    chinese = _modern_chinese(text) if not foreign or incidental else None
    if not (chinese or (tag and tag.startswith("zh"))):
        return original

    # Require substantial prose in both languages, not names or short quotations.
    if han <= letters * 0.70:
        if english_substantial:
            return LanguageHint(tag, original.source, tag, mixed=True)
        if han < letters * 0.65:
            return original

    # Refine only a generic Chinese tag. Classical texts may have no modern phrases.
    if tag == "zh":
        chars = set(text)
        traditional = chars.intersection("語體觀車過廣長當問說經頭書關開與國還個來東為時學見這讓從聲將無應論處兩現聽則對雲區數")
        simplified = chars.intersection("语体观车过广长当问说经头书关开与国还个来东为时学见这让从声将无应论处两现听则对云区数")
        if chinese == "zh-Hant" or (len(traditional) >= 5 and len(traditional) >= 3 * len(simplified)):
            return LanguageHint("zh-Hant", "text", tag)
    elif not tag or tag.startswith("en"):
        return LanguageHint(chinese, "text", tag)
    return original


def book_language(metadata, chapters) -> tuple[str | None, str | None]:
    hint = detect_book_language(metadata, chapters)
    return hint.language, hint.source
