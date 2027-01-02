import logging
import posixpath
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import chain, dropwhile, groupby, pairwise
from unicodedata import category, normalize
from urllib.parse import quote, unquote, urlsplit

import ebooklib
from bs4 import BeautifulSoup
from bs4.element import CData, NavigableString, Tag
from ebooklib import epub

from audiobook_generator.book_parsers.base_book_parser import (
    BaseBookParser,
    InvalidReplacementRule,
    MissingOpenCC,
    ParsedChapter,
)
from audiobook_generator.book_parsers.epub_reader import read_book
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.cover_image import CoverImage
from audiobook_generator.utils.pauses import BREAK_MARKER, MarkedText

logger = logging.getLogger(__name__)

_GENERIC_TITLES = {
    "untitled", "document", "title", "chapter", "untitled document", "unknown", "contents",
    "未知", "无标题", "無標題", "未命名", "正文", "none", "null", "n/a",
}
_DOCUMENT_ID = re.compile(
    r"(?:(?:part|ch|chap|chapter|sec|section|page|text|split|index_split|item|doc|body|file)[_-]?\d+"
    r"|[a-z]{1,4}\d{3,}(?:[-_]\d+)?)(?:\.x?html)?",
    re.IGNORECASE | re.ASCII,
)

_BLOCK_TAGS = {
    "p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "ul", "ol", "dl", "dt", "dd",
    "blockquote", "pre", "table", "tr", "td", "th", "caption", "figure", "figcaption",
    "section", "article", "aside", "header", "footer", "nav", "body",
}

_URL_START = r"(?<![ \t])[ \t]*(?ai:\b(?:https?://|ftps?://|mailto:))"
_URL_CHAR = r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]"
_URL = re.compile(rf"{_URL_START}{_URL_CHAR}+")
# Keep support for dotted Unicode hostnames that start with a non-ASCII letter.
# Their path and query use the same ASCII characters as other URLs.
_UNICODE_HOST_URL = re.compile(
    rf"{_URL_START}(?![A-Za-z0-9])[^\W_](?:[^\W_]|-)*(?:\.(?:[^\W_]|-)+)+"
    rf"(?:[/:?#]{_URL_CHAR}*)?"
)
_SENTENCE_PUNCTUATION = ".,!?;:。．，、；：！？"
_CLOSING_BRACKETS = {")": "(", "]": "["}
_NUMBER_MARKER = r"\d+(?:\.\d+)*"
_BRACKETED_MARKER = rf"(?:\[{_NUMBER_MARKER}\]|\({_NUMBER_MARKER}\))"
_SYMBOL_MARKER = r"[*†‡§¹²³⁴⁵⁶⁷⁸⁹⁰]+"
_FOOTNOTE_MARKER = re.compile(rf"(?:{_BRACKETED_MARKER}|[注註]{_NUMBER_MARKER}|{_SYMBOL_MARKER})")
_NOTE_ID = re.compile(r"(?:footnote|endnote|note|fn|nt|n|注|註)(?:$|[\d_.:-])", re.IGNORECASE)
_LEADING_NOTE_MARKER = re.compile(
    rf"^(?:{_BRACKETED_MARKER}|{_NUMBER_MARKER}[.)](?!\d)|"
    rf"(?:[注註]{_NUMBER_MARKER}|{_SYMBOL_MARKER})(?=\s|$))\s*"
)
_BACK_ARROW = re.compile(r"[↩⤴↑↺⏎][\ufe0e\ufe0f]?")
# Keep legacy word2 markers, but spare single-letter labels, acronyms and decimals.
_ENDNOTE_NUMBER = re.compile(r'(?<!\d[.,])(?:(?<=[a-z]{3})|(?<=[.,!?;”")]))(?!\d+[.,]\d)\d+\b')
_PLAIN_MARKER = re.compile(r"\[(?:\d+|[a-zA-Z])\]")
_CJK = r"[\u3001-\u30ff\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af，。！？：；（）“”‘’]"
_SOFT_WRAP = re.compile(rf"(?<={_CJK})\r?\n(?={_CJK})")
_PLAIN_REFERENCE = re.compile(rf"(?<!\])(?!\[\d+\]\[){_PLAIN_MARKER.pattern}(?!\w)")
_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
_REFERENCE_NUMBER = re.compile(r"\[\d+(\.\d+)?\]")


def _paragraph_starts(paragraphs: list[str], limit: int | None) -> list[int]:
    starts = [0]
    if limit is None or len(paragraphs) < 2:
        return starts

    limit = int(limit)
    # Count clean text with two newlines between paragraphs, independent of TTS pauses.
    size = 0
    for i, paragraph in enumerate(paragraphs):
        if size and size + 2 + len(paragraph) > limit:
            starts.append(i)
            size = 0
        size += (2 if size else 0) + len(paragraph)
    return starts


def _is_display_none(style: str) -> bool:
    style = re.sub(r"/\*.*?\*/", " ", style, flags=re.S).lower()
    # Quoted strings and functions may contain semicolons.
    if "/*" in style or any(c in style for c in "'\"()"):
        return False
    hidden = important = False
    for declaration in style.split(";"):
        prop, _, value = declaration.partition(":")
        if prop.strip() != "display":
            continue
        match = re.fullmatch(r"\s*([\w-]+)(?:\s*(!\s*important))?\s*", value)
        if not match:
            return False
        if match[2] or not important:
            important = bool(match[2])
            hidden = match[1] == "none"
    return hidden


def _class_tokens(node: Tag) -> set[str]:
    """Return class names for both BeautifulSoup's string and list forms."""
    if not isinstance(node, Tag):
        return set()
    value = node.get("class", ())
    if not value:
        return set()
    if isinstance(value, str):
        return set(value.casefold().split())
    return {str(item).casefold() for item in value if item}


_CREDIT = re.compile(r"\[?(?:Copyright \d{4} by|Illustration by) (?:[^.!?\[\]]|(?<!\w)\w\.){1,100}\.?\]?", re.I)
_PG_LICENSE = re.compile(r"(?:the )?(?:full )?project gutenberg(?:™|\(tm\))? license\.?", re.I)


