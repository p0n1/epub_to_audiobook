from dataclasses import dataclass
from typing import List, Optional, Tuple

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.cover_image import CoverImage

EPUB = "epub"


@dataclass(frozen=True)
class ParsedChapter:
    idx: int
    display_title: str
    legacy_filename_title: str
    text: str
    source_href: Optional[str] = None
    spine_index: Optional[int] = None


class BaseBookParser:  # Base interface for books parsers
    # Base Book Parser interface
    def __init__(self, config: GeneralConfig):
        self.config = config
        self.validate_config()

    def __str__(self) -> str:
        return f"{self.config}"

    def validate_config(self):
        raise NotImplementedError

    def get_book(self):
        raise NotImplementedError

    def get_book_title(self) -> str:
        raise NotImplementedError

    def get_book_author(self) -> str:
        raise NotImplementedError

    def get_book_cover(self) -> Optional[CoverImage]:
        """Return a CoverImage, or None if no cover is found."""
        raise NotImplementedError

    def get_chapters(self, break_string) -> List[Tuple[str, str]]:
        raise NotImplementedError

    def get_parsed_chapters(self, break_string: str) -> list[ParsedChapter]:
        nonempty = ((title, text) for title, text in self.get_chapters(break_string) if text.strip())
        return [ParsedChapter(idx, title, title, text)
                for idx, (title, text) in enumerate(nonempty, 1)]


# Common support methods for all book parsers

def get_supported_book_parsers() -> List[str]:
    return [EPUB]


def get_book_parser(config) -> BaseBookParser:
    if config.input_file.lower().endswith(f".{EPUB}"):
        from audiobook_generator.book_parsers.epub_book_parser import EpubBookParser
        return EpubBookParser(config)
    # elif <- new book parser goes here
    else:
        raise NotImplementedError(f"Unsupported file format: {config.input_file}")
