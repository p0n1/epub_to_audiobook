import logging
import posixpath
import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import chain, groupby, pairwise
from typing import List, Optional, Tuple
from urllib.parse import quote, unquote, urlsplit

import ebooklib
from bs4 import BeautifulSoup
from bs4.element import CData, Comment, NavigableString, Tag
from ebooklib import epub

from audiobook_generator.book_parsers.base_book_parser import BaseBookParser, ParsedChapter
from audiobook_generator.book_parsers.epub_reader import read_book
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.cover_image import CoverImage
from audiobook_generator.utils.pauses import BREAK_MARKER, MarkedText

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


def _label(text):
    return " ".join((text or "").replace(BREAK_MARKER, " ").split())


def _effective(label):
    return bool(label and not re.fullmatch(r"\d{1,3}", label))


@dataclass
class _SpineDocument:
    path: str
    item: epub.EpubHtml
    soup: BeautifulSoup
    body: Tag
    title: str
    excluded: list[tuple[Comment, Tag]]


class EpubBookParser(BaseBookParser):
    def __init__(self, config: GeneralConfig):
        super().__init__(config)
        self._rules_path = None
        self._rules = []
        self.get_search_and_replaces()
        self._conversion_mode = "none"
        self._converter = None
        self.book = read_book(self.config.input_file)

    def __str__(self) -> str:
        return super().__str__()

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
        values = self.book.get_metadata("DC", key)
        return values[0][0] if values else fallback

    def get_book_title(self) -> str:
        return self._convert(self._metadata("title", "Untitled"))

    def get_book_author(self) -> str:
        return self._convert(self._metadata("creator", "Unknown"))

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
        # Historical callers also see empty spine entries and sanitized titles.
        return [(chapter.legacy_filename_title, chapter.text) for chapter in self._chapters(break_string)]

    def get_parsed_chapters(self, break_string: str) -> list[ParsedChapter]:
        return [chapter for chapter in self._chapters(break_string) if chapter.text.strip()]

    def _chapters(self, break_string):
        rules = self.get_search_and_replaces()
        mode = self.config.title_mode
        if mode not in ("auto", "tag_text", "first_few"):
            raise ValueError("Unsupported title_mode")
        if self.config.newline_mode not in ("single", "double", "none"):
            raise ValueError(f"Invalid newline mode: {self.config.newline_mode}")
        toc = self._toc_titles() if mode == "auto" else {}
        documents = self._spine_documents()
        inline_notes = {}
        if self.config.footnote_mode in ("remove", "inline"):
            documents = list(documents)
            inline_notes = self._process_footnotes([(doc.path, doc.body) for doc in documents])

        idx = 0
        for spine_index, doc in enumerate(documents):
            notes = inline_notes.get(id(doc.body), ())
            paragraphs = list(self._paragraphs(doc.body, notes, rules))
            display = self._display_title(doc, toc, paragraphs)
            if break_string.strip() == BREAK_MARKER:
                text = MarkedText(tuple(self._convert(p) for p in paragraphs))
            else:
                # Preserve custom separators and the legacy provider naming inputs.
                separator = "\n\n" if break_string in ("   ", ". ") else break_string
                text = self._convert(separator.join(paragraphs))

            # Restore excluded nodes only for the historical filename calculation,
            # after speech, display labels and cross-document notes are finalized.
            for placeholder, tag in doc.excluded:
                if getattr(placeholder, "parent", None) is not None:
                    placeholder.replace_with(tag)
            legacy = self._legacy_title(doc.soup, notes, break_string, rules)
            legacy_converted = self._convert(legacy)
            display = legacy_converted if display == legacy else self._convert(display)
            if text.strip():
                idx += 1
            elif doc.soup.get_text(strip=True):
                logger.warning("Empty chapter after cleanup at %s. Check existing filenames and migrate "
                               "older outputs if chapter numbers have shifted.", doc.path)
            yield ParsedChapter(idx, display, self._sanitize_title(legacy_converted, break_string),
                                text, doc.path, spine_index)
            doc.soup.decompose()

    def _paragraphs(self, body, notes, rules):
        for nodes in self._blocks(body):
            raw = self._prose(nodes, notes)
            if self.config.newline_mode == "single":
                parts = raw.split("\n")
            elif self.config.newline_mode == "double":
                parts = re.split(r"\n(?:[^\S\n]*\n)+", raw)
            else:
                parts = [raw]
            # Rules are scoped to each paragraph so even \s+ cannot erase pauses.
            for part in parts:
                part = re.sub(r"\s+", " ", part.strip())
                if part:
                    cleaned = self._replace(part, rules).strip()
                    if cleaned:
                        yield cleaned

    def _display_title(self, doc, toc, paragraphs):
        if self.config.title_mode == "tag_text":
            return _label(doc.title or self._first_tag(doc.body)) or "<blank>"
        if self.config.title_mode == "auto":
            if doc.path in toc:
                return toc[doc.path]
            for level in ("h1", "h2", "h3"):
                for node in doc.body.find_all(level):
                    heading = _label(" ".join("".join(block) for block in self._blocks(node)))
                    if _effective(heading):
                        return heading
            # EbookLib rebuilds the head and usually discards the original title.
            title = doc.title
            if doc.item.content:
                original = BeautifulSoup(doc.item.content, "lxml-xml")
                if original.title:
                    title = original.title.get_text()
                original.decompose()
            title = _label(title)
            if _effective(title) and title.casefold() not in {
                _label(self._metadata("title", "Untitled")).casefold(), "untitled", "document",
                "title", "chapter", "untitled document", "unknown", "contents",
            }:
                return title
        return _label(" ".join(paragraphs))[:60].strip()

    @staticmethod
    def _first_tag(soup):
        for level in ("title", "h1", "h2", "h3"):
            node = soup.find(level)
            if node is not None:
                return node.get_text()
        return ""

    @staticmethod
    def _blocks(body):
        nodes = []
        previous = None
        for node in body.descendants:
            if node.name == "br":
                if nodes:
                    yield nodes
                    nodes = []
            elif type(node) in (NavigableString, CData):
                block = next((parent for parent in node.parents if parent.name in _BLOCK_TAGS), None)
                if nodes and block is not previous:
                    yield nodes
                    nodes = []
                nodes.append(node)
                previous = block
        if nodes:
            yield nodes

    def _prose(self, nodes, notes):
        parts = []
        for is_note, strings in groupby(nodes, key=lambda node: id(node) in notes):
            text = "".join(strings)
            if self.config.remove_urls:
                text = _remove_urls(text)
            parts.append(text if is_note else self._remove_reference_markers(text))
        return "".join(parts)

    @staticmethod
    def _replace(text, rules):
        for pattern, replacement in rules:
            text = pattern.sub(replacement, text)
        return text

    def _legacy_title(self, soup, notes, break_string, rules):
        # Preserve v0.10.1's whitespace and marker lengths before slicing at 60.
        self._separate_glued_blocks(soup)
        title = self._first_tag(soup)
        if self.config.title_mode == "tag_text":
            return title if title.strip() else "<blank>"
        if self.config.title_mode == "auto" and title.strip() and not re.match(r"^\d{1,3}$", title):
            return title

        protect = notes and (self.config.remove_endnotes or self.config.remove_reference_numbers)
        raw = self._prose(soup.strings, notes) if protect else soup.get_text()
        if not protect and self.config.remove_urls:
            raw = _remove_urls(raw)
        raw = raw.strip()
        if self.config.newline_mode != "none":
            pattern = r"\n+" if self.config.newline_mode == "single" else r"\n{2,}"
            raw = re.sub(pattern, lambda _: break_string, raw)
        raw = re.sub(r"\s+", " ", raw)
        if not protect:
            raw = self._remove_reference_markers(raw)
        return self._replace(raw, rules)[:60]

    def _toc_titles(self):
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

        entries = defaultdict(set)

        def visit(items):
            for entry in items:
                if isinstance(entry, tuple):
                    entry, children = entry
                    visit(children)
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
                    continue
                if link.scheme or link.netloc or not link.path:
                    continue
                path = posixpath.normpath(posixpath.join(base, unquote(link.path)))
                entries[path].add((unquote(link.fragment), _label(entry.title)))

        if isinstance(self.book.toc, (list, tuple)):
            visit(self.book.toc)
        titles = {}
        for path, candidates in entries.items():
            direct = {entry for entry in candidates if not entry[0]}
            choices = direct or candidates
            if len(choices) == 1:
                _, label = next(iter(choices))
                if _effective(label):
                    titles[path] = label
        return titles

    def _spine_documents(self):
        for idref, _ in self.book.spine:
            item = self.book.get_item_with_id(idref)
            if item is None or item.get_type() != ebooklib.ITEM_DOCUMENT:
                raise ValueError(f"Missing or invalid spine document idref {idref!r}. Repair or re-export the EPUB.")
            soup = BeautifulSoup(item.get_content(), "lxml-xml")
            title = soup.title.get_text() if soup.title else ""
            excluded = []
            hidden = ("head", "title", "style", "script", "noscript")
            for tag in reversed(soup.find_all(hidden)):
                placeholder = Comment("")
                tag.replace_with(placeholder)
                excluded.append((placeholder, tag))
            yield _SpineDocument(posixpath.normpath(item.get_name()), item, soup, soup.body or soup,
                                 title, excluded)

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
        classes = container.get("class") or []
        if isinstance(classes, str):
            classes = classes.split()
        return (
            container.name == "aside"
            or self._is_typed_note(container)
            or any(_NOTE_ID.match(name) for name in (
                fragment, container.get("id", ""), *classes,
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
                        raise ValueError(f"{path}:{number}: {exc}") from exc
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

    @staticmethod
    def _sanitize_title(title, break_string) -> str:
        # replace MAGIC_BREAK_STRING with a blank space
        # strip incase leading bank is missing
        title = title.replace(break_string, " ")
        sanitized_title = re.sub(r"[^\w\s]", "", title, flags=re.UNICODE)
        sanitized_title = re.sub(r"\s+", "_", sanitized_title.strip())
        return sanitized_title
