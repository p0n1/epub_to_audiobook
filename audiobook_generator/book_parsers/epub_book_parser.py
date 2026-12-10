import logging
import re
from typing import List, Optional, Tuple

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


class EpubBookParser(BaseBookParser):
    def __init__(self, config: GeneralConfig):
        super().__init__(config)
        self.book = epub.read_epub(self.config.input_file, {"ignore_ncx": True})

    def __str__(self) -> str:
        return super().__str__()

    def validate_config(self):
        if self.config.input_file is None:
            raise ValueError("Epub Parser: Input file cannot be empty")
        if not self.config.input_file.endswith(".epub"):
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
        if cover_item and cover_item.media_type.startswith('image/'):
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
        # Read in spine (reading) order; the manifest order can be anything
        for idref, _ in self.book.spine:
            item = self.book.get_item_with_id(idref)
            if item is None or item.get_type() != ebooklib.ITEM_DOCUMENT:
                continue
            content = item.get_content()
            soup = BeautifulSoup(content, "lxml-xml")
            self._separate_glued_blocks(soup)
            raw = soup.get_text(strip=False)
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

            # Removes end-note numbers
            if self.config.remove_endnotes:
                # Preserve both sides of a decimal, including embedded values like v2.5.
                cleaned_text = re.sub(
                    r'(?<!\d\.)(?<=[a-zA-Z.,!?;”")])(?!\d+\.\d)\d+',
                    "",
                    cleaned_text,
                )
                logger.debug(f"Cleaned text step 4: <{cleaned_text[:100]}>")

            # Removes references numbers like [1] or [2.3]
            if self.config.remove_reference_numbers:
                cleaned_text = re.sub(r'\[\d+(\.\d+)?\]', '', cleaned_text)
                logger.debug(f"Cleaned text step 4.1 (removed brackets): <{cleaned_text[:100]}>")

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
            logger.debug(f"Raw title: <{title}>")
            title = self._sanitize_title(title, break_string)
            logger.debug(f"Sanitized title: <{title}>")

            chapters.append((title, cleaned_text))
            soup.decompose()
        return chapters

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
