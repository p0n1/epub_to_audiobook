"""Best-effort WebUI terminal feedback, independent of public job events."""

import logging
import sys
import time
from pathlib import Path

from audiobook_generator.book_parsers.language import book_language
from audiobook_generator.core.diagnostics import safe_diagnostic

from .providers import locales, voices

logger = logging.getLogger("eta.webui")
logger.addHandler(logging.NullHandler())
CUSTOM = "[custom]"


def log_time(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def chapter_elapsed(event, value):
    if (event in ("chapter_completed", "chapter_failed", "chapter_skipped")
            and type(value) in (int, float) and 0 <= value <= sys.float_info.max):
        return float(value)
    return None


def log(jid, level, message, *args):
    try:
        logger.log(level, "%s " + message, jid[:10], *args)
    except Exception:
        # A broken terminal must not fail a conversion or its final commit.
        pass


def narration(provider, language, voice, book, suggested):
    """Use only local catalog entries, never remote discovery or free-form labels."""
    try:
        book = book_language(book, ())[0]
        if provider in ("edge", "azure"):
            allowed = locales(provider)
            if language not in allowed:
                language = CUSTOM
            values = voices(provider, language)[0] if language != CUSTOM else ()
            if suggested not in allowed:
                suggested = None
        elif provider == "piper":
            from audiobook_generator.tts_providers.piper_tts_provider import voice_data

            suggested = None
            if language not in voice_data:
                language = book_language(language, ())[0] or CUSTOM
            if voice and voice.endswith(".onnx"):
                voice = Path(voice).stem
            values = [f"{language}-{name}-{quality}"
                      for name, qualities in voice_data.get(language, {}).items()
                      for quality in qualities]
        elif provider in ("openai", "gemini"):
            suggested = None
            language = book_language(language, ())[0] or CUSTOM
            if provider == "openai":
                from audiobook_generator.tts_providers.openai_tts_provider import (
                    get_openai_supported_voices,
                )

                values = get_openai_supported_voices()
            else:
                from audiobook_generator.tts_providers.gemini_tts_provider import VOICES

                values = VOICES
        else:
            return None
        return provider, language, voice if voice in values else CUSTOM, book, suggested
    except Exception:
        # Optional catalog information must never change whether a job can run.
        return None


def progress(spec, event, idx, diagnostic, extra=None):
    jid = spec["job_id"]
    if event == "started":
        parent = spec.get("parent_job_id")
        retry = f" retry_of={parent[:10]}" if parent else ""
        labels = narration(*extra) if isinstance(extra, list) and len(extra) == 5 else None
        if not labels:
            log(jid, logging.INFO, "started%s", retry)
            return
        provider, language, voice, book, suggested = labels
        log(jid, logging.INFO, "started provider=%s language=%s %s=%s chapters=%d%s",
            provider, language, "model" if provider == "piper" else "voice", voice,
            len(spec["request"]["chapter_indices"]), retry)
        if book and suggested:
            log(jid, logging.WARNING, "language mismatch book=%s selected=%s suggested=%s",
                book, language, suggested)
    elif event == "chapter_started":
        log(jid, logging.INFO, "chapter_started chapter=%s", idx)
    else:
        detail = safe_diagnostic(diagnostic)
        reason = f" stage={detail['stage']} code={detail['code']}" if detail else ""
        chapter = f" chapter={idx}" if idx is not None else ""
        duration = chapter_elapsed(event, extra)
        elapsed = f" elapsed={duration:.3f}s" if duration is not None else ""
        level = logging.ERROR if event in ("failed", "chapter_failed") else logging.INFO
        log(jid, level, "%s%s%s%s", event, chapter, reason, elapsed)


def finished(jid, status, counts, created, error=None):
    level = logging.INFO
    if status in ("failed", "interrupted"):
        level = logging.ERROR
    elif status == "partial":
        level = logging.WARNING
    log(jid, level, "%s completed=%d failed=%d skipped=%d elapsed=%.3fs%s",
        status, counts.get("completed", 0), counts.get("failed", 0), counts.get("skipped", 0),
        max(0, time.time() - created), f" code={error}" if error else "")
