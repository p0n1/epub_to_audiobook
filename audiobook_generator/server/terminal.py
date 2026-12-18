"""Best-effort WebUI terminal feedback, from committed public job events."""

import logging
import re
import sys
import time
from pathlib import Path

from audiobook_generator.book_parsers.language import book_language
from audiobook_generator.core.diagnostics import diagnostic_advice
from audiobook_generator.utils.logging_utils import redact_credentials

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


def startup(extra, count, parent):
    labels = narration(*extra[:5]) if isinstance(extra, list) and len(extra) in (5, 7) else None
    retry = f" retry_of={parent[:10]}" if parent else ""
    if not labels:
        yield "info", f"started chapters={count}{retry}"
        return
    provider, language, voice, book, suggested = labels
    field = "model" if provider == "piper" else "voice"
    yield "info", (f"started provider={provider} language={language} {field}={voice} chapters={count}"
                   f" book_language={book or 'unknown'}{retry}")
    if len(extra) == 7:
        declared, warning = extra[5:]
        if warning == "mixed":
            yield "warning", "book_language_warning=mixed Check the voice for both Chinese and English."
        elif warning == "metadata_conflict":
            declared = book_language(declared, ())[0]
            yield "warning", (f"book_language_warning=metadata_conflict declared={declared or 'unknown'}"
                              f" detected={book or 'unknown'}")
    if book and suggested:
        yield "warning", f"language mismatch book={book} selected={language} suggested={suggested}"


def finished(status, counts, created, error=None):
    level = "info"
    if status in ("failed", "interrupted"):
        level = "error"
    elif status == "partial":
        level = "warning"
    message = (f"{status} completed={counts.get('completed', 0)} failed={counts.get('failed', 0)}"
               f" skipped={counts.get('skipped', 0)} elapsed={max(0, time.time() - created):.3f}s"
               f" total={sum(counts.values())}")
    for state in ("cancelled", "interrupted", "unattempted"):
        if counts.get(state):
            message += f" {state}={counts[state]}"
    if error:
        message += f" code={error}"
        if error == "audio_tools_unavailable":
            message += " Check FFmpeg and ffprobe on PATH."
        elif error == "stale_plan":
            message += " Inspect the book again before submitting."
        elif status == "interrupted":
            message += " Check worker resources and retry unfinished chapters."
        elif status == "failed" and not counts.get("failed"):
            message += " Check job diagnostics and output permissions before retrying."
    return dict(level=level, message=message)


def title_label(title):
    if not isinstance(title, str) or not title or not title.isprintable() or redact_credentials(title) != title:
        return ""
    if re.search(r'[/\\@"=]|sk-|AIza|bearer|password|api[ _-]?key|authorization|credential', title, re.I):
        return ""
    if re.search(r"--(?:[\w-]+[-_])?(?:token|secret)\b", title, re.I):
        return ""
    if re.search(r"(?i:secret|token)(?:\s*[:_-]|\s+(?:'|[A-Z]{2}|[\w-]*[0-9_-]))", title):
        return ""
    for word in re.findall(r"[a-zA-Z0-9_-]{16,}", title):
        if not re.fullmatch(r"[A-Z]?[a-z]{15,23}", word):
            return ""
    return ' title="' + (title if len(title) <= 48 else title[:47] + "…") + '"'


def deliver(data, title=None):
    """Render only after commit. Jobs also expands diagnostics locally."""
    message = data["message"]
    idx = data.get("chapter_idx")
    chapter = f"chapter={idx}" if idx is not None else ""
    level = data.get("level")
    if level:
        line = f"{chapter} {message}" if chapter else message
    else:
        level = "error" if message in ("chapter_failed", "failed") else "info"
        line = f"{message} {chapter}" if chapter else message
    detail = data.get("diagnostic")
    if detail:
        line += f" stage={detail['stage']} code={detail['code']}"
    if "elapsed_seconds" in data:
        line += f" elapsed={data['elapsed_seconds']:.3f}s"
    if detail:
        line += " " + diagnostic_advice(detail["code"])
    log(data["job_id"], logging.getLevelName(level.upper()), "%s seq=%d%s",
        line, data["seq"], title_label(title))
