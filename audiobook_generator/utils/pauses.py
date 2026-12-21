"""Keep literal marker text distinct from provider pauses."""

BREAK_MARKER = "@BRK#"


class MarkedText(str):
    """String-compatible preview/export, retaining the source paragraphs for synthesis."""

    def __new__(cls, paragraphs):
        value = super().__new__(cls, f" {BREAK_MARKER} ".join(paragraphs))
        value.paragraphs = paragraphs
        return value


def plain_text(text: str) -> str:
    """Return text with provider paragraph markers removed."""
    return "\n\n".join(text.paragraphs) if isinstance(text, MarkedText) else text


def synthesis_text(text, marker):
    if isinstance(text, MarkedText) and any(marker in p for p in text.paragraphs):
        # A single unused character cannot be cut in half at a chunk boundary.
        marker = next(chr(i) for i in range(0xE000, 0x110000) if chr(i) not in text)
        text = marker.join(text.paragraphs)
    return text, marker


def punctuate_paragraphs(text: str, language: str | None) -> str:
    """Reinforce plain-text pauses at synthesis time, leaving exports unchanged."""
    parts = text.split("\n\n")
    cjk = (language or "").lower().startswith(("zh", "ja", "ko"))
    for index, paragraph in enumerate(parts[:-1]):
        last = paragraph.rstrip().rstrip("\"'”’»」』】》〉）)]}")
        if last and not last.endswith(tuple(".!?:;。！？：；…")):
            parts[index] = paragraph.rstrip() + ("。" if cjk else ".")
    return "\n\n".join(parts)
