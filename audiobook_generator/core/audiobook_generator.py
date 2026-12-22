import json
import logging
import sys
import threading
from contextlib import contextmanager, nullcontext, redirect_stdout
from copy import copy
from dataclasses import asdict
from ntpath import basename
from time import monotonic

from audiobook_generator.book_parsers.base_book_parser import (
    InvalidReplacementRule,
    MissingOpenCC,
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
from audiobook_generator.core.diagnostics import (
    InvalidEpubError,
    diagnostic,
    diagnostic_advice,
    planning_diagnostic,
    safe_diagnostic,
)
from audiobook_generator.core.job_manifest import (
    JobManifest,
    UnsafeDefaultOutput,
    input_hashes,
)
from audiobook_generator.tts_providers.base_tts_provider import get_tts_provider
from audiobook_generator.utils.logging_utils import redact_credentials, redact_message

logger = logging.getLogger(__name__)


EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_PARTIAL = 3
EXIT_DECLINED = 4
EXIT_INTERRUPTED = 130


def confirm_conversion():
    print("Do you want to continue? (y/n)", file=sys.stderr)
    try:
        return input().lower() == "y"
    except (EOFError, OSError):
        return False


def _preview(job, inspection):
    config = job.config
    skipped = sorted(job.skips)
    return dict(
        schema_version=1, book_title=inspection.book_title, book_author=inspection.book_author,
        book_language=inspection.book_language, language_source=inspection.language_source,
        suggested_language=inspection.suggested_language,
        declared_language=inspection.declared_language, book_language_warning=inspection.book_language_warning,
        tts=config.tts, language=redact_credentials(config.language) if config.language else config.language,
        voice_name=redact_credentials(config.voice_name) if config.voice_name else config.voice_name,
        model_name=redact_credentials(config.model_name) if config.model_name else config.model_name,
        chapter_start=config.chapter_start, chapter_end=job.indices[-1], total_chapters=len(job.expected),
        selected_chapters=len(inspection.chapters), total_chars=inspection.total_chars,
        skipped_count=len(skipped), skipped_chapters=skipped,
        billable_count=len(job.indices) - len(skipped),
        billable_chars=sum(ch.char_count for ch in inspection.chapters if ch.idx not in job.skips),
        cost_estimate=asdict(inspection.cost_estimate),
        chapters=[
            dict(idx=ch.idx, title=ch.title, char_count=ch.char_count,
                 action="reuse" if ch.idx in job.skips else "synthesize")
            for ch in inspection.chapters
        ],
    )


def _preview_label(value):
    if not value:
        return "default"
    if not value.isprintable():
        return "[redacted]"
    return redact_credentials(value)


def _log_chapter_event(event: ConversionEvent, elapsed=None) -> None:
    idx, title, output_file = event.chapter_idx, event.chapter_title, event.output_file
    progress = f" [{event.completed_chapters}/{event.total_chapters}] elapsed={elapsed:.3f}s" if elapsed is not None else ""
    if event.event_type == "chapter_started":
        logger.info("Processing chapter %s: %s", idx, title)
    elif event.event_type == "chapter_completed" and output_file is not None:
        logger.info("Converted chapter %s%s, output file: %s", idx, progress, output_file)
    elif event.event_type == "chapter_skipped":
        logger.info("Reused chapter %s%s, output file: %s", idx, progress, output_file)
    elif event.event_type == "chapter_failed":
        detail = safe_diagnostic(event.diagnostic) or diagnostic("synthesis_failed")
        logger.error("Chapter %s failed during %s (%s)%s %s", idx, detail["stage"], detail["code"],
                     progress, diagnostic_advice(detail["code"]))
    elif event.event_type == "failed":
        detail = safe_diagnostic(event.diagnostic)
        if detail:
            logger.error("Conversion failed: %s %s", detail["code"], diagnostic_advice(detail["code"]))
        else:
            logger.error("Conversion failed: see chapter errors")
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

    @contextmanager
    def _reading_book(self):
        """Do not log exception text derived from arbitrary EPUB or rule contents."""
        try:
            yield
        except (InterruptedError, MissingOpenCC):
            raise
        except InvalidReplacementRule as exc:
            raise ValueError(f"Invalid search and replace rule at line {exc.line}") from None
        except FileNotFoundError as exc:
            if exc.filename and exc.filename == self.config.input_file:
                raise FileNotFoundError(f"Input file not found: {basename(exc.filename)!r}") from None
            raise FileNotFoundError("Cannot find a file required to read the EPUB") from None
        except NotImplementedError:
            raise NotImplementedError("Conversion requires an EPUB input file.") from None
        except Exception as exc:
            message = "Cannot read the book. Repair or re-export the EPUB."
            if planning_diagnostic(exc).get("subcode") == "invalid_epub":
                raise InvalidEpubError(message) from None
            raise ValueError(message) from None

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
        except Exception:
            logger.error("Error processing chapter %s", idx)
            return False

    def run(self, cancel_event=None) -> int:
        if cancel_event is None:
            cancel_event = threading.Event()
        diagnostics = []
        declined = False
        preview = None
        result = None
        started = monotonic()
        chapter_starts = {}
        # Packaging and publication can raise before convert returns its result.
        progress = {"chapter_completed": [], "chapter_skipped": [], "chapter_failed": []}

        def report_event(event):
            elapsed = None
            if event.event_type == "chapter_started":
                if self.config.preview:
                    return  # Preview already lists each selected chapter once.
                chapter_starts[event.chapter_idx] = monotonic()
            if event.event_type in progress:
                progress[event.event_type].append(event.chapter_idx)
                if event.chapter_idx in chapter_starts:
                    elapsed = monotonic() - chapter_starts.pop(event.chapter_idx)
            if detail := safe_diagnostic(event.diagnostic):
                diagnostics.append(dict(detail, chapter_idx=event.chapter_idx))
            _log_chapter_event(event, elapsed)

        def report_plan(job, inspection):
            nonlocal preview
            config = job.config
            voice = config.model_name if config.tts == "piper" else config.voice_name
            automatic = config.auto_language and config.language != self.config.language
            logger.info("Narration: %s, %s, %s%s", _preview_label(config.tts),
                        _preview_label(config.language), _preview_label(voice),
                        " (automatic)" if automatic else "")
            logger.debug("Plan ready in %.3fs: format=%s text=%s m4b=%s skip_existing=%s prior_manifest=%s",
                         monotonic() - started, _preview_label(config.output_format), bool(config.output_text),
                         config.output_m4b, bool(config.skip_existing), job.previous is not None)
            if config.preview and config.json:
                preview = json.dumps(_preview(job, inspection), allow_nan=False)
            if not config.preview and config.tts == "edge" and len(job.indices) > len(job.skips):
                logger.info("Edge uses an online service. Chapter text will be sent to Microsoft for synthesis.")

        def report_inspection(inspection: BookInspection, chapter_count: int) -> None:
            self.book_title = inspection.book_title
            self.book_author = inspection.book_author
            self.cover = inspection.cover
            if self.config.chapter_end == -1:
                self.config.chapter_end = chapter_count

            logger.info("Book title: %s", self.book_title)
            logger.info("Book author: %s", self.book_author)
            if inspection.book_language_warning == "mixed":
                logger.warning(
                    "The text appears to contain mixed Chinese and English (metadata: %s). "
                    "A single-language voice may return no audio. Consider a multilingual voice such as "
                    "en-US-AndrewMultilingualNeural or zh-CN-XiaoxiaoMultilingualNeural. "
                    "Check --language and --voice_name before synthesis. No settings were changed.",
                    inspection.declared_language or "unknown",
                )
            elif inspection.book_language_warning == "metadata_conflict":
                logger.warning("Book language: %s (text) conflicts with EPUB metadata (%s). Check the narration voice.",
                               inspection.book_language, inspection.declared_language)
            elif inspection.book_language:
                logger.info("Book language: %s (%s)", inspection.book_language, inspection.language_source)
            else:
                logger.info("Book language: unknown")
            if inspection.suggested_language:
                logger.warning(
                    "Book language (%s) may not match the selected language or voice. "
                    "Consider --language %s and check --voice_name. No settings were changed.",
                    inspection.book_language, inspection.suggested_language,
                )
            logger.info("Chapters %s to %s, selected characters: %s",
                        self.config.chapter_start, self.config.chapter_end, inspection.total_chars)
            estimate = inspection.cost_estimate
            amount = estimate.amount if estimate else inspection.estimated_cost
            price = "unknown" if amount is None else f"${amount:.2f}"
            logger.info("Estimated voiceover cost: %s%s", price,
                        f" ({estimate.note})" if estimate and estimate.note else "")

            if self.config.preview and self.config.json:
                return

            if self.config.preview:
                for chapter in inspection.chapters:
                    logger.info("Chapter %s: %s (%s characters)", chapter.idx, chapter.title, chapter.char_count)

        def confirm(_inspection: BookInspection) -> bool:
            nonlocal declined, started
            prompt_started = monotonic()
            try:
                declined = sys.stdin is None or (self.config.json and not sys.stdin.isatty()) or not confirm_conversion()
            except (OSError, ValueError):
                # A closed stream can fail even during isatty().
                declined = True
            finally:
                started += monotonic() - prompt_started
            return not declined

        planning_exc = None
        try:
            logger.info("Starting %s...", "preview" if self.config.preview else "audiobook generation")
            service = ConversionService(
                book_parser_factory=get_book_parser,
                tts_provider_factory=get_tts_provider,
                on_inspection=report_inspection,
                parser_context=self._reading_book,
            )
            with redirect_stdout(sys.stderr) if self.config.json else nullcontext():
                result = service.convert(
                    self.config, on_event=report_event, on_plan=report_plan,
                    cancel_event=cancel_event, confirm_callback=confirm,
                )
            if result.cover_path is not None:
                logger.info("Cover saved: %s", result.cover_path)
            if result.status == "cancelled":
                code = EXIT_DECLINED if declined and not cancel_event.is_set() else EXIT_INTERRUPTED
            elif result.status == "failed":
                code = EXIT_FAILURE
            elif result.status == "partial":
                code = EXIT_PARTIAL
            else:
                code = EXIT_OK
                if not self.config.preview or self.config.output_text:
                    logger.info("Output directory: %s", result.output_folder)
        except KeyboardInterrupt:
            cancel_event.set()
            code = EXIT_INTERRUPTED
        except (audio_tools.AudioToolsUnavailable, UnsafeDefaultOutput) as exc:
            planning_exc = exc
            logger.error("%s", exc)
            code = EXIT_FAILURE
        except Exception as exc:
            planning_exc = exc
            if not self.config.json and (not diagnostics or diagnostics[-1]["stage"] == "planning"):
                logger.error("Error during audiobook generation: %s", redact_message(exc))
            code = EXIT_FAILURE

        status = {
            EXIT_OK: "completed", EXIT_FAILURE: "failed", EXIT_PARTIAL: "partial",
            EXIT_DECLINED: "declined", EXIT_INTERRUPTED: "cancelled",
        }[code]
        if self.config.preview:
            logger.info("Preview %s, elapsed=%.3fs", status, monotonic() - started)
        else:
            logger.info("Conversion %s: completed=%d failed=%d skipped=%d elapsed=%.3fs", status,
                        len(progress["chapter_completed"]), len(progress["chapter_failed"]),
                        len(progress["chapter_skipped"]), monotonic() - started)
        if self.config.json:
            if preview is not None and code == EXIT_OK:
                print(preview)
            else:
                failed = sorted(progress["chapter_failed"])
                # Provider exception messages can contain arbitrary credentials.
                errors = [f"Chapter {idx} failed" for idx in failed]
                if code == EXIT_FAILURE and not errors:
                    errors.append("Conversion failed")
                if code == EXIT_FAILURE and not diagnostics:
                    diagnostics.append(dict(planning_diagnostic(planning_exc) if planning_exc else diagnostic("planning_failed"), chapter_idx=None))
                print(json.dumps(dict(
                    schema_version=1, ok=code == EXIT_OK, status=status, exit_code=code,
                    book_title=self.book_title, book_author=self.book_author, tts=self.config.tts,
                    output_folder=str(self.config.output_folder),
                    completed_chapters=sorted(progress["chapter_completed"]),
                    skipped_chapters=sorted(progress["chapter_skipped"]),
                    failed_chapters=failed, book_ready=bool(result and result.book_ready),
                    manifest=result.manifest_path if result else None,
                    m4b=str(result.m4b_path) if result and result.m4b_path else None,
                    errors=errors, diagnostics=sorted(diagnostics, key=lambda item: item["chapter_idx"] or sys.maxsize),
                ), allow_nan=False))
        return code
