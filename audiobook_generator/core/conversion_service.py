"""Inspect books and convert chapters independently of the CLI."""

import logging
import mimetypes
import os
import tempfile
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext
from copy import copy
from dataclasses import dataclass

from audiobook_generator.book_parsers.base_book_parser import (
    BaseBookParser,
    ParsedChapter,
    get_book_parser,
)
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.audio_io import (
    FORMATS,
    RAW_FORMATS,
    check_cancelled,
    defer_merge_validation,
    validate_playable_audio,
)
from audiobook_generator.core.audio_packager import package_m4b
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.core.cover_image import CoverImage
from audiobook_generator.core.job_manifest import (
    JobManifest,
    input_hashes,
    subset_m4b_name,
)
from audiobook_generator.tts_providers.base_tts_provider import (
    BaseTTSProvider,
    CostEstimate,
    get_tts_provider,
)
from audiobook_generator.utils.filename_sanitizer import (
    ChapterPaths,
    make_safe_filename,
    plan_chapter_paths,
)
from audiobook_generator.utils.pauses import MarkedText

logger = logging.getLogger(__name__)

_MIME_TO_EXT = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/svg+xml": "svg",
    "image/tiff": "tiff",
    "image/bmp": "bmp",
}


def _ext_for_mime(mime: str) -> str:
    """Return a safe file extension for an image MIME type, defaulting to 'jpg'."""
    if not mime:
        return "jpg"
    if mime in _MIME_TO_EXT:
        return _MIME_TO_EXT[mime]
    ext = mimetypes.guess_extension(mime)
    return ext.lstrip(".") if ext else "jpg"


def _text_preview(text: str, limit: int = 200) -> str:
    if not isinstance(text, MarkedText):
        return text[:limit]

    separator = "\n\n"
    parts = []
    length = 0
    for paragraph in text.paragraphs:
        if parts:
            length += len(separator)
        parts.append(paragraph[:limit])
        length += len(paragraph)
        if length >= limit:
            break
    return separator.join(parts)[:limit]


@dataclass
class ChapterInfo:
    idx: int
    title: str
    char_count: int
    text_preview: str


@dataclass
class BookInspection:
    book_title: str
    book_author: str
    cover: CoverImage | None
    chapters: list[ChapterInfo]
    total_chars: int
    estimated_cost: float | None
    is_free: bool
    cost_estimate: CostEstimate | None = None


@dataclass
class ConversionEvent:
    """Progress counts include chapters that finished, were skipped, or failed."""

    event_type: str
    chapter_idx: int | None = None
    chapter_title: str | None = None
    completed_chapters: int = 0
    total_chapters: int = 0
    output_file: str | None = None
    error: str | None = None
    message: str = ""


@dataclass
class ConversionResult:
    output_folder: str
    book_title: str
    book_author: str
    total_chapters: int
    completed_chapters: list[int]
    skipped_chapters: list[int]
    failed_chapters: list[tuple[int, str]]
    cancelled: bool
    output_files: list[tuple[int, str, str]]
    cover_path: str | None = None
    m4b_path: str | None = None
    status: str = "succeeded"
    error: str | None = None
    book_ready: bool = False
    manifest_path: str | None = None


@contextmanager
def _staged_output(path):
    """Replace the destination entry without following an existing file symlink."""
    with tempfile.TemporaryDirectory(dir=os.path.dirname(path)) as staging_dir:
        staged_path = os.path.join(staging_dir, "output")
        yield staged_path
        os.replace(staged_path, path)


def _plan_outputs(config, provider, chapters, book_title, author):
    extension = provider.get_output_file_extension()
    if extension not in FORMATS and extension not in RAW_FORMATS:
        raise ValueError(f"Unsupported audio format: {extension}")
    m4b = None
    if config.output_m4b:
        m4b = make_safe_filename(book_title, None, config.output_folder, ".m4b", collision_check=False)
    template = vars(config).get("filename_template")
    paths = plan_chapter_paths(chapters, config.output_folder, extension, template, book_title, author, m4b)
    return paths, m4b


