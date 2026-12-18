"""Conservative book language hints. Never alter the text or synthesis settings."""

import re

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


def book_language(metadata, chapters) -> tuple[str | None, str | None]:
    if isinstance(metadata, str) and len(metadata) <= 32:
        tag = _TAG.fullmatch(metadata.strip().lower().replace("_", "-"))
        if tag and tag[1] in _LANGUAGES:
            language, script, region = tag.groups()
            parts = [language, (script or "").title(), (region or "").upper()]
            return "-".join(filter(None, parts)), "metadata"

    # Bound work even for a long novel and look past title pages and credits.
    count = min(5, len(chapters))
    letters = kana = hangul = han = 0
    samples = []
    for i in range(count):
        chapter = chapters[i * (len(chapters) - 1) // max(1, count - 1)]
        sample = chapter.text[:1200].replace(BREAK_MARKER, "")
        samples.append(sample)
        for char in sample:
            if char.isalpha():
                letters += 1
                kana += "\u3041" <= char <= "\u30ff"
                hangul += "\uac00" <= char <= "\ud7a3"
                han += "\u3400" <= char <= "\u9fff"

    # Han characters alone cannot distinguish Chinese from Japanese.
    if kana >= 30 and kana >= letters * 0.2 and kana + han >= letters * 0.8:
        return "ja", "text"
    if hangul >= 30 and hangul >= letters * 0.8:
        return "ko", "text"
    if not kana and not hangul and han >= 80 and han >= letters * 0.9:
        # Require distinct modern Chinese expressions. A kanji-only heading,
        # a list of names or a classical passage is insufficient evidence.
        text = "\n".join(samples)
        simplified = ("这是", "这个", "一个", "我们", "他们", "什么", "没有", "这里", "的时候", "已经", "起来")
        traditional = ("這是", "這個", "一個", "我們", "他們", "什麼", "沒有", "這裡", "的時候", "已經", "起來")
        for phrases, language in ((simplified, "zh"), (traditional, "zh-Hant")):
            if sum(phrase in text for phrase in phrases) >= 2:
                return language, "text"
    return None, None
