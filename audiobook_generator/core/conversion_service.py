"""Inspect books and convert chapters independently of the CLI."""

import logging
import mimetypes
import os
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import AbstractContextManager, contextmanager, nullcontext
from copy import copy
from dataclasses import dataclass
from time import monotonic

from audiobook_generator.book_parsers.base_book_parser import (
    BaseBookParser,
    ParsedChapter,
    get_book_parser,
)
from audiobook_generator.book_parsers.language import LanguageHint, detect_book_language
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core import audio_tools
from audiobook_generator.core.audio_io import (
    FORMATS,
    RAW_FORMATS,
    check_cancelled,
    defer_merge_validation,
    stage_atomic_output,
    validate_playable_audio,
)
from audiobook_generator.core.audio_packager import package_m4b
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.core.cover_image import CoverImage
from audiobook_generator.core.diagnostics import (
    diagnostic,
    planning_diagnostic,
    synthesis_diagnostic,
)
from audiobook_generator.core.job_manifest import (
    JobManifest,
    input_hashes,
    subset_m4b_name,
)
from audiobook_generator.core.synthesis_log import (
    WaitMonitor,
    progress,
    stage,
    track_chapter_progress,
)
from audiobook_generator.tts_providers.base_tts_provider import (
    BaseTTSProvider,
    CostEstimate,
    get_tts_provider,
)
from audiobook_generator.tts_providers.microsoft import (
    MICROSOFT_BREAK,
    suggested_language,
)
from audiobook_generator.utils.filename_sanitizer import (
    ChapterPaths,
    make_safe_filename,
    plan_chapter_paths,
)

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
    book_language: str | None = None
    language_source: str | None = None
    suggested_language: str | None = None
    declared_language: str | None = None
    book_language_warning: str | None = None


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
    diagnostic: dict | None = None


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

    def _cancel(self):
        self.cancelled = True
        self.status = "cancelled"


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


class _ChapterFailure(Exception):
    def __init__(self, detail):
        self.diagnostic = detail
        super().__init__(detail["code"])


def _process_chapter(
    config: GeneralConfig, provider: BaseTTSProvider | None, tags: AudioTags, text: str,
    cancel_event: threading.Event | None = None, *, paths: ChapterPaths, skip: bool, on_text=None,
    on_progress=None,
) -> tuple[str, str | None]:
    if config.output_text:
        with stage_atomic_output(paths.text) as staged:
            staged.write_text(text, encoding="utf-8")
        if on_text is not None:
            on_text(paths.text)
    if config.preview:
        return "chapter_completed", None

    if skip:
        return "chapter_skipped", paths.audio

    with stage_atomic_output(paths.audio, chapter=True) as staged:
        with defer_merge_validation(staged), stage("tts_request"), track_chapter_progress(on_progress):
            try:
                provider.text_to_speech(text, str(staged), tags)
            except Exception as exc:
                check_cancelled(cancel_event)
                raise _ChapterFailure(synthesis_diagnostic(exc)) from exc
        check_cancelled(cancel_event)
        if staged.is_symlink() or not staged.is_file() or not (size := staged.stat().st_size):
            raise _ChapterFailure(diagnostic("no_audio"))
        started = monotonic()
        try:
            with stage("validation"):
                validate_playable_audio(staged, cancel_event)
        except Exception as exc:
            check_cancelled(cancel_event)
            raise _ChapterFailure(diagnostic("invalid_audio")) from exc
        progress.info("Audio validated bytes=%d elapsed=%.3fs", size, monotonic() - started, chapter_idx=tags.idx)
        check_cancelled(cancel_event)
    progress.info("Chapter published bytes=%d", size, chapter_idx=tags.idx)
    return "chapter_completed", paths.audio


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


def _chapters(parser, break_string):
    parse = getattr(parser, "get_parsed_chapters", None)
    chapters = parse(break_string) if parse else None
    if isinstance(chapters, list):
        return chapters
    # Older duck-typed parsers only implement the tuple interface.
    return BaseBookParser.get_parsed_chapters(parser, break_string)