def _illustration_captions(body):
    def is_figure(node):
        return node.name == "figure" or (
            node.name == "div" and _class_tokens(node) & {"fig", "figcenter", "figleft", "figright"}
        )

    captions = list(body.find_all("figcaption"))
    contexts = []
    illustrated = {}
    image_selector = 'img, svg, [id^="img_images_"]'
    # Gutenberg sometimes substitutes an empty span for an illustration.
    for image in body.select(image_selector):
        if _DROP_CAP_CLASSES.intersection(_class_tokens(image) | _class_tokens(image.parent)):
            continue
        contexts.append(image)
        figure = image.find_parent(is_figure)
        if figure:
            illustrated[id(figure)] = figure
        # A link or empty paragraph can wrap just the image.
        wrapper = image.parent
        if wrapper.name in ("a", "span", "p", "div") and not wrapper.get_text(strip=True):
            contexts.append(wrapper)

    def credits(node):
        # Never match a whole container across a line or paragraph boundary.
        if isinstance(node, Tag) and node.find(_BLOCK_TAGS | {"br", "img", "svg"}):
            for line in node.find_all(string=True, recursive=False):
                if _CREDIT.fullmatch(_label(line)):
                    yield line
        elif _CREDIT.fullmatch(_label(node.get_text())):
            yield node

    for figure in illustrated.values():
        contexts.append(figure)
        captions.extend(figure.select(".caption, .figcaption"))
        # A separate picture heading can be nested inside a layout wrapper.
        # A heading containing its own illustration can also contain the chapter title.
        if figure.name == "figure" or "fig" in _class_tokens(figure):
            for heading in figure.select("h1, h2, h3"):
                if not heading.select_one(image_selector):
                    captions.append(heading)
        for node in figure.find_all(["h1", "h2", "h3", "p", "span", "div", "small", "i"]):
            yield from credits(node)

    def adjacent(direction):
        for sibling in direction:
            if isinstance(sibling, Tag):
                if sibling.name != "br":
                    return sibling
            elif sibling.strip():
                return sibling

    for context in contexts:
        node = adjacent(context.next_siblings)
        if not isinstance(node, Tag) or node.find(["img", "svg"]):
            continue
        if {"caption", "figcaption"} & _class_tokens(node):
            captions.append(node)
        elif (node.name == "p" and id(node.parent) in illustrated
              and not node.find(_BLOCK_TAGS | {"br"}) and len(node.get_text()) <= 200
              and not re.match(r"chapter\s", _label(node.get_text()), re.I)
              and adjacent(node.next_siblings) is None):
            # PG1342 pairs a short, unmarked caption with a separate credit.
            credit = adjacent(node.parent.next_siblings)
            if credit is not None and _CREDIT.fullmatch(_label(credit.get_text())):
                captions.append(node)

    yield from captions
    for node in contexts + captions:
        for siblings in (node.previous_siblings, node.next_siblings):
            neighbor = adjacent(siblings)
            if neighbor is not None:
                yield from credits(neighbor)


def _strip_url(match: re.Match[str]) -> str:
    url = match[0]
    end = len(url)
    unpaired = {}
    punctuation = _SENTENCE_PUNCTUATION
    if match.start() and match.string[match.start() - 1] == "'":
        punctuation += "'"
    while end:
        last = url[end - 1]
        if last in _CLOSING_BRACKETS:
            if last not in unpaired:
                unpaired[last] = url.count(last) - url.count(_CLOSING_BRACKETS[last])
            if unpaired[last] <= 0:
                break
            unpaired[last] -= 1
        elif last not in punctuation:
            break
        end -= 1

    suffix = url[end:]
    following = match.string[match.end():match.end() + 1]
    if suffix or (following and following in _SENTENCE_PUNCTUATION + ")]）］】》"):
        return suffix
    # Retain the original word boundary when the URL was preceded by spaces.
    return url[:len(url) - len(url.lstrip(" \t"))]


def _remove_urls(text: str) -> str:
    return _URL.sub(_strip_url, _UNICODE_HOST_URL.sub(_strip_url, text))


def _get_zh_converter(mode: str):
    if not mode or mode == "none":
        return None
    if mode not in ("t2s", "s2t"):
        raise ValueError(f"Invalid Chinese conversion mode: {mode}")
    try:
        from opencc import OpenCC
    except ImportError as error:
        raise MissingOpenCC(
            "Chinese conversion (--zh_convert) requires opencc-python-reimplemented.\n"
            'From PyPI, run uv tool install --reinstall "epub-to-audiobook[zh]"\n'
            "From source, run uv sync --locked --extra zh\n"
            "With a wheel URL from GitHub Releases, run "
            'uv tool install --reinstall "epub-to-audiobook[zh] @ <wheel-url>"\n'
            "Include existing extras too. To keep the Web UI, add --extra ui or use [ui,zh]."
        ) from error
    return OpenCC(mode)


_INVISIBLE = str.maketrans("", "", "\u00ad\u2060\ufeff")
_OPF_ROLE = "{http://www.idpf.org/2007/opf}role"
_XML_SPACE = re.compile(r"[ \t\r\n]+")


_DROP_CAP_CLASSES = {"drop-cap", "dropcap", "letra"}
_DROP_CAP_QUOTES = {"'", '"', '“', '‘', '«', '‹', '„', '‚', '「', '『'}


_SAFE_DISPLAY_VALUES = {
    "block", "inline", "inline-block", "list-item", "table", "inline-table", "table-row",
    "table-cell", "flex", "inline-flex", "grid", "inline-grid", "flow-root", "run-in",
}


def _drop_cap_style_hides(style: str) -> bool:
    """Recognize styles that make an image absent or unsafe to restore."""
    style = re.sub(r"/\*.*?\*/", " ", style, flags=re.S).casefold()
    for declaration in style.split(";"):
        prop, separator, value = declaration.partition(":")
        if not separator:
            continue
        prop, value = prop.strip(), value.strip()
        value = re.sub(r"!\s*important\s*$", "", value).strip()
        if prop == "display":
            if value in {"none", "contents"}:
                return True
            if value and value not in _SAFE_DISPLAY_VALUES:
                return True
        elif prop in {"visibility", "content-visibility"} and value in {"hidden", "collapse"}:
            return True
        elif prop == "opacity":
            match = re.fullmatch(r"(?:0(?:\.0*)?|0+%)", value)
            if match:
                return True
        elif prop in {"width", "height"}:
            if re.search(r"(?:calc|var|min|max|clamp)\s*\(", value):
                return True
            match = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))(?:%|px|pt|em|rem|ex|ch|cm|mm|in|pc)?", value)
            if not match and value not in {"auto", "inherit", "initial", "unset"}:
                return True
            if match and float(match[1]) == 0:
                return True
        elif prop == "transform" and re.search(r"scale\s*\(\s*0(?:\.0*)?\s*\)", value):
            return True
        elif prop in {"left", "top"}:
            match = re.fullmatch(r"(-\d+(?:\.\d+)?)(?:px|pt|em|rem|%)?", value)
            if match and float(match[1]) <= -9999:
                return True
    return False


