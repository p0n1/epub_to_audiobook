"""Shared CLI/WebUI progress. Use fixed templates, counts and allowlisted labels only."""

import logging
from contextvars import ContextVar
from functools import wraps

_chapter = ContextVar("synthesis_chapter", default=None)


def with_chapter(speak):
    """Keep nested audio operations scoped to the current worker and async tasks."""
    @wraps(speak)
    def scoped(self, text, output_file, audio_tags):
        idx = getattr(audio_tags, "idx", None)
        token = _chapter.set(idx if type(idx) is int and idx > 0 else None)
        try:
            return speak(self, text, output_file, audio_tags)
        finally:
            _chapter.reset(token)
    return scoped


class _Progress(logging.LoggerAdapter):
    def process(self, msg, kwargs):
        kwargs["extra"] = {"chapter_idx": kwargs.pop("chapter_idx", _chapter.get()), "synthesis_event": True}
        return msg, kwargs


progress = _Progress(logging.getLogger("audiobook_generator.synthesis"), {})
