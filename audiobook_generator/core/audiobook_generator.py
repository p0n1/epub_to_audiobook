import json
import logging
import threading
from copy import copy
from dataclasses import asdict

from audiobook_generator.book_parsers.base_book_parser import (
    ParsedChapter,
    get_book_parser,
)
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core import audio_tools
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.core.conversion_service import (
    BookInspection,
    ConversionEvent,
    ConversionResult,
    ConversionService,
    _close_provider,
    _plan_outputs,
    _process_chapter,
)
from audiobook_generator.core.conversion_service import (
    _ext_for_mime as _ext_for_mime,
)
from audiobook_generator.core.job_manifest import JobManifest, input_hashes
from audiobook_generator.tts_providers.base_tts_provider import get_tts_provider

logger = logging.getLogger(__name__)


def confirm_conversion():
    logger.info("Do you want to continue? (y/n)")
    answer = input()
    if answer.lower() != "y":
        logger.info("Aborted.")
        exit(0)


def _log_chapter_event(event: ConversionEvent) -> None:
    idx, title, output_file = event.chapter_idx, event.chapter_title, event.output_file
    if event.event_type == "chapter_started":
        logger.info("Processing chapter %s: %s", idx, title)
    elif event.event_type == "chapter_completed" and output_file is not None:
        logger.info("✅ Converted chapter %s: %s, output file: %s", idx, title, output_file)
    elif event.event_type == "chapter_skipped":
        logger.info("Skipping chapter %s because the audio file exists: %s", idx, output_file)
    elif event.event_type == "chapter_failed":
        logger.error("Error processing chapter %s, error: %s", idx, event.error)
    elif event.event_type == "failed":
        logger.error("Conversion failed: %s", event.error or "all selected chapters failed")
    elif event.event_type == "partial":
        logger.warning("Some chapters failed to convert.")


class AudiobookGenerator:
    def __init__(self, config: GeneralConfig):
        self.config = config
        self.cover = None
        self.book_title = None
        self.book_author = None

    def __str__(self) -> str:
        return f"{self.config}"

    def process_chapter(self, idx, title, text):
        """Process a single chapter: write text (if needed) and convert to audio."""
        try:
            _log_chapter_event(ConversionEvent("chapter_started", idx, title))
            config = copy(self.config)
            provider = get_tts_provider(config)
            try:
                tags = AudioTags(title, self.book_author, self.book_title, idx, self.cover)
                chapter = ParsedChapter(idx, title, text)
                paths, _ = _plan_outputs(config, provider, [chapter], self.book_title, self.book_author)
                prepare = getattr(provider, "prepare_worker_config", None)
                if prepare:
                    prepare(config)
                job = JobManifest(config, input_hashes(config), [chapter], paths, [idx], standalone=True)
                audio_tools.require_tools(job, [chapter])
                result = ConversionResult(config.output_folder, self.book_title, self.book_author,
                                          1, [], [], [], False, [])
                with job.publication(result):
                    try:
                        event_type, output_file = _process_chapter(
                            config, provider, tags, text, paths=paths[idx], skip=idx in job.skips,
                        )
                    except Exception:
                        job.record(idx, "chapter_failed")
                        raise
                    job.record(idx, event_type)
            finally:
                _close_provider(provider)
            _log_chapter_event(ConversionEvent(event_type, idx, title, output_file=output_file))
            return True
        except audio_tools.AudioToolsUnavailable as exc:
            logger.error("%s", exc)
            return False
        except Exception as e:
            logger.exception("Error processing chapter %s, error: %s", idx, e)
            return False

    def run(self, cancel_event=None) -> int:
        if cancel_event is None:
            cancel_event = threading.Event()
        chapter_titles = {}
        declined = False

        def report_inspection(inspection: BookInspection, chapter_count: int) -> None:
            self.book_title = inspection.book_title
            self.book_author = inspection.book_author
            self.cover = inspection.cover
            chapter_titles.update((chapter.idx, chapter.title) for chapter in inspection.chapters)
            if self.config.chapter_end == -1:
                self.config.chapter_end = chapter_count

            logger.info("Book title: %s", self.book_title)
            logger.info("Book author: %s", self.book_author)
            logger.info("Chapters count: %s.", chapter_count)
            logger.info("Converting chapters from %s to %s.", self.config.chapter_start, self.config.chapter_end)
            logger.info("Total characters in selected book chapters: %s", inspection.total_chars)
            estimate = inspection.cost_estimate
            amount = estimate.amount if estimate else inspection.estimated_cost
            price = "unknown" if amount is None else f"${amount:.2f}"
            logger.info("Estimated voiceover cost: %s%s", price,
                        f" ({estimate.note})" if estimate and estimate.note else "")

            if self.config.preview and self.config.json:
                print(json.dumps({
                    "book_title": inspection.book_title,
                    "book_author": inspection.book_author,
                    "tts": self.config.tts,
                    "chapter_start": self.config.chapter_start,
                    "chapter_end": self.config.chapter_end,
                    "total_chapters": chapter_count,
                    "selected_chapters": len(inspection.chapters),
                    "total_chars": inspection.total_chars,
                    "cost_estimate": asdict(estimate),
                    "chapters": [
                        {"idx": ch.idx, "title": ch.title, "char_count": ch.char_count}
                        for ch in inspection.chapters
                    ],
                }, ensure_ascii=True))
                return

            if inspection.is_free:
                logger.info("Skipping confirmation because the TTS provider is free.")
            elif self.config.no_prompt:
                logger.info("Skipping prompt as passed parameter no_prompt")
            elif self.config.preview:
                logger.info("Skipping prompt as in preview mode")
            if self.config.preview:
                for chapter in inspection.chapters:
                    logger.info("Chapter %s: %s (%s characters)", chapter.idx, chapter.title, chapter.char_count)

        def confirm(_inspection: BookInspection) -> bool:
            nonlocal declined
            try:
                confirm_conversion()
            except SystemExit as exc:
                if exc.code != 0:
                    raise
                declined = True
                return False
            return True

        try:
            logger.info("Starting audiobook generation...")
            service = ConversionService(
                book_parser_factory=get_book_parser,
                tts_provider_factory=get_tts_provider,
                on_inspection=report_inspection,
            )
            result = service.convert(
                self.config,
                on_event=_log_chapter_event,
                cancel_event=cancel_event,
                confirm_callback=confirm,
            )

            if result.cover_path is not None:
                logger.info("Cover saved: %s", result.cover_path)
            if result.failed_chapters:
                logger.warning("The following chapters failed to convert:")
                for idx, _error in result.failed_chapters:
                    logger.warning("  - Chapter %s: %s", idx, chapter_titles[idx])
            if result.status == "cancelled":
                if declined and not cancel_event.is_set():
                    return 0
                logger.info("Audiobook generation process interrupted by user (Ctrl+C).")
                return 130
            if result.status == "failed":
                return 1
            if result.status == "partial":
                logger.info(
                    "Check your output directory: %s and log file: %s for more details.",
                    result.output_folder, self.config.log_file,
                )
                return 2
            if not self.config.preview:
                logger.info("All chapters converted successfully. Check your output directory: %s", result.output_folder)
            return 0

        except KeyboardInterrupt:
            cancel_event.set()
            logger.info("Audiobook generation process interrupted by user (Ctrl+C).")
            return 130
        except audio_tools.AudioToolsUnavailable as exc:
            logger.error("%s", exc)
            return 1
        except Exception as e:
            logger.exception("Error during audiobook generation: %s", e)
            return 1
        finally:
            logger.debug("AudiobookGenerator.run() method finished.")