def _process_chapter(
    config: GeneralConfig, provider: BaseTTSProvider | None, tags: AudioTags, text: str,
    cancel_event: threading.Event | None = None, *, paths: ChapterPaths, skip: bool, on_text=None,
) -> tuple[str, str | None]:
    if config.output_text:
        with _staged_output(paths.text) as staged_path:
            with open(staged_path, "w", encoding="utf-8") as text_file:
                text_file.write(text)
        if on_text is not None:
            on_text(paths.text)
    if config.preview:
        return "chapter_completed", None

    output_file = paths.audio
    audio_ext = os.path.splitext(output_file)[1]
    if skip:
        return "chapter_skipped", output_file

    with tempfile.TemporaryDirectory(dir=config.output_folder) as staging_dir:
        staged_file = os.path.join(staging_dir, "chapter" + audio_ext)
        with defer_merge_validation(staged_file):
            provider.text_to_speech(text, staged_file, tags)
        check_cancelled(cancel_event)
        if os.path.islink(staged_file) or not os.path.isfile(staged_file) or not os.path.getsize(staged_file):
            raise ValueError("Provider produced missing or empty audio")
        validate_playable_audio(staged_file, cancel_event)
        check_cancelled(cancel_event)
        os.replace(staged_file, output_file)
    return "chapter_completed", output_file


def _select_indices(config: GeneralConfig, chapter_indices: Sequence[int] | None, count: int) -> list[int]:
    if chapter_indices is not None:
        if not chapter_indices:
            raise ValueError("chapter_indices must contain at least one chapter index.")
        for idx in chapter_indices:
            if isinstance(idx, bool) or not isinstance(idx, int) or not 1 <= idx <= count:
                raise ValueError(f"Chapter index {idx} is out of range. Expected an integer from 1 to {count}.")
        return sorted(set(chapter_indices))

    start, end = config.chapter_start, config.chapter_end
    if start < 1 or start > count:
        raise ValueError(f"Chapter start index {start} is out of range. Check your input.")
    if end < -1 or end > count:
        raise ValueError(f"Chapter end index {end} is out of range. Check your input.")
    if end == -1:
        end = count
    if start > end:
        raise ValueError(f"Chapter start index {start} is larger than chapter end index {end}. Check your input.")
    return list(range(start, end + 1))


def _close_provider(provider):
    # Older duck-typed providers may not implement the lifecycle hook.
    close = getattr(provider, "close", None)
    if close is not None:
        close()


