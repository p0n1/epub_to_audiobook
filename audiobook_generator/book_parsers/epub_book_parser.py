import logging
import posixpath
import re
from collections import defaultdict
from itertools import chain, groupby
from typing import List, Optional, Tuple
from urllib.parse import unquote, urlsplit

import ebooklib
from bs4 import BeautifulSoup
from bs4.element import CData, NavigableString
from ebooklib import epub

from audiobook_generator.book_parsers.base_book_parser import BaseBookParser
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.cover_image import CoverImage

logger = logging.getLogger(__name__)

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
_ENDNOTE_NUMBER = re.compile(r'(?<!\d\.)(?<=[a-zA-Z.,!?;”")])(?!\d+\.\d)\d+')
_REFERENCE_NUMBER = re.compile(r"\[\d+(\.\d+)?\]")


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
        raise ImportError(
            "Chinese conversion (--zh_convert) requires opencc-python-reimplemented. "
            "Install it with: pip install opencc-python-reimplemented (or pip install '.[zh]')"
        ) from error
    return OpenCC(mode)


class EpubBookParser(BaseBookParser):
    def __init__(self, config: GeneralConfig):
        super().__init__(config)
        self.book = epub.read_epub(self.config.input_file, {"ignore_ncx": True})

    def __str__(self) -> str:
        return super().__str__()

    def validate_config(self):
        if self.config.input_file is None:
            raise ValueError("Epub Parser: Input file cannot be empty")
        if not self.config.input_file.lower().endswith(".epub"):
            raise ValueError(f"Epub Parser: Unsupported file format: {self.config.input_file}")

    def get_book(self):
        return self.book

    def get_book_title(self) -> str:
        if self.book.get_metadata('DC', 'title'):
            return self.book.get_metadata("DC", "title")[0][0]
        return "Untitled"

    def get_book_author(self) -> str:
        if self.book.get_metadata('DC', 'creator'):
            return self.book.get_metadata("DC", "creator")[0][0]
        return "Unknown"

    def get_book_cover(self) -> Optional[CoverImage]:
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

    def get_chapters(self, break_string) -> List[Tuple[str, str]]:
        chapters = []
        search_and_replaces = self.get_search_and_replaces()
        converter = _get_zh_converter(self.config.zh_convert)
        documents = self._spine_documents()
        inline_notes = {}
        if self.config.footnote_mode in ("remove", "inline"):
            documents = list(documents)
            inline_notes = self._process_footnotes(documents)

        for _, soup in documents:
            self._separate_glued_blocks(soup)
            notes = inline_notes.get(id(soup), ())
            protect_notes = bool(notes) and (self.config.remove_endnotes or self.config.remove_reference_numbers)
            if protect_notes:
                # Apply legacy number cleanup only to the prose between the inserted notes.
                parts = []
                for is_note, strings in groupby(soup.strings, key=lambda node: id(node) in notes):
                    text = "".join(strings)
                    if self.config.remove_urls:
                        text = _remove_urls(text)
                    parts.append(text if is_note else self._remove_reference_markers(text))
                raw = "".join(parts)
            else:
                raw = soup.get_text(strip=False)
                if self.config.remove_urls:
                    raw = _remove_urls(raw)
            logger.debug(f"Raw text: <{raw[:]}>")

            # Replace excessive whitespaces and newline characters based on the mode
            if self.config.newline_mode == "single":
                cleaned_text = re.sub(r"[\n]+", break_string, raw.strip())
            elif self.config.newline_mode == "double":
                cleaned_text = re.sub(r"[\n]{2,}", break_string, raw.strip())
            elif self.config.newline_mode == "none":
                cleaned_text = re.sub(r"[\n]+", " ", raw.strip())
            else:
                raise ValueError(f"Invalid newline mode: {self.config.newline_mode}")

            logger.debug(f"Cleaned text step 1: <{cleaned_text[:]}>")
            cleaned_text = re.sub(r"\s+", " ", cleaned_text)
            logger.debug(f"Cleaned text step 2: <{cleaned_text[:100]}>")

            if not protect_notes:
                cleaned_text = self._remove_reference_markers(cleaned_text)

            # Does user defined search and replaces
            for search_and_replace in search_and_replaces:
                cleaned_text = re.sub(search_and_replace['search'], search_and_replace['replace'], cleaned_text)
            logger.debug(f"Cleaned text step 5: <{cleaned_text[:100]}>")

            # Get proper chapter title
            if self.config.title_mode == "auto":
                title = ""
                title_levels = ['title', 'h1', 'h2', 'h3']
                for level in title_levels:
                    if soup.find(level):
                        title = soup.find(level).text
                        break
                if title.strip() == "" or re.match(r'^\d{1,3}$',title) is not None:
                    title = cleaned_text[:60]
            elif self.config.title_mode == "tag_text":
                title = ""
                title_levels = ['title', 'h1', 'h2', 'h3']
                for level in title_levels:
                    if soup.find(level):
                        title = soup.find(level).text
                        break
                if title.strip() == "":
                    title = "<blank>"
            elif self.config.title_mode == "first_few":
                title = cleaned_text[:60]
            else:
                raise ValueError("Unsupported title_mode")
            if converter is not None:
                cleaned_text = converter.convert(cleaned_text)
                title = converter.convert(title)
            logger.debug(f"Raw title: <{title}>")
            title = self._sanitize_title(title, break_string)
            logger.debug(f"Sanitized title: <{title}>")

            chapters.append((title, cleaned_text))
            soup.decompose()
        return chapters

    def _spine_documents(self):
        # The manifest order can differ from the reading order.
        for idref, _ in self.book.spine:
            item = self.book.get_item_with_id(idref)
            if item is not None and item.get_type() == ebooklib.ITEM_DOCUMENT:
                yield posixpath.normpath(item.get_name()), BeautifulSoup(item.get_content(), "lxml-xml")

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

        def resolve(path, soup, href):
            try:
                link = urlsplit(href)
            except ValueError:
                return None, ""
            if link.scheme or link.netloc or not link.fragment:
                return None, ""
            if link.path:
                relative_path = unquote(link.path)
                soup = by_path.get(posixpath.normpath(posixpath.join(posixpath.dirname(path), relative_path)))
                if soup is None:
                    matches = by_basename[posixpath.basename(relative_path)]
                    if len(matches) == 1:
                        soup = matches[0]
            return soup, unquote(link.fragment)

        # Resolve every citation before removing any targets. Group by container
        # identity because several fragment IDs can point into the same note.
        paths = {id(soup): path for path, soup in documents}
        target_matches, marker_matches, backlink_candidates = [], [], []
        references = defaultdict(list)
        containers = {}
        for path, soup in documents:
            for anchor in soup.find_all("a", href=True):
                label = anchor.get_text(strip=True)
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
                target = target_soup.find(id=fragment) if target_soup is not None else None
                container = self._note_container(target)
                if container is None or any(parent is container for parent in anchor.parents):
                    continue
                # A shared superscript may contain multiple links or other text.
                citation = anchor
                if sup and len(sup.find_all("a")) == 1 and sup.get_text(strip=True) == label and all(
                    image.find_parent("a") is anchor for image in sup.find_all("img")
                ):
                    citation = sup
                note_target = self._has_note_target_evidence(container, fragment)
                candidate = (soup, anchor, citation, target_soup, container, not (note_target or marker))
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
        for source, anchor, citation, target_soup, container, needs_backlink in chain(
            target_matches, marker_matches, backlink_candidates,
        ):
            if id(anchor) in backlink_ids:
                continue
            citation_ids = set()
            # Backlinks can point to the citation, an inline wrapper, or its paragraph.
            tag = anchor
            while tag is not None:
                if tag.has_attr("id"):
                    citation_ids.add(tag["id"])
                if tag.name in _BLOCK_TAGS:
                    break
                tag = tag.parent
            returning_links = {}
            for link in container.find_all("a", href=True):
                linked_soup, fragment = resolve(paths[id(target_soup)], target_soup, link["href"])
                if (linked_soup is source and fragment in citation_ids
                        or self._is_backlink(link, link.get_text(strip=True))):
                    returning_links[id(link)] = link
            if needs_backlink and not returning_links:
                continue
            key = id(container)
            containers[key] = container
            references[key].append((source, anchor, citation))
            backlinks[key].update(returning_links)
            backlink_ids.update(returning_links)

        note_texts = {}
        for key, container in containers.items():
            references[key] = [ref for ref in references[key] if id(ref[1]) not in backlink_ids]
            if not references[key]:
                continue
            if self.config.footnote_mode == "inline":
                for link in backlinks[key].values():
                    if link.parent is not None:
                        link.decompose()
                self._separate_glued_blocks(container)
                note_text = _BACK_ARROW.sub("", container.get_text())
                note_text = " ".join(note_text.split())
                note_texts[key] = _LEADING_NOTE_MARKER.sub("", note_text, count=1)

        for key, container in containers.items():
            if references[key] and container.parent is not None:
                container.decompose()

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
        return inline_notes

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

    def _has_note_target_evidence(self, container, fragment: str) -> bool:
        return (
            container.name == "aside"
            or self._is_typed_note(container)
            or any(_NOTE_ID.match(name) for name in (
                fragment, container.get("id", ""), *container.get("class", "").split(),
            ))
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
        search_and_replaces = []
        if self.config.search_and_replace_file:
            with open(self.config.search_and_replace_file, encoding="utf-8") as fp:
                for line in fp:
                    line = line.rstrip("\r\n")
                    if "==" not in line or line.startswith(("==", "#")):
                        continue
                    search, replace = line.split("==", 1)
                    search_and_replaces.append({"search": search, "replace": replace})
        return search_and_replaces

    @staticmethod
    def _separate_glued_blocks(soup) -> None:
        # Some EPUBs (e.g. Calibre output) have no whitespace between block tags
        # ("...sim.</p><p>Já..."), so get_text() glues words across paragraphs.
        # Insert a newline only where two text nodes from different block elements
        # touch with no whitespace, leaving well-formatted EPUBs unchanged.
        def block_of(node):
            return next((p for p in node.parents if p.name in _BLOCK_TAGS), None)

        strings = [s for s in soup.find_all(string=True) if type(s) in (NavigableString, CData)]
        for prev, cur in zip(strings, strings[1:]):
            if not prev or not cur or prev[-1].isspace() or cur[0].isspace():
                continue
            if block_of(prev) is not block_of(cur):
                cur.insert_before("\n")

    @staticmethod
    def _sanitize_title(title, break_string) -> str:
        # replace MAGIC_BREAK_STRING with a blank space
        # strip incase leading bank is missing
        title = title.replace(break_string, " ")
        sanitized_title = re.sub(r"[^\w\s]", "", title, flags=re.UNICODE)
        sanitized_title = re.sub(r"\s+", "_", sanitized_title.strip())
        return sanitized_title