def _log_progress(idx, completed, total, generated, planned, remaining, elapsed, percent):
    """Count published and reused chapters. Only new audio contributes to throughput."""
    speed = eta = None
    if generated and elapsed > 0:
        rate = generated / elapsed
        speed = round(rate, 2)
        eta = round(remaining / rate, 3)
    progress.info(
        "Progress percent=%.1f%% completed=%d/%d generated_chars=%d/%d "
        "elapsed=%.3fs chars_per_second=%s eta=%s",
        percent, completed, total, generated, planned, elapsed,
        "unknown" if speed is None else f"{speed:.2f}",
        "unknown" if eta is None else f"{eta:.3f}s",
        chapter_idx=idx, extra={"progress": {"chars_per_second": speed, "eta_seconds": eta, "percent": percent}},
    )


def _run_workers(worker, count, cancel_event):
    with ThreadPoolExecutor(max_workers=count) as executor:
        pending = set()
        try:
            for _ in range(count):
                pending.add(executor.submit(worker))
            while pending:
                done, pending = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                for future in done:
                    future.result()
        except KeyboardInterrupt:
            # Signal running providers before executor shutdown waits for them.
            cancel_event.set()
    for future in pending:
        future.result()


def _finish_conversion(result: ConversionResult, config: GeneralConfig, m4b_filename, cancel_event):
    """Finalize chapter order and status before the manifest is published."""
    result.completed_chapters.sort()
    result.skipped_chapters.sort()
    result.failed_chapters.sort()
    result.output_files.sort()
    package = config.output_m4b and not config.preview
    if cancel_event.is_set():
        result._cancel()
    elif result.failed_chapters:
        if package:
            logger.warning("M4B packaging skipped because one or more chapters failed.")
        result.status = "partial" if result.completed_chapters or result.skipped_chapters else "failed"
    elif package and result.output_files:
        try:
            path = package_m4b(
                result.output_files, os.path.join(config.output_folder, m4b_filename),
                book_title=result.book_title, book_author=result.book_author,
                cover_path=result.cover_path, cancel_event=cancel_event, bitrate=config.m4b_bitrate,
            )
        except KeyboardInterrupt:
            cancel_event.set()
            path = None
        if cancel_event.is_set():
            result._cancel()
        elif path is not None:
            result.m4b_path = path
            logger.info("Created M4B audiobook at %s", path)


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
        parser_context: Callable[[], AbstractContextManager] = nullcontext,
    ):
        self._book_parser_factory = book_parser_factory
        self._tts_provider_factory = tts_provider_factory
        self._on_inspection = on_inspection
        self._parser_context = parser_context

    @contextmanager
    def _read_book(self, config: GeneralConfig):
        auto = config.auto_language and not config.voice_name and config.tts in ("edge", "azure")
        chapters = hint = None
        with self._parser_context():
            parser = self._book_parser_factory(config)
            get_languages = getattr(parser, "get_book_languages", None)
            candidate = get_languages() if callable(get_languages) else None
            if not isinstance(candidate, (tuple, list)):
                candidate = (getattr(parser, "get_book_language", lambda: None)(),)
            tags = tuple(candidate)
            # Inspect language for every preview, while only auto-selecting a
            # voice when the user did not explicitly choose one.
            if auto:
                chapters = _chapters(parser, MICROSOFT_BREAK)
                hint = detect_book_language(tags, chapters)
        if auto and hint and not hint.mixed and hint.language and hint.language.split("-")[0] == "zh":
            selected = suggested_language(config, hint.language)
            if selected:
                config.language = selected
                if config.footnote_mode == "inline" and getattr(parser, "has_inline_notes", True):
                    chapters = None  # Localize inserted note labels too.
        provider = self._tts_provider_factory(config)
        try:
            break_string = provider.get_break_string()
            with self._parser_context():
                if chapters is None or break_string != MICROSOFT_BREAK:
                    chapters = _chapters(parser, break_string)
                    if hint is None:
                        hint = detect_book_language(tags, chapters)
                metadata = (parser.get_book_title(), parser.get_book_author(), parser.get_book_cover(), hint)
            yield metadata, provider, chapters
        finally:
            _close_provider(provider)

    @staticmethod
    def _inspect(
        book_title: str, book_author: str, cover: CoverImage | None, hint: LanguageHint,
        provider: BaseTTSProvider,
        chapters: list[ParsedChapter],
        indices: Sequence[int], skipped=(), *, config,
    ) -> BookInspection:
        chapter_info = []
        for idx in indices:
            chapter = chapters[idx - 1]
            text = chapter.text
            chapter_info.append(ChapterInfo(idx, chapter.display_title, len(text), text[:200]))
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
        warning = None
        if hint.mixed:
            warning = "mixed"
        elif hint.metadata and hint.language and hint.metadata.split("-")[0] != hint.language.split("-")[0]:
            warning = "metadata_conflict"
        return BookInspection(
            book_title=book_title,
            book_author=book_author,
            cover=cover,
            chapters=chapter_info,
            total_chars=total_chars,
            estimated_cost=amount,
            is_free=estimate.kind == "free",
            cost_estimate=estimate,
            book_language=hint.language,
            language_source=hint.source,
            suggested_language=None if hint.mixed else suggested_language(config, hint.language),
            declared_language=hint.metadata,
            book_language_warning=warning,
        )

    def inspect_book(self, config: GeneralConfig) -> BookInspection:
        """Inspect all non-empty chapters without exporting text or audio."""
        config = copy(config)
        with self._read_book(config) as (metadata, provider, chapters):
            return self._inspect(*metadata, provider, chapters, range(1, len(chapters) + 1), config=config)

    def plan(self, config, chapter_indices=None, *, run_id: str | None = None, cancel_event=None):
        """Read-only snapshot shared by quotes and conversion."""
        config = copy(config) if isinstance(config, GeneralConfig) else GeneralConfig(config)
        hashes = input_hashes(config)
        with self._read_book(config) as (metadata, provider, chapters):
            indices = _select_indices(config, chapter_indices, len(chapters))
            title, author, cover, _ = metadata
            planned, m4b_filename = _plan_outputs(
                config, provider, chapters, title, author,
            )
            if config.output_m4b and len(indices) != len(chapters):
                m4b_filename = subset_m4b_name(title, config.output_folder, indices)
            worker_template = copy(config)
            prepare = getattr(provider, "prepare_worker_config", None)
            if prepare is not None:
                prepare(worker_template)
            cover_name = f"cover.{_ext_for_mime(cover.mime)}" if cover is not None and not config.preview else None
            job = JobManifest(worker_template, hashes, chapters, planned, indices,
                              m4b_filename=m4b_filename, cover_name=cover_name, cover=cover,
                              run_id=run_id, cancel_event=cancel_event)
            inspection = self._inspect(*metadata, provider, chapters,
                                       indices, job.skips, config=config)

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
            with WaitMonitor(cancel_event) as planning, planning.track(None, "planning"):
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
        except Exception as exc:
            if on_event is not None:
                on_event(ConversionEvent("failed", diagnostic=planning_diagnostic(exc)))
            raise
        indices = job.indices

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

        if self._on_inspection is not None:
            self._on_inspection(inspection, len(chapters))

        try:
            audio_tools.require_tools(job, chapters)
        except InterruptedError:
            cancel_event.set()
        except audio_tools.AudioToolsUnavailable as exc:
            emit("failed", diagnostic=planning_diagnostic(exc))
            raise
        chapter_chars = {ch.idx: ch.char_count for ch in inspection.chapters}
        billable = sum(size for idx, size in chapter_chars.items() if idx not in job.skips)
        worker_count = min(len(indices), max(1, int(config.worker_count or 1)))
        if not cancel_event.is_set():
            if on_plan is not None:
                on_plan(job, inspection)
            progress.info("Plan: selected=%d reuse=%d synthesize=%d total=%d billable_chars=%d workers=%d",
                          len(indices), len(job.skips), len(indices) - len(job.skips), len(chapters), billable, worker_count)
            if config.skip_existing:
                verified = sum(item["verified"] for item in job.skips.values())
                progress.debug("Reuse check: verified=%d legacy=%d", verified, len(job.skips) - verified)

        should_confirm = not (inspection.is_free or config.no_prompt or config.preview)
        if not cancel_event.is_set() and should_confirm and confirm_callback is not None:
            try:
                result.cancelled = not confirm_callback(inspection)
            except KeyboardInterrupt:
                cancel_event.set()
        if result.cancelled or cancel_event.is_set():
            result._cancel()
            emit("cancelled")
            return result

        started = monotonic()
        generated = 0
        remaining_chars = billable
        reused_chars = 0
        in_flight_chars: dict[int, int] = {}

        def log_progress(idx):
            # Keep the snapshot and log emission together under event_lock.
            completed = len(result.output_files)
            partial = sum(in_flight_chars.values())
            effective_generated = generated + partial
            done, total = reused_chars + effective_generated, inspection.total_chars
            if not total:
                done, total = completed, len(indices)
            percent = (1000 * done // total) / 10
            if completed < len(indices):
                percent = min(99.9, percent)
            _log_progress(idx, completed, len(indices), effective_generated, billable,
                          max(0, remaining_chars - partial), monotonic() - started, percent)

        def process(idx: int, get_worker_provider) -> None:
            nonlocal completed_count, generated, remaining_chars, reused_chars
            chapter = chapters[idx - 1]
            title, text = chapter.display_title, chapter.text
            with event_lock:
                if cancel_event.is_set():
                    return
                emit("chapter_started", chapter_idx=idx, chapter_title=title)

            def chunk_done(chars):
                with event_lock:
                    if cancel_event.is_set():
                        return
                    in_flight_chars[idx] = min(chapter_chars[idx], in_flight_chars.get(idx, 0) + chars)
                    log_progress(idx)

            def published_text(path):
                with event_lock:
                    job.record_file(path, "text", idx)

            tags = AudioTags(title, result.book_author, result.book_title, idx, inspection.cover)
            skip = idx in job.skips
            output_file = error = detail = None
            try:
                chapter_provider = None
                if not config.preview and not skip:
                    with stage("synthesis"):
                        chapter_provider = get_worker_provider()
                event_type, output_file = _process_chapter(
                    config, chapter_provider, tags, text, cancel_event, paths=planned[idx], skip=skip,
                    on_progress=chunk_done,
                    on_text=published_text if run_id or (config.implicit_output and not config.preview) else None,
                )
            except Exception as exc:
                if cancel_event.is_set():
                    with event_lock:
                        in_flight_chars.pop(idx, None)
                    return
                detail = exc.diagnostic if isinstance(exc, _ChapterFailure) else diagnostic("publication_failed")
                cause = exc.__cause__ if isinstance(exc, _ChapterFailure) and exc.__cause__ else exc
                error = str(cause) or type(cause).__name__
                event_type = "chapter_failed"

            with event_lock:
                in_flight_chars.pop(idx, None)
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
                if not config.preview:
                    if not skip:
                        remaining_chars -= chapter_chars[idx]
                        if error is None:
                            generated += chapter_chars[idx]
                    elif error is None:
                        reused_chars += chapter_chars[idx]
                    log_progress(idx)
                emit(event_type, chapter_idx=idx, chapter_title=title, output_file=output_file, error=error,
                     diagnostic=detail)

        def run_worker():
            worker_provider = None

            def get_worker_provider():
                nonlocal worker_provider
                if worker_provider is None:
                    worker_config = copy(worker_template)
                    worker_config._cancel_event = cancel_event
                    try:
                        worker_provider = self._tts_provider_factory(worker_config)
                    except Exception as exc:
                        check_cancelled(cancel_event)
                        raise _ChapterFailure(synthesis_diagnostic(exc)) from exc
                return worker_provider

            try:
                while not cancel_event.is_set():
                    with event_lock:
                        idx = next(remaining, None)
                    if idx is None:
                        break
                    with monitor.track(idx, "publishing"):
                        process(idx, get_worker_provider)
            except BaseException:
                cancel_event.set()
                raise
            finally:
                if worker_provider is not None:
                    _close_provider(worker_provider)

        publication = nullcontext() if config.preview and not config.output_text else job.publication(result)
        failure_code = "publication_failed"
        try:
            with WaitMonitor(cancel_event) as monitor, monitor.track(None, "publishing"), publication:
                if job.cover_name:
                    result.cover_path = os.path.join(result.output_folder, job.cover_name)
                    with stage_atomic_output(result.cover_path) as staged:
                        staged.write_bytes(inspection.cover.data)
                    if run_id or config.implicit_output:
                        job.record_file(result.cover_path, "cover")

                emit("started")
                if not cancel_event.is_set():
                    with stage(None):
                        _run_workers(run_worker, worker_count, cancel_event)
                failure_code = "packaging_failed"
                with stage("packaging"):
                    _finish_conversion(result, config, m4b_filename, cancel_event)
                failure_code = "publication_failed"
        except InterruptedError:
            result._cancel()
        except Exception as exc:
            result.status = "failed"
            result.error = str(exc) or type(exc).__name__
            emit("failed", error=result.error, diagnostic=diagnostic(failure_code))
            raise
        emit("completed" if result.status == "succeeded" else result.status)
        return result