def _drop_cap_dimension_is_positive(value) -> bool:
    if isinstance(value, (list, tuple)):
        return False
    match = re.fullmatch(
        r"\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))(?:%|px|pt|em|rem|ex|ch|cm|mm|in|pc)?\s*",
        str(value),
    )
    return bool(match and float(match[1]) > 0)


def _restore_image_drop_caps(body):
    def significant(node):
        return isinstance(node, Tag) or (
            type(node) in (NavigableString, CData) and node.translate(_INVISIBLE).strip()
        )

    for image in body.find_all("img", alt=True):
        if not isinstance(image, Tag) or not isinstance(image.parent, Tag):
            continue
        initial = image.parent if image.parent.name == "span" else image
        paragraph = initial.parent
        if not isinstance(paragraph, Tag) or paragraph.name != "p" or paragraph.find_parent(("figure", "figcaption")):
            continue
        classes = _class_tokens(image) | _class_tokens(initial)
        if not _DROP_CAP_CLASSES.intersection(classes) or image.get("role", "").strip().casefold() in ("none", "presentation"):
            continue
        if {"caption", "figcaption"}.intersection(_class_tokens(paragraph)):
            continue
        hidden_ancestor = False
        for ancestor in chain((image,), image.parents):
            if not isinstance(ancestor, Tag):
                continue
            if (ancestor.has_attr("hidden") or ancestor.get("aria-hidden", "").strip().casefold() == "true"
                    or ancestor.get("role", "").strip().casefold() in {"none", "presentation"}
                    or _drop_cap_style_hides(ancestor.get("style", ""))):
                hidden_ancestor = True
                break
            if ancestor.name == "body":
                break
        if hidden_ancestor:
            continue
        if any(significant(node) for node in initial.previous_siblings):
            continue
        inside = [node for node in initial.children if node is not image and significant(node)]
        opening = ""
        if inside:
            if len(inside) != 1 or type(inside[0]) not in (NavigableString, CData):
                continue
            if not any(node is inside[0] for node in image.previous_siblings):
                continue
            opening = inside[0].translate(_INVISIBLE).strip(" \t\n\r")
            if opening[:1] not in _DROP_CAP_QUOTES or opening[1:] not in ("", "\xa0", "\u202f"):
                continue
        if ((image.has_attr("width") and not _drop_cap_dimension_is_positive(image.get("width")))
                or (image.has_attr("height") and not _drop_cap_dimension_is_positive(image.get("height")))):
            continue

        letter = image["alt"].strip()
        if letter[:1] in _DROP_CAP_QUOTES:
            if opening and opening[0] != letter[0]:
                continue
            opening, letter = opening or letter[0], letter[1:]
        if not letter[:1].isalpha() or any(category(c)[0] != "M" for c in letter[1:]):
            continue
        tail = next(filter(significant, initial.next_siblings), "")
        first_text = tail
        if isinstance(tail, Tag):
            if tail.name not in ("a", "b", "em", "i", "small", "span", "strong") or tail.find(
                _BLOCK_TAGS | {"br", "img", "svg"}
            ) or tail.get("style", "").strip():
                continue
            first_text = next(filter(significant, tail.strings), "")
            tail = tail.get_text()
        # A separate text node, including one wrapped in several inline tags,
        # may already supply the same initial. Longer runs like "mm" are prose.
        existing = normalize("NFC", first_text.translate(_INVISIBLE).strip())
        if existing in (normalize("NFC", letter), normalize("NFC", opening + letter)):
            continue
        if tail.translate(_INVISIBLE).lstrip()[:1].isalpha():
            # Move any literal quote with the letter, not the wrapper's padding.
            if inside:
                inside[0].extract()
            initial.insert_after(opening + letter)


def _label(text):
    return " ".join((text or "").translate(_INVISIBLE).replace(BREAK_MARKER, " ").split())


def _symbol_only(label):
    return not any(c.isalnum() for c in label)


def _effective(label):
    return not _symbol_only(label) and not re.fullmatch(r"\d{1,3}", label)


@dataclass
class _SpineDocument:
    path: str
    item: epub.EpubHtml
    soup: BeautifulSoup
    body: Tag
    title: str
    excluded_ids: set[str]
    captions: list[Tag | NavigableString]


def _names(tag):
    return (tag[attr] for attr in ("id", "name") if tag.get(attr))


def _anchor_names(body):
    return (name for tag in body.find_all(True) for name in _names(tag))


@dataclass
class _Block:
    text: str
    title_text: str  # Caption-free text for title fallback.
    captions: tuple[str, ...]
    level: int
    group: int
    epigraph: bool
    contents: bool


@dataclass
class _Document:
    path: str
    title: str
    original_title: str
    blocks: list[_Block]
    anchors: dict[str, int]
    empty_anchors: set[str]
    excluded: set[str]
    headings: dict[int, str]


@dataclass
class _Entry:
    path: str
    fragment: str
    label: str
    children: list["_Entry"]
    depth: int
    index: int | None = None
    recovered: bool = False