class ConversionService:
    """Coordinate conversion independently of the CLI.

    When supplied, on_inspection receives the selected inspection and the full
    chapter count before confirmation or file creation.
    """

    def __init__(
        self,
        book_parser_factory: Callable[[GeneralConfig], BaseBookParser] = get_book_parser,
        tts_provider_factory: Callable[[GeneralConfig], BaseTTSProvider] = get_tts_provider,
        *,
        on_inspection: Callable[[BookInspection, int], None] | None = None,
    ):
        self._book_parser_factory = book_parser_factory
        self._tts_provider_factory = tts_provider_factory
        self._on_inspection = on_inspection

    @contextmanager
    def _read_book(self, config: GeneralConfig):
        parser = self._book_parser_factory(config)
        provider = self._tts_provider_factory(config)
        try:
            break_string = provider.get_break_string()
            parse = getattr(parser, "get_parsed_chapters", None)
            chapters = parse(break_string) if parse else None
            if not isinstance(chapters, list):
                # Older duck-typed parsers only implement the tuple interface.
                chapters = BaseBookParser.get_parsed_chapters(parser, break_string)
            yield parser, provider, chapters
        finally:
            _close_provider(provider)

    @staticmethod
    def _inspect(
        book_title: str, book_author: str, cover: CoverImage | None,
        provider: BaseTTSProvider,
        chapters: list[ParsedChapter],
        indices: Sequence[int], skipped=(),
    ) -> BookInspection:
        chapter_info = []
        for idx in indices:
            chapter = chapters[idx - 1]
            title, text = chapter.display_title, chapter.text
            chapter_info.append(ChapterInfo(idx, title, len(text), _text_preview(text)))
        total_chars = sum(chapter.char_count for chapter in chapter_info)
        billable = sum(ch.char_count for ch in chapter_info if ch.idx not in skipped)
        estimate = getattr(provider, "get_cost_estimate", lambda _: None)(billable)
        if not billable:
            estimate = CostEstimate("free", note="No synthesis required")
        if isinstance(estimate, CostEstimate):
            amount = estimate.amount
        else:
            amount = provider.estimate_cost(billable)
            estimate = CostEstimate("free") if provider.is_free() else CostEstimate("estimated", amount)
        return BookInspection(
            book_title=book_title,
            book_author=book_author,
            cover=cover,
            chapters=chapter_info,
            total_chars=total_chars,
            estimated_cost=amount,
            is_free=estimate.kind == "free",
            cost_estimate=estimate,
        )

    def inspect_book(self, config: GeneralConfig) -> BookInspection:
        """Inspect all non-empty chapters without exporting text or audio."""
        with self._read_book(copy(config)) as (parser, provider, chapters):
            return self._inspect(parser.get_book_title(), parser.get_book_author(), parser.get_book_cover(),
                                 provider, chapters, range(1, len(chapters) + 1))

    def plan(self, config, chapter_indices=None, *, run_id: str | None = None, cancel_event=None):
        """Read-only snapshot shared by quotes and conversion."""
        config = copy(config) if isinstance(config, GeneralConfig) else GeneralConfig(config)
        hashes = input_hashes(config)
        with self._read_book(config) as (parser, provider, chapters):
            indices = _select_indices(config, chapter_indices, len(chapters))
            title, author = parser.get_book_title(), parser.get_book_author()
            planned, m4b_filename = _plan_outputs(
                config, provider, chapters, title, author,
            )
            if config.output_m4b and len(indices) != len(chapters):
                m4b_filename = subset_m4b_name(title, config.output_folder, indices)
            worker_template = copy(config)
            prepare = getattr(provider, "prepare_worker_config", None)
            if prepare is not None:
                prepare(worker_template)
            job = JobManifest(worker_template, hashes, chapters, planned, indices,
                              run_id=run_id, cancel_event=cancel_event)
            inspection = self._inspect(title, author, parser.get_book_cover(), provider, chapters,
                                       indices, job.skips)

        return config, chapters, planned, m4b_filename, worker_template, job, inspection

    def convert(
        self,
        config: GeneralConfig,
        *,
        chapter_indices: Sequence[int] | None = None,
        on_event: Callable[[ConversionEvent], None] | None = None,
        cancel_event: threading.Event | None = None,
        run_id: str | None = None,
        on_plan: Callable[[JobManifest, BookInspection], None] | None = None,
        confirm_callback: Callable[[BookInspection], bool] | None = None,
    ) -> ConversionResult:
        """Convert selected chapters, delivering progress callbacks serially across threads."""
        if cancel_event is None:
            cancel_event = threading.Event()

        try:
            config, chapters, planned, m4b_filename, worker_template, job, inspection = self.plan(
                config, chapter_indices, run_id=run_id, cancel_event=cancel_event,
            )
        except InterruptedError:
            if on_event is not None:
                on_event(ConversionEvent("cancelled"))
            return ConversionResult(
                output_folder=os.fspath(config.output_folder), book_title="", book_author="", total_chapters=0,
                completed_chapters=[], skipped_chapters=[], failed_chapters=[], output_files=[],
                cancelled=True, status="cancelled",
            )
        indices = job.indices
        if on_plan is not None:
            on_plan(job, inspection)

        result = ConversionResult(
            output_folder=os.fspath(config.output_folder),
            book_title=inspection.book_title,
            book_author=inspection.book_author,
            total_chapters=len(indices),
            completed_chapters=[],
            skipped_chapters=[],
            failed_chapters=[],
            cancelled=False,
            output_files=[],
        )
        event_lock = threading.Lock()
        completed_count = 0
        remaining = iter(indices)

        def emit(event_type: str, **details) -> None:
            if on_event is not None:
                on_event(ConversionEvent(
                    event_type,
                    completed_chapters=completed_count,
                    total_chapters=result.total_chapters,
                    **details,
                ))

        def process(idx: int, get_worker_provider) -> None:
            nonlocal completed_count
            chapter = chapters[idx - 1]
            title, text = chapter.display_title, chapter.text
            with event_lock:
                if cancel_event.is_set():
                    return
                emit("chapter_started", chapter_idx=idx, chapter_title=title)

            def published_text(path):
                with event_lock:
                    job.record_file(path, "text", idx)

            tags = AudioTags(title, result.book_author, result.book_title, idx, inspection.cover)
            output_file = error = None
            try:
                skip = idx in job.skips
                chapter_provider = None if config.preview or skip else get_worker_provider()
                event_type, output_file = _process_chapter(
                    config, chapter_provider, tags, text, cancel_event, paths=planned[idx], skip=skip,
                    on_text=published_text if run_id else None,
                )
            except Exception as exc:
                if cancel_event.is_set():
                    return
                logger.debug("Chapter %s failed", idx, exc_info=True)
                error = str(exc) or type(exc).__name__
                event_type = "chapter_failed"

            with event_lock:
                job.record(idx, event_type)
                if error is not None:
                    result.failed_chapters.append((idx, error))
                elif event_type == "chapter_skipped":
                    result.skipped_chapters.append(idx)
                else:
                    result.completed_chapters.append(idx)
                if output_file is not None:
                    result.output_files.append((idx, title, output_file))
                completed_count += 1
                emit(event_type, chapter_idx=idx, chapter_title=title, output_file=output_file, error=error)

        if self._on_inspection is not None:
            self._on_inspection(inspection, len(chapters))

        should_confirm = not (inspection.is_free or config.no_prompt or config.preview)
        if not cancel_event.is_set() and should_confirm and confirm_callback is not None:
            try:
                result.cancelled = not confirm_callback(inspection)
            except KeyboardInterrupt:
                cancel_event.set()
        if result.cancelled or cancel_event.is_set():
            result.cancelled = True
            result.status = "cancelled"
            emit("cancelled")
            return result

        max_workers = max(1, int(config.worker_count or 1))

        def run_worker():
            worker_provider = None

            def get_worker_provider():
                nonlocal worker_provider
                if worker_provider is None:
                    worker_config = copy(worker_template)
                    worker_config._cancel_event = cancel_event
                    worker_provider = self._tts_provider_factory(worker_config)
                return worker_provider

            try:
                while not cancel_event.is_set():
                    with event_lock:
                        idx = next(remaining, None)
                    if idx is None:
                        break
                    process(idx, get_worker_provider)
            except BaseException:
                cancel_event.set()
                raise
            finally:
                if worker_provider is not None:
                    _close_provider(worker_provider)

        publication = nullcontext() if config.preview and not config.output_text else job.publication(result)
        try:
            with publication:
                if not config.preview and inspection.cover is not None:
                    ext = _ext_for_mime(inspection.cover.mime)
                    result.cover_path = os.path.join(result.output_folder, f"cover.{ext}")
                    with _staged_output(result.cover_path) as staged_path:
                        with open(staged_path, "wb") as cover_file:
                            cover_file.write(inspection.cover.data)
                    if run_id:
                        job.record_file(result.cover_path, "cover")

                emit("started")
                if not cancel_event.is_set():
                    with ThreadPoolExecutor(max_workers=max_workers) as executor:
                        pending = set()
                        try:
                            for _ in range(min(max_workers, len(indices))):
                                pending.add(executor.submit(run_worker))
                            while pending:
                                done, pending = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                                for future in done:
                                    future.result()
                        except KeyboardInterrupt:
                            cancel_event.set()
                    for future in pending:
                        future.result()

                result.completed_chapters.sort()
                result.skipped_chapters.sort()
                result.failed_chapters.sort()
                result.output_files.sort()
                result.cancelled = cancel_event.is_set()
                if config.output_m4b and not config.preview and not result.cancelled:
                    if result.failed_chapters:
                        logger.warning("M4B packaging skipped because one or more chapters failed.")
                    elif result.output_files:
                        try:
                            m4b_path = package_m4b(
                                result.output_files,
                                os.path.join(config.output_folder, m4b_filename),
                                book_title=result.book_title,
                                book_author=result.book_author,
                                cover_path=result.cover_path,
                                cancel_event=cancel_event,
                                bitrate=config.m4b_bitrate,
                            )
                        except KeyboardInterrupt:
                            cancel_event.set()
                            m4b_path = None
                        result.cancelled = cancel_event.is_set()
                        if not result.cancelled and m4b_path is not None:
                            result.m4b_path = m4b_path
                            logger.info("Created M4B audiobook at %s", m4b_path)
                if result.cancelled:
                    result.status = "cancelled"
                elif result.failed_chapters:
                    result.status = "partial" if result.completed_chapters or result.skipped_chapters else "failed"
        except InterruptedError:
            result.cancelled = True
            result.status = "cancelled"
        except Exception as exc:
            result.status = "failed"
            result.error = str(exc) or type(exc).__name__
            emit("failed", error=result.error)
            raise
        emit("completed" if result.status == "succeeded" else result.status)
        return result
