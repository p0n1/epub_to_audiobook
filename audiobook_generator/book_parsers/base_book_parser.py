from dataclasses import dataclass

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.cover_image import CoverImage

EPUB = "epub"


class MissingOpenCC(ImportError):
    """The optional Chinese conversion package is unavailable."""


class InvalidReplacementRule(ValueError):
    def __init__(self, path, line, cause):
        self.line = line
        super().__init__(f"{path}:{line}: {cause}")


@dataclass(frozen=True)
class ParsedChapter:
    idx: int
    display_title: str
    text: str
    source_href: str | None = None
    spine_index: int | None = None
    boundary_key: tuple[str, int, int, int] | None = None


class BaseBookParser:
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

    def get_book_language(self) -> str | None:
        return None

    def get_book_languages(self) -> tuple[str, ...]:
        language = self.get_book_language()
        return (language,) if language else ()

    def get_book_cover(self) -> CoverImage | None:
        """Return a CoverImage, or None if no cover is found."""
        raise NotImplementedError

    def get_chapters(self, break_string) -> list[tuple[str, str]]:
        raise NotImplementedError

    def get_parsed_chapters(self, break_string: str) -> list[ParsedChapter]:
        nonempty = ((title, text) for title, text in self.get_chapters(break_string) if text.strip())
        return [ParsedChapter(idx, title, text)
                for idx, (title, text) in enumerate(nonempty, 1)]


def get_book_parser(config) -> BaseBookParser:
    if config.input_file.lower().endswith(f".{EPUB}"):
        from audiobook_generator.book_parsers.epub_book_parser import EpubBookParser
        return EpubBookParser(config)
    raise NotImplementedError(f"Unsupported file format: {config.input_file}")