class EpubBookParser(BaseBookParser):
    def __init__(self, config: GeneralConfig):
        super().__init__(config)
        self._rules_path = None
        self._rules = []
        self.get_search_and_replaces()
        self._conversion_mode = "none"
        self._converter = None
        self.book = read_book(self.config.input_file)

    def validate_config(self):
        if self.config.input_file is None:
            raise ValueError("Epub Parser: Input file cannot be empty")
        if not self.config.input_file.lower().endswith(".epub"):
            raise ValueError(f"Epub Parser: Unsupported file format: {self.config.input_file}")

    def get_book(self):
        return self.book

    def _convert(self, text):
        if self._conversion_mode != self.config.zh_convert:
            self._converter = _get_zh_converter(self.config.zh_convert)
            self._conversion_mode = self.config.zh_convert
        return self._converter.convert(text) if self._converter else text

    def _metadata(self, key, fallback):
        # A package document may wrap and indent its metadata over several lines.
        # Collapse only XML whitespace, keeping ideographic and no-break spaces in names.
        values = [(_XML_SPACE.sub(" ", value or "").strip(" "), attrs or {})
                  for value, attrs in self.book.get_metadata("DC", key)]
        values = [(value, attrs) for value, attrs in values if value]
        if not values:
            return fallback
        if key not in ("title", "creator"):
            return values[0][0]
        # EPUB 3 refines an element with <meta refines="#id">; EPUB 2 uses opf: attributes.
        refines = defaultdict(dict)
        for value, attrs in self.book.metadata.get(epub.NAMESPACES["OPF"], {}).get("meta", []):
            attrs = attrs or {}
            target, prop = (attrs.get("refines") or "").strip(), (attrs.get("property") or "").strip()
            if target.startswith("#") and prop and value:
                refines[target[1:]].setdefault(prop, value.strip().casefold())
        if key == "title":
            main = [value for value, attrs in values if refines[attrs.get("id")].get("title-type") == "main"]
            return (main or [values[0][0]])[0]
        roles = [refines[attrs.get("id")].get("role") or (attrs.get(_OPF_ROLE) or "").strip().casefold()
                 for _, attrs in values]
        # Prefer the author over an illustrator, translator or editor listed first.
        for wanted in ("aut", ""):
            for (value, _), role in zip(values, roles, strict=True):
                if role == wanted:
                    return value
        return values[0][0]

    def get_book_title(self) -> str:
        return self._convert(self._metadata("title", "Untitled").translate(_INVISIBLE))

    def get_book_author(self) -> str:
        return self._convert(self._metadata("creator", "Unknown").translate(_INVISIBLE))

    def get_book_language(self) -> str | None:
        return self._metadata("language", None)

    def get_book_languages(self) -> tuple[str, ...]:
        return tuple(value for value, _ in self.book.get_metadata("DC", "language") if value)

    def get_book_cover(self) -> CoverImage | None:
        """Return a CoverImage, or None if no cover is found."""
        # 1. Items explicitly typed as cover
        for item in self.book.get_items_of_type(ebooklib.ITEM_COVER):
            return CoverImage(data=item.get_content(), mime=item.media_type)

        # 2. Item with id 'cover' that is an image
        cover_item = self.book.get_item_with_id('cover')
        if cover_item and (cover_item.media_type or "").startswith("image/"):
            return CoverImage(data=cover_item.get_content(), mime=cover_item.media_type)

        # 3. OPF metadata <meta name="cover" content="<id>"/>
        try:
            meta = self.book.get_metadata('OPF', 'cover') + [
                (value, attrs)
                for value, attrs in self.book.get_metadata('OPF', 'meta')
                if attrs.get('name') == 'cover'
            ]
        except KeyError:  # EbookLib raises when the namespace is absent.
            meta = []
        for _, attrs in meta:
            cover_id = attrs.get('content')
            if cover_id:
                cover_item = self.book.get_item_with_id(cover_id)
                if cover_item and (cover_item.media_type or "").startswith("image/"):
                    return CoverImage(data=cover_item.get_content(), mime=cover_item.media_type)

        # 4. Fallback: first image whose name contains 'cover'
        for item in self.book.get_items_of_type(ebooklib.ITEM_IMAGE):
            if 'cover' in item.file_name.lower():
                return CoverImage(data=item.get_content(), mime=item.media_type)

        logger.warning("No cover image found in EPUB")
        return None

    def get_chapters(self, break_string) -> list[tuple[str, str]]:
        return [(chapter.display_title, chapter.text) for chapter in self._chapters(break_string)]

    def get_parsed_chapters(self, break_string: str) -> list[ParsedChapter]:
        return [chapter for chapter in self._chapters(break_string) if chapter.text.strip()]

    def _chapters(self, break_string):
        rules = self.get_search_and_replaces()
        mode = self.config.title_mode
        if mode not in ("auto", "tag_text", "first_few"):
            raise ValueError("Unsupported title_mode")
        if self.config.newline_mode not in ("single", "double", "none"):
            raise ValueError(f"Invalid newline mode: {self.config.newline_mode}")
        documents = self._spine_documents()
        inline_notes = {}
        if self.config.footnote_mode in ("remove", "inline"):
            documents = list(documents)
            for doc in documents:
                # Removed anchors must not be recovered on unrelated headings.
                doc.excluded_ids.update(_anchor_names(doc.body))
            inline_notes = self._process_footnotes([(doc.path, doc.body) for doc in documents])
        self.has_inline_notes = any(inline_notes.values())

        indexed = []
        for doc in documents:
            indexed.append(self._extract(doc, inline_notes.get(id(doc.body), ())))
            doc.soup.decompose()

        boundaries, hints = self._boundaries(indexed)
        idx = 0
        for spine_index, doc in enumerate(indexed):
            labels = boundaries.get(spine_index, {})
            starts = sorted({0, *labels})
            split = len(starts) > 1
            for start, end in pairwise([*starts, len(doc.blocks)]):
                blocks = doc.blocks[start:end]
                paragraphs = list(self._paragraphs(blocks, rules))
                label = labels.get(start, "" if split else hints.get(spine_index, ""))
                display = self._display_title(doc, blocks, label, split, paragraphs, rules,
                                              legacy_hint=not split and start not in labels)
                base_title = self._convert(display)
                base_key = (doc.path, spine_index, start, end) if split else None
                cuts = _paragraph_starts(paragraphs, self.config.max_chapter_chars)
                for k, (first, last) in enumerate(pairwise([*cuts, len(paragraphs)]), 1):
                    title, key, group = base_title, base_key, paragraphs
                    if len(cuts) > 1:
                        title = f"{base_title} (part {k})"
                        key = (base_key or (doc.path, spine_index)) + ("split", k, first, last)
                        group = paragraphs[first:last]
                    if break_string.strip() == BREAK_MARKER:
                        text = MarkedText(tuple(self._convert(p) for p in group))
                    else:
                        separator = "\n\n" if break_string in ("   ", ". ") else break_string
                        text = self._convert(separator.join(group))

                    if text.strip():
                        idx += 1
                    else:
                        logger.info("Skipping empty chapter after cleanup at %s", doc.path)
                    yield ParsedChapter(idx, title, text, doc.path, spine_index, key)

    def _paragraphs(self, blocks, rules, for_title=False):
        for block in blocks:
            raw = block.title_text if for_title or self.config.caption_mode == "remove" else block.text
            if self.config.newline_mode == "single":
                parts = raw.split("\n")
            elif self.config.newline_mode == "double":
                parts = re.split(r"\n(?:[^\S\n]*\n)+", raw)
            else:
                parts = [raw]
            # Rules are scoped to each paragraph so even \s+ cannot erase pauses.
            for part in parts:
                part = _SOFT_WRAP.sub("", part)
                part = re.sub(r"[^\S\u3000]+", " ", part.strip())
                if part:
                    cleaned = self._replace(part, rules).strip()
                    if cleaned:
                        yield cleaned

    def _display_title(self, doc, blocks, label, split, paragraphs, rules, *, legacy_hint):
        # Omit license headings from all title candidates, including the prose fallback.
        original_count = len(blocks)
        blocks = [b for b in blocks if not b.level or not _PG_LICENSE.fullmatch(doc.headings[b.group])]
        captions = [caption for block in blocks for caption in block.captions]

        def clean_title(title):
            for block in blocks:
                if block.level and block.captions and title == _label(block.text) and block.title_text.strip():
                    return doc.headings[block.group]
            for caption in captions:
                if title == caption:
                    return ""
                if len(caption) > 3 and title.startswith(caption + " "):
                    title = title[len(caption):].strip()
            return "" if _PG_LICENSE.fullmatch(title) else title

        if self.config.title_mode == "tag_text":
            title = clean_title(doc.title)
            if not split and not _symbol_only(title):
                return title
            headings = [b for b in blocks if b.level]
            if not split:
                headings.sort(key=lambda b: b.level)
            for block in headings:
                if split or block.level <= 3:
                    heading = doc.headings[block.group]
                    if not _symbol_only(heading):
                        return heading
            if not paragraphs:
                return "<blank>"
        if self.config.title_mode == "auto":
            # A legacy TOC hint may name the entire document after a picture.
            if (legacy_hint and self.config.caption_mode == "keep" and _effective(label)
                    and not _PG_LICENSE.fullmatch(label)
                    and any(b.level and not b.title_text.strip() and _label(b.text) == label for b in blocks)):
                return label
            label = clean_title(label)
            if _effective(label):
                return label
            opening = []
            rejected = set()
            preceding = 0
            after_contents = False
            for block in blocks:
                after_contents |= block.contents
                if block.level:
                    heading = doc.headings[block.group]
                    if not after_contents and preceding <= 200 and _effective(heading):
                        opening.append((block.level, heading))
                    elif after_contents or preceding > 1000:
                        rejected.add(heading)
                if not block.epigraph:
                    preceding += len(block.title_text.strip())
                if block.text != block.title_text:
                    rejected.add(_label(block.text))
            if opening:
                return min(opening, key=lambda entry: entry[0])[1]
            if not split:
                title = clean_title(doc.original_title)
                book_title = _label(self._metadata("title", "Untitled"))
                if doc.excluded and title.casefold().startswith("the project gutenberg ebook of "):
                    return book_title
                if (_effective(title) and title not in rejected and title.casefold() not in _GENERIC_TITLES
                        and title.casefold() != book_title.casefold() and not _DOCUMENT_ID.fullmatch(title)):
                    return title
        if captions or len(blocks) != original_count:
            paragraphs = self._paragraphs(blocks, rules, for_title=True)
        prefix = _label(" ".join(dropwhile(_symbol_only, paragraphs)))[:60].strip()
        return "Untitled" if _symbol_only(prefix) else prefix

    def _extract(self, doc, notes):
        captions = {id(t) for tag in doc.captions if getattr(tag, "parent", None) is not None
                    for t in tag.strings}
        blocks = []
        anchors = {}
        pending = []
        headings = defaultdict(list)
        nodes = []
        previous = None
        empty_anchors = set()

        def flush():
            if not nodes:
                return
            if not "".join(nodes).translate(_INVISIBLE).strip():
                nodes.clear()
                return
            parents = list(nodes[0].parents)
            heading = next((p for p in parents if p.name in _HEADINGS), None)
            level = int(heading.name[1]) if heading else 0
            group = id(heading) if heading else 0
            prose = self._prose(nodes, notes)
            visible = [n for n in nodes if id(n) not in captions]
            title_text = prose if len(visible) == len(nodes) else self._prose(visible, notes)
            if level:
                headings[group].append("".join(visible))
            epigraph = any(p.name == "blockquote" or "epigraph" in p.get("class", "").split() for p in parents)
            contents = any(p.name == "nav" or "toc" in p.get("class", "").split() for p in parents)
            labels = ()
            if len(visible) != len(nodes):
                labels = tuple(_label("".join(part)) for marked, part in
                               groupby(nodes, key=lambda n: id(n) in captions) if marked)
            blocks.append(_Block(prose, title_text, labels, level, group, epigraph, contents))
            nodes.clear()

        for node in chain([doc.body], doc.body.descendants):
            if isinstance(node, Tag):
                if node.name == "br" or node.name in _BLOCK_TAGS:
                    flush()
                pending.extend((name, node) for name in _names(node))
            elif type(node) in (NavigableString, CData):
                block = next((p for p in node.parents if p.name in _BLOCK_TAGS), None)
                if block is not previous:
                    flush()
                if pending and node.translate(_INVISIBLE).strip():
                    for name, tag in pending:
                        if name not in anchors:
                            anchors[name] = len(blocks)
                            if tag.name in ("a", "div", "span") and not tag.get_text(strip=True):
                                empty_anchors.add(name)
                    pending.clear()
                nodes.append(node)
                previous = block
        flush()
        original = doc.title
        if self.config.title_mode == "auto" and doc.item.content:
            # EbookLib rebuilds the head and usually discards the original title.
            soup = BeautifulSoup(doc.item.content, "html.parser")
            title_node = soup.find(re.compile(r"^(?:[^:]+:)?title$"))
            if title_node:
                original = title_node.get_text()
            soup.decompose()
        return _Document(doc.path, _label(doc.title), _label(original), blocks, anchors, empty_anchors,
                         doc.excluded_ids - anchors.keys(),
                         {group: _label(" ".join(parts)) for group, parts in headings.items()})

    def _prose(self, nodes, notes):
        parts = []
        for is_note, strings in groupby(nodes, key=lambda node: id(node) in notes):
            text = "".join(strings).translate(_INVISIBLE)
            if not is_note and self.config.remove_urls:
                text = _remove_urls(text)
            parts.append(text if is_note else self._remove_reference_markers(text))
        return "".join(parts)

    @staticmethod
    def _replace(text, rules):
        for pattern, replacement in rules:
            text = pattern.sub(replacement, text)
        return text

    def _toc_entries(self):
        # EbookLib already joins NAV links to the NAV directory and decodes
        # manifest filenames. NCX links still reference the NCX directory.
        base = ""
        nav = next((item for item in self.book.items if isinstance(item, epub.EpubNav)), None)
        nav_dirs = []
        if nav:
            nav_dirs = posixpath.normpath(nav.get_name()).split("/")[:-1]
        else:
            ncx = next((item for item in self.book.items if isinstance(item, epub.EpubNcx)), None)
            if ncx:
                base = posixpath.dirname(ncx.get_name())

        def visit(items, depth=0):
            for entry in items:
                children = []
                if isinstance(entry, tuple):
                    entry, nested = entry
                    children = list(visit(nested, depth + 1))
                href = entry.href or ""
                if nav_dirs:
                    # The retained part of the NAV directory was decoded by
                    # EbookLib. Protect it before decoding the relative URL.
                    pieces = href.split("/")
                    for i, directory in enumerate(nav_dirs):
                        if i >= len(pieces) - 1 or pieces[i] != directory:
                            break
                        pieces[i] = quote(directory, safe="")
                    href = "/".join(pieces)
                try:
                    link = urlsplit(href)
                except ValueError:
                    yield from children
                    continue
                if link.scheme or link.netloc or not link.path:
                    yield from children
                    continue
                path = posixpath.normpath(posixpath.join(base, unquote(link.path)))
                yield _Entry(path, unquote(link.fragment), _label(entry.title), children, depth)

        return list(visit(self.book.toc)) if isinstance(self.book.toc, (list, tuple)) else []

    def _boundaries(self, documents):
        # Footnote removal can leave repeated copies with different block offsets.
        # Resolve one occurrence per path at a time, retaining other paths for
        # parent/child TOC comparisons.
        counts = Counter()
        occurrences = defaultdict(dict)
        matches = defaultdict(list)
        for spine_index, doc in enumerate(documents):
            occurrences[counts[doc.path]][doc.path] = spine_index
            counts[doc.path] += 1
            for i, block in enumerate(doc.blocks):
                if block.level and (not i or doc.blocks[i - 1].group != block.group):
                    matches[spine_index, doc.headings[block.group].casefold()].append(i)

        boundaries, hints = {}, {}
        order = {}
        for current in occurrences.values():
            order.update(current)
            labels, fallback = self._resolve_boundaries(documents, order, matches)
            for path, i in current.items():
                boundaries[i] = labels.get(path, {})
                hints[i] = fallback.get(path, "")
        return boundaries, hints

    def _resolve_boundaries(self, documents, order, matches):
        by_path = {path: documents[i] for path, i in order.items()}
        hints = defaultdict(set)
        claimed = defaultdict(set)

        def resolve(entries):
            for entry in entries:
                path, fragment = entry.path, entry.fragment
                doc = by_path.get(path)
                if not doc or not doc.blocks or fragment in doc.excluded:
                    yield from resolve(entry.children)
                    continue
                hints[path].add((fragment, entry.label))
                index = doc.anchors.get(fragment) if fragment else 0
                label = entry.label.casefold()
                if index is None:
                    found = matches[order[path], label]
                    if label and len(found) == 1:
                        index = found[0]
                        entry.recovered = True
                elif index:
                    block = doc.blocks[index]
                    previous = doc.blocks[index - 1]
                    if block.level:
                        while index and doc.blocks[index - 1].group == block.group:
                            index -= 1
                    elif previous.level and (
                        fragment in doc.empty_anchors or label and doc.headings[previous.group].casefold() == label
                    ):
                        start = index - 1
                        while start and doc.blocks[start - 1].group == previous.group:
                            start -= 1
                        if start not in claimed[path]:
                            index = start
                entry.index = index
                if index is not None:
                    claimed[path].add(index)
                entry.children = list(resolve(entry.children))
                if index is not None or entry.children:
                    yield entry

        def select(entry):
            children = [child for branch in entry.children for child in select(branch)]
            if entry.index is None:
                return children
            if all(child.path == entry.path for child in children):
                return [entry]
            first = children[0]
            if (order[entry.path], entry.index) < (order[first.path], first.index):
                return [entry, *children]
            return children

        roots = list(resolve(self._toc_entries()))
        best = defaultdict(dict)
        for root in roots:
            for entry in select(root):
                slots = best[entry.path]
                old = slots.get(entry.index)
                if old is None or (entry.recovered, entry.depth) < (old.recovered, old.depth):
                    slots[entry.index] = entry

        # A lone legacy link can still title a whole document even if its
        # fragment is stale. It never creates a structural boundary.
        fallback = {}
        for path, entries in hints.items():
            choices = {pair for pair in entries if not pair[0]} or entries
            if len(choices) == 1 and (not by_path[path].anchors or any(not f for f, _ in choices)):
                fallback[path] = next(iter(choices))[1]
        return ({path: {i: e.label for i, e in slots.items()} for path, slots in best.items()}, fallback)

    def _spine_documents(self):
        gutenberg = any(
            "project gutenberg" in (value or "").casefold()
            for value, _ in self.book.get_metadata("DC", "publisher")
        )
        for idref, _ in self.book.spine:
            item = self.book.get_item_with_id(idref)
            if item is None or item.get_type() != ebooklib.ITEM_DOCUMENT:
                raise ValueError(f"Missing or invalid spine document idref {idref!r}. Repair or re-export the EPUB.")
            soup = BeautifulSoup(item.get_content(), "lxml-xml")
            title = soup.title.get_text() if soup.title else ""
            # Identify image associations before decorative SVGs are removed.
            captions = list(_illustration_captions(soup.body or soup))
            excluded = set()
            for tag in reversed(soup.find_all(True)):
                pg_id = tag.get("id") in ("pg-header", "pg-footer")
                pg_class = "pg-boilerplate" in _class_tokens(tag)
                if (pg_id or pg_class) and (
                    gutenberg or (pg_id and pg_class) or "project gutenberg" in tag.get_text(" ").casefold()
                ):
                    excluded.update(_names(tag))
                    excluded.update(_anchor_names(tag))
                elif not (
                    tag.name in ("head", "title", "style", "script", "noscript")
                    or tag.name == "svg" and not any(
                        t.get_text(strip=True) for t in tag.find_all(("text", "tspan"))
                    )
                    or tag.name in ("rt", "rp") and tag.find_parent("ruby")
                    or tag.has_attr("hidden") or tag.get("aria-hidden", "").lower() == "true"
                    or tag.has_attr("style") and _is_display_none(tag["style"])
                    or self._has_epub_type(tag, "pagebreak") or tag.get("role") == "doc-pagebreak"
                ):
                    continue
                tag.decompose()
            body = soup.body or soup
            _restore_image_drop_caps(body)
            yield _SpineDocument(posixpath.normpath(item.get_name()), item, soup, body, title, excluded, captions)

    def _remove_reference_markers(self, text: str) -> str:
        if self.config.remove_endnotes:
            # Preserve decimals, including embedded values like v2.5.
            text = _ENDNOTE_NUMBER.sub("", text)
        if self.config.remove_reference_numbers:
            text = _REFERENCE_NUMBER.sub("", text)
        return text

    def _process_footnotes(self, documents) -> dict[int, set[int]]:
        by_path = dict(documents)
        by_basename = defaultdict(list)
        for path, soup in by_path.items():
            by_basename[posixpath.basename(path)].append(soup)

        def resolve(path, soup, href, *, exact=False):
            try:
                link = urlsplit(href)
            except ValueError:
                return None, ""
            if link.scheme or link.netloc or not link.fragment:
                return None, ""
            if link.path:
                relative_path = unquote(link.path)
                soup = by_path.get(posixpath.normpath(posixpath.join(posixpath.dirname(path), relative_path)))
                if soup is None and not exact and "/" not in relative_path:
                    matches = by_basename[relative_path]
                    if len(matches) == 1:
                        soup = matches[0]
            return soup, unquote(link.fragment)

        # Resolve every citation before removing any targets. Group by container
        # identity because several fragment IDs can point into the same note.
        paths = {id(soup): path for path, soup in documents}
        targets = defaultdict(dict)
        for _, soup in documents:
            for tag in soup.find_all(id=True):
                targets[id(soup)].setdefault(tag["id"], tag)
        target_matches, marker_matches, backlink_candidates = [], [], []
        references = defaultdict(list)
        containers = {}
        for path, soup in documents:
            for anchor in soup.find_all("a", href=True):
                label = anchor.get_text(strip=True).translate(_INVISIBLE).strip()
                if self._is_backlink(anchor, label):
                    continue
                sup = anchor.find_parent("sup")
                explicit = self._is_explicit_noteref(anchor)
                if not explicit and anchor.find_parent("nav") is not None:
                    continue
                marker = explicit or sup is not None or anchor.find("sup") is not None or bool(
                    _FOOTNOTE_MARKER.fullmatch(label)
                )
                target_soup, fragment = resolve(path, soup, anchor["href"])
                target = targets[id(target_soup)].get(fragment)
                container = self._note_container(target)
                if container is None or any(parent is container for parent in anchor.parents):
                    continue
                # A shared superscript may contain multiple links or other text.
                citation = anchor
                if sup and len(sup.find_all("a")) == 1 and sup.get_text(strip=True).translate(_INVISIBLE).strip() == label and all(
                    image.find_parent("a") is anchor for image in sup.find_all("img")
                ):
                    citation = sup
                has_citation_label = (
                    marker or label.isdigit() or _PLAIN_MARKER.fullmatch(label) is not None
                    or (not label and anchor.find("img") is not None)
                )
                note_target = (marker and container.name == "aside") or self._has_note_target_evidence(
                    container, fragment, has_citation_label
                )
                candidate = (soup, anchor, citation, target_soup, container, not (explicit or note_target), marker)
                if note_target:
                    target_matches.append(candidate)
                elif marker:
                    marker_matches.append(candidate)
                else:
                    backlink_candidates.append(candidate)

        # Resolve links to recognizable notes first so their backlinks cannot
        # turn the cited paragraph into a second note.
        backlinks = defaultdict(dict)
        backlink_ids = set()
        for source, anchor, citation, target_soup, container, needs_backlink, marker in chain(
            target_matches, marker_matches, backlink_candidates,
        ):
            if id(anchor) in backlink_ids:
                continue
            citation_ids = set()
            # Backlinks can point to the citation, an inline wrapper, or its paragraph.
            tag = anchor
            while tag is not None:
                if tag.has_attr("id") and targets[id(source)].get(tag["id"]) is tag:
                    citation_ids.add(tag["id"])
                if tag.name in _BLOCK_TAGS:
                    break
                tag = tag.parent
            returning_links = {}
            for link in container.find_all("a", href=True):
                linked_soup, fragment = resolve(paths[id(target_soup)], target_soup, link["href"], exact=True)
                if linked_soup is source and fragment in citation_ids:
                    returning_links[id(link)] = link
            if needs_backlink:
                if not returning_links:
                    continue
                # Reciprocal prose links alone are ordinary cross-references.
                if not (marker or anchor.get_text(strip=True).translate(_INVISIBLE).isdigit()
                        or any(self._is_backlink(link, link.get_text(strip=True)) for link in returning_links.values())):
                    continue
            key = id(container)
            containers[key] = (container, target_soup)
            references[key].append((source, anchor, citation))
            backlinks[key].update(returning_links)
            backlink_ids.update(returning_links)

        note_texts = {}
        for key, (container, _) in containers.items():
            # Nested citations disappear with their containing note. Leave
            # targets without an outside citation in place, even in cycles.
            references[key] = [
                ref for ref in references[key] if id(ref[1]) not in backlink_ids
                and (self.config.footnote_mode != "inline" or not any(id(p) in containers for p in ref[1].parents))
            ]
            if not references[key]:
                continue
            if self.config.footnote_mode == "inline":
                for link in backlinks[key].values():
                    if link.parent is not None:
                        link.decompose()
                self._separate_glued_blocks(container)
                note_text = _BACK_ARROW.sub("", container.get_text().translate(_INVISIBLE))
                note_text = " ".join(note_text.split())
                note_texts[key] = _LEADING_NOTE_MARKER.sub("", note_text, count=1)

        changed = set()
        wrappers = {}

        def remove_note(note):
            for parent in note.parents:
                if parent.has_attr("id") or parent.has_attr("name"):
                    wrappers[id(parent)] = parent
            note.decompose()

        for key, (container, target_soup) in containers.items():
            if references[key] and container.parent is not None:
                changed.add(id(target_soup))
                remove_note(container)

        inline_notes = defaultdict(set)
        for key, citations in references.items():
            note = note_texts.get(key)
            for source, _, citation in citations:
                if citation.parent is None:
                    continue
                if note:
                    node = NavigableString(self._format_inline_note(note))
                    citation.replace_with(node)
                    inline_notes[id(source)].add(id(node))
                else:
                    citation.decompose()
        for _, body in documents:
            removed = self._plain_notes(body, inline_notes[id(body)], remove_note)
            if (removed or id(body) in changed) and not inline_notes[id(body)] and self._is_note_shell(body):
                body.clear()
        # An emptied wrapper must not point at the next chapter. Keep
        # independent empty anchors inside it intact.
        for wrapper in wrappers.values():
            if wrapper.parent is not None and not wrapper.get_text().translate(_INVISIBLE).strip():
                wrapper.attrs.pop("id", None)
                wrapper.attrs.pop("name", None)
        return inline_notes

    def _is_note_shell(self, body):
        remaining = [t for t in body.strings if t.strip()]
        if not remaining or not all(t.find_parent(_HEADINGS) for t in remaining):
            return False
        if _label(body.get_text()).casefold() in ("notes", "endnotes", "footnotes", "rearnotes", "注释", "註釋"):
            return True
        return all(any(self._is_notes_section(parent) for parent in t.parents) for t in remaining)

    def _is_notes_section(self, tag):
        roles = tag.get("role", "").split()
        return any(
            self._has_epub_type(tag, kind) or f"doc-{kind}" in roles or kind in roles
            for kind in ("endnotes", "footnotes", "rearnotes")
        )

    def _plain_notes(self, body, inline, remove_note):
        notes = [
            p for p in body.find_all("p")
            if "footnote" in p.get("class", "").split()
            and (self._is_typed_note(p) or _PLAIN_MARKER.match(p.get_text().translate(_INVISIBLE).lstrip()))
        ]
        if not notes:
            return False

        # Match only one-to-one pairs within this spine item. Never treat a
        # linked citation or text inside another note as a plain reference.
        definitions = defaultdict(list)
        for note in notes:
            text = note.get_text().translate(_INVISIBLE).strip()
            marker = _PLAIN_MARKER.match(text)
            if marker:
                definitions[marker[0]].append((note, text[marker.end():].strip()))
        note_ids = {id(note) for note in notes}
        candidates = [
            node for node in body.strings
            if "[" in node and id(node) not in inline
            and not any(id(p) in note_ids or p.name in ("a", "code", "pre", "kbd", "samp") for p in node.parents)
        ]
        counts = Counter(label for node in candidates for label in _PLAIN_REFERENCE.findall(node))
        remove = self.config.footnote_mode == "remove"
        if remove:
            for note in notes:
                remove_note(note)

        changed = remove
        for node in candidates:
            start = 0
            for marker in _PLAIN_REFERENCE.finditer(node):
                label = marker[0]
                if counts[label] != 1 or len(definitions[label]) != 1:
                    continue
                note, text = definitions[label][0]
                node.insert_before(node[start:marker.start()])
                start = marker.end()
                if not remove:
                    remove_note(note)
                    formatted = self._format_inline_note(text)
                    if start < len(node) and node[start] in _SENTENCE_PUNCTUATION:
                        formatted = formatted.rstrip()
                    spoken = NavigableString(formatted)
                    inline.add(id(spoken))
                    node.insert_before(spoken)
            if start:
                node.replace_with(node[start:])
                changed = True
        return changed

    @staticmethod
    def _has_epub_type(tag, value: str) -> bool:
        # The XML parser drops the prefix when the EPUB namespace is undeclared.
        return value in tag.get("epub:type", tag.get("type", "")).split()

    def _is_explicit_noteref(self, anchor) -> bool:
        return self._has_epub_type(anchor, "noteref") or anchor.get("role") == "doc-noteref"

    def _is_backlink(self, anchor, label: str) -> bool:
        return self._has_epub_type(anchor, "backlink") or anchor.get("role") == "doc-backlink" or (
            bool(label) and not _BACK_ARROW.sub("", label).strip()
        )

    def _is_typed_note(self, tag) -> bool:
        return tag.get("role") in ("doc-footnote", "doc-endnote") or any(
            self._has_epub_type(tag, kind) for kind in ("footnote", "endnote", "rearnote")
        )

    def _has_note_target_evidence(self, container, fragment: str, has_citation_label: bool = False) -> bool:
        classes = container.get("class") or []
        if isinstance(classes, str):
            classes = classes.split()
        if (
            self._is_typed_note(container)
            or any(self._is_notes_section(parent) for parent in container.parents)
            or any(name.casefold() in ("footnote", "endnote") for name in classes)
        ):
            return True
        # Generated IDs and CSS classes like n1 also occur on ordinary prose.
        return has_citation_label and (
            any(_NOTE_ID.match(name) for name in (fragment, container.get("id", "")))
            or any(_NOTE_ID.match(name) and name.casefold() != "note" for name in classes)
        )

    def _note_container(self, target):
        if target is None or self._is_explicit_noteref(target):
            return None
        if self._is_typed_note(target):
            return target
        for parent in target.parents:
            if self._is_typed_note(parent):
                return parent
        if target.name in ("a", "span", "sup"):
            target = target.find_parent(_BLOCK_TAGS | {"html"})
            if target is None:
                return None
        if target.name not in ("aside", "li", "p", "div", "dd"):
            return None
        if target.find(("section", "article", "nav", "body", "html")):
            return None
        if target.find(("aside", "ol", "ul", "h1", "h2", "h3", "h4", "h5", "h6")):
            return None
        if target.name == "div" and len(target.find_all("p", limit=2)) == 2:
            return None
        if len(target.get_text(strip=True)) > 1000:
            return None
        return target

    def _format_inline_note(self, note: str) -> str:
        language = (self.config.language or "").lower()
        if language == "zh-cn":
            return f"（注解：{note} 回到正文）"
        if language in ("zh-tw", "zh-hk"):
            return f"（註解：{note} 回到正文）"
        return f" (Note: {note} End of note.) "

    def get_search_and_replaces(self):
        path = self.config.search_and_replace_file
        if path == self._rules_path:
            return self._rules
        rules = []
        if path:
            with open(path, encoding="utf-8") as fp:
                for number, line in enumerate(fp, 1):
                    line = line.rstrip("\r\n")
                    if "==" not in line or line.startswith(("==", "#")):
                        continue
                    search, replace = line.split("==", 1)
                    try:
                        pattern = re.compile(search)
                        pattern.sub(replace, "")  # validate references even without matches
                    except (re.error, IndexError, OverflowError, ValueError, RecursionError) as exc:
                        raise InvalidReplacementRule(path, number, exc) from exc
                    rules.append((pattern, replace))
        self._rules_path, self._rules = path, rules
        return rules

    @staticmethod
    def _separate_glued_blocks(soup) -> None:
        # Some EPUBs (e.g. Calibre output) have no whitespace between block tags
        # ("...sim.</p><p>Já..."), so get_text() glues words across paragraphs.
        # Insert a newline only where two text nodes from different block elements
        # touch with no whitespace, leaving well-formatted EPUBs unchanged.
        def block_of(node):
            return next((p for p in node.parents if p.name in _BLOCK_TAGS), None)

        strings = [s for s in soup.find_all(string=True) if type(s) in (NavigableString, CData)]
        for prev, cur in pairwise(strings):
            if not prev or not cur or prev[-1].isspace() or cur[0].isspace():
                continue
            if block_of(prev) is not block_of(cur):
                cur.insert_before("\n")
